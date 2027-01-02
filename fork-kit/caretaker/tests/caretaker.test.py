#!/usr/bin/env python3
"""caretaker: the rules, the re-read before each write, and the state question (it runs again, it stops half-way,
it meets old or empty state or a partial answer). A fake GitHub (World) answers the same queries the kit sends.

  python3 -I -B fork-kit/caretaker/tests/caretaker.test.py"""
import io, json, os, re, subprocess, sys, tempfile, time, unittest, urllib.parse
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'lib'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), 'common'))
sys.dont_write_bytecode = True
from caretaker import apply, cli, docs, prune, report, rules, snapshot  # noqa: E402
from caretaker.gh import Gh, GhError  # noqa: E402

NOW = 1_800_000_000.0
REPO = 'o/r'


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def pr(n, **k):
    d = dict(number=n, title=f'PR {n}', isDraft=False, state='OPEN', merged=False, mergedAt=None, closedAt=None,
             updatedAt=iso(NOW - 7200), createdAt=iso(NOW - 86400), headRefName=f'b{n}', headRefOid=f'{n:040x}',
             baseRefName='main', isCrossRepository=False, mergeable='MERGEABLE', body='', labels=[], checks='SUCCESS',
             committedAt=iso(NOW - 7200), closes=[])
    d.update(k)
    return d


def issue(n, **k):
    d = dict(number=n, state='OPEN', stateReason=None, closedAt=None, updatedAt=iso(NOW - 7200), title=f'I {n}',
             body='', labels=[])
    d.update(k)
    return d


class World:
    """A fake `Gh`: one repository's PRs, issues, branches, one board, and the writes it was asked for."""

    def __init__(self):
        self.prs, self.issues, self.branches, self.items = {}, {}, {}, {}
        self.timeline, self.comments = {}, {}
        self.writes, self.partial, self.calls = [], False, {'rest': 0, 'graphql': 0, 'writes': 0, 'notModified': 0}
        self.runs, self.logs, self.partial_runs = {}, {}, False                      # Actions runs {id: run + 'jobs'}; job logs {job id: text}
        self.on_main = {}                                                           # workflow file: run ids on main
        self.release = None                                                         # the newest published release

    def text(self, path):
        self.calls['rest'] += 1
        return self.logs.get(int(re.match(r'repos/o/r/actions/jobs/(\d+)/logs$', path).group(1)), '')

    def _run(self, r):
        return {'id': r['id'], 'name': r['name'], 'workflow_id': r['workflow_id'], 'status': r['status'],
                'conclusion': r['conclusion'], 'run_attempt': r['attempt'], 'head_sha': r['head'],
                'event': r.get('event', 'push'), 'created_at': r.get('created', iso(NOW))}

    def _pr_node(self, p):
        n = {k: p[k] for k in ('number', 'title', 'isDraft', 'state', 'merged', 'mergedAt', 'closedAt', 'updatedAt',
                               'createdAt', 'headRefName', 'headRefOid', 'baseRefName', 'isCrossRepository',
                               'mergeable', 'body')}
        n['labels'] = {'nodes': [{'name': x} for x in p['labels']]}
        n['commits'] = {'nodes': [{'commit': {'committedDate': p['committedAt'],
                                              'statusCheckRollup': {'state': p['checks']}}}]}
        n['closingIssuesReferences'] = {'nodes': [{'number': i, 'repository': {'nameWithOwner': REPO}}
                                                  for i in p['closes']]}
        b = self.branches.get(p['headRefName'])
        n['headRef'] = {'name': p['headRefName'], 'target': {'oid': b}} if b else None
        return n

    def _item(self, n):
        if n in self.prs:
            p = self.prs[n]
            return {'__typename': 'PullRequest', 'number': n, 'state': p['state'], 'merged': p['merged'],
                    'mergedAt': p['mergedAt'], 'closedAt': p['closedAt'], 'updatedAt': p['updatedAt'],
                    'title': p['title'], 'isDraft': p['isDraft'], 'labels': {'nodes': []}}
        i = self.issues.get(n)
        if not i:
            return None
        return dict({k: i[k] for k in ('number', 'state', 'stateReason', 'closedAt', 'updatedAt', 'title', 'body')},
                    __typename='Issue', labels={'nodes': [{'name': x} for x in i['labels']]})

    def _content(self, ref):
        n = ref
        if n in self.prs:
            p = self.prs[n]
            return {'number': n, 'state': p['state'], 'merged': p['merged'], 'closedAt': p['closedAt'],
                    'updatedAt': p['updatedAt'], 'isDraft': p['isDraft'], 'repository': {'nameWithOwner': REPO},
                    'labels': {'nodes': []}}
        i = self.issues[n]
        return {'number': n, 'state': i['state'], 'closedAt': i['closedAt'], 'updatedAt': i['updatedAt'],
                'repository': {'nameWithOwner': REPO}, 'labels': {'nodes': []}}

    def graphql(self, query, variables=None, write=False):
        self.calls['graphql'] += 1
        v = variables or {}
        if query == apply.SET_STATUS:
            it = self.items[v['i']]
            it['status'] = {'o-' + s: s for s in OPTIONS}[v['o']]
            it['updatedAt'] = iso(NOW)
            self.writes.append(('status', v['i'], it['status']))
            return {'updateProjectV2ItemFieldValue': {'projectV2Item': {'id': v['i']}}}
        if query == snapshot.OPEN_PRS:
            nodes = [self._pr_node(p) for p in self.prs.values() if p['state'] == 'OPEN']
            total = len(nodes) + (1 if self.partial else 0)
            last = sorted((p for p in self.prs.values() if p['merged']), key=lambda p: p['updatedAt'])[-1:]
            return {'repository': {'defaultBranchRef': {'name': 'main'}, 'pullRequests': {
                'totalCount': total, 'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': nodes},
                'lastMerged': {'nodes': [{'number': p['number'], 'updatedAt': p['updatedAt']} for p in last]}}}
        if query == snapshot.MERGED_PRS:
            nodes = sorted((self._pr_node(p) for p in self.prs.values() if p['merged']),
                           key=lambda x: x['updatedAt'], reverse=True)
            return {'repository': {'pullRequests': {'pageInfo': {'hasNextPage': False, 'endCursor': None},
                                                    'nodes': nodes}}}
        if query == snapshot.ONE_PR:
            p = self.prs.get(v['n'])
            return {'repository': {'pullRequest': self._pr_node(p) if p else None}}
        if 'projectV2(number' in query:
            nodes = [{'id': k, 'isArchived': False, 'type': 'ISSUE', 'updatedAt': it['updatedAt'],
                      'fieldValueByName': {'name': it['status']} if it['status'] else None,
                      'content': self._content(it['ref'])} for k, it in self.items.items()]
            return {'user': {'projectV2': {'id': 'P1', 'closed': False, 'field': {
                'id': 'F1', 'name': 'Status', 'options': [{'id': 'o-' + s, 'name': s} for s in OPTIONS]},
                'items': {'totalCount': len(nodes) + (1 if self.partial else 0),
                          'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': nodes}}}}
        if 'node(id: $id)' in query:
            it = self.items[v['id']]
            return {'node': {'id': v['id'], 'isArchived': False, 'project': {'id': 'P1'},
                             'fieldValueByName': {'name': it['status']} if it['status'] else None,
                             'content': self._content(it['ref'])}}
        if 'issueOrPullRequest' in query:
            nums = [int(x) for x in re.findall(r'number: (\d+)', query)]
            missing = [n for n in nums if self._item(n) is None]
            if missing:
                raise GhError('graphql: NOT_FOUND', missing=True)
            return {'repository': {f'i{n}': self._item(n) for n in nums}}
        raise AssertionError('unexpected query ' + query[:80])

    def get_if_changed(self, path, etag=None):
        """Like Gh: a 304 (counted apart) when the answer hashes to the ETag sent."""
        data = self.rest('GET', path)
        new = 'W/"%s"' % hash(json.dumps(data, sort_keys=True))
        if etag == new:
            self.calls['rest'] -= 1
            self.calls['notModified'] += 1
            return None, etag
        return data, new

    def rest(self, method, path, body=None):
        self.calls['rest'] += 1
        if method == 'GET' and path == 'repos/o/r/releases/latest':
            if self.release is None:
                raise GhError('gh api: HTTP 404', missing=True)
            return {'tag_name': self.release}
        m = re.match(r'repos/o/r/actions/workflows/([\w.-]+)/runs\?branch=main&', path)
        if method == 'GET' and m:
            ids = sorted(self.on_main.get(m.group(1), []), reverse=True)
            return {'total_count': len(ids), 'workflow_runs': [self._run(self.runs[i]) for i in ids]}
        if path.startswith('repos/o/r/actions/runs'):
            m = re.match(r'repos/o/r/actions/runs(?:/(\d+))?(/jobs|/rerun-failed-jobs)?(?:\?(.*))?$', path)
            rid, sub, q = m.groups()
            if method == 'GET' and not rid:
                sha = dict(x.split('=', 1) for x in q.split('&'))['head_sha']
                runs = [self._run(r) for r in self.runs.values() if r['head'] == sha]
                return {'total_count': len(runs) + (1 if self.partial_runs else 0), 'workflow_runs': runs}
            r = self.runs[int(rid)]
            if method == 'GET' and sub == '/jobs':
                return {'total_count': len(r['jobs']), 'jobs': [
                    {'id': j['id'], 'name': j['name'], 'conclusion': j['conclusion'], 'runner_name': j['runner'],
                     'steps': [{'name': a, 'conclusion': b} for a, b in j['steps']]} for j in r['jobs']]}
            if method == 'GET':
                return self._run(r)
            if method == 'POST' and sub == '/rerun-failed-jobs':
                r.update(status='in_progress', conclusion=None, attempt=r['attempt'] + 1)
                for p in self.prs.values():
                    if p['headRefOid'] == r['head']:
                        p['checks'] = 'PENDING'
                self.writes.append(('rerun', r['id']))
                return None
        m = re.match(r'repos/o/r/git/ref/heads/(.+)$', path)
        if method == 'GET' and m:
            b = urllib.parse.unquote(m.group(1))
            if b not in self.branches:
                raise GhError('404', missing=True)
            return {'ref': f'refs/heads/{b}', 'object': {'sha': self.branches[b]}}
        if method == 'GET' and path.startswith('repos/o/r/pulls?'):
            q = {k: urllib.parse.unquote(v) for k, v in (x.split('=', 1) for x in path.split('?', 1)[1].split('&'))}
            return [p for p in self.prs.values() if p['state'] == 'OPEN' and (
                ('head' in q and f'o:{p["headRefName"]}' == q['head']) or q.get('base') == p['baseRefName'])]
        m = re.match(r'repos/o/r/issues/(\d+)/timeline', path)
        if m:
            return self.timeline.get(int(m.group(1)), [])
        m = re.match(r'repos/o/r/issues/(\d+)$', path)
        if method == 'PATCH' and m:
            i = self.issues[int(m.group(1))]
            i.update(state='CLOSED', closedAt=iso(NOW))
            self.writes.append(('close', int(m.group(1))))
            return {}
        if method == 'DELETE' and path.startswith('repos/o/r/git/refs/heads/'):
            b = urllib.parse.unquote(path.rsplit('/heads/', 1)[1])
            self.branches.pop(b)
            self.writes.append(('delete', b))
            return None
        if method == 'POST' and path.endswith('/comments'):
            self.writes.append(('comment', path))
            cid = 70 + len(self.comments)
            self.comments[cid] = {'id': cid, 'body': body['body'], 'issue': path}
            return {'id': cid}
        m = re.match(r'repos/o/r/issues/comments/(\d+)$', path)
        if m and method == 'GET':
            return self.comments[int(m.group(1))]
        if m and method == 'PATCH':
            self.comments[int(m.group(1))]['body'] = body['body']
            self.writes.append(('edit', path))
            return {}
        if method == 'GET' and '/comments' in path:
            return [dict(c, html_url=f'https://github.com/o/r/pull/{c["id"]}') for c in self.comments.values()
                    if path.startswith(c['issue'])]
        raise AssertionError(f'unexpected {method} {path}')


OPTIONS = ['Ready', 'In Progress', 'Done', 'Later']


class Nobody:
    """Work as the rules ask it: nobody works on anything (or T3 unreadable when unknown=True)."""

    def __init__(self, busy=(), unknown=False):
        self.busy, self.unknown, self.live = set(busy), unknown, None if unknown else set()
        self.parents, self.live_titles, self.live_envs = ['t1'], [], set()
        self.items, self.started, self.gaps = [], [], []

    def refresh(self):
        return self

    def names(self, repo, n):
        if self.unknown:
            return ['unknown: T3 down']
        return [f'item x-{n}'] if n in self.busy else []

    def writer_condition(self):
        return {}

    def queued_for_closed(self, repo):
        return []


def rcfg(**k):
    c = {'name': 'r', 'repo': REPO, 'stuck': dict(cli.STUCK, conflict='queue', red='queue', graceMinutes=30),
         'skipLabels': ['hold'], 'ownerLabel': 'status:needs-owner-decision', 'protectedBranches': [],
         'deleteMergedBranches': True, 'closeDelivered': True, 'issueState': False, 'linkLines': False,
         'cancelFinishedQueueItems': False, 'writer': {'parentThreadId': 't1'}}
    c.update(k)
    return c


def view(p):
    w = World()
    w.prs[p['number']] = p
    return snapshot.pr_view(w._pr_node(p))


class Budget(unittest.TestCase):
    def test_only_real_headers_allow_start_and_the_next_low_answer_stops_the_pass(self):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            if 'graphql' in cmd:
                return subprocess.CompletedProcess(cmd, 0, '{"data":{"rateLimit":{"remaining":3200}}}')
            remaining = 1980 if len(calls) == 1 else 1400
            return subprocess.CompletedProcess(
                cmd, 0, f'HTTP/2 200 OK\r\nX-RateLimit-Resource: core\r\nX-RateLimit-Remaining: {remaining}\r\n\r\n{{}}'
            )

        gh = Gh(run=run, reserve=1500)
        self.assertEqual(gh.remaining(), {'core': 1980, 'graphql': 3200})
        self.assertNotIn('rate_limit', calls[0])
        gh.get_if_changed('repos/o/r/releases/latest')
        with self.assertRaisesRegex(GhError, '1400 core'):
            gh.rest('DELETE', 'repos/o/r/git/refs/heads/old')
        self.assertEqual(len(calls), 3)
        self.assertEqual(gh.remaining(), {'core': 1400})
        gh = Gh(run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, 'HTTP/2 200 OK\n\n{}'))
        with self.assertRaisesRegex(GhError, 'without core'):
            gh.remaining()

    def test_actions_app_never_reuses_owner_answer_or_falls_back_on_failure(self):
        calls, cache = [], {}

        def run(cmd, **kwargs):
            calls.append(cmd)
            if '-i' not in cmd and '--include' not in cmd:
                return subprocess.CompletedProcess(cmd, 0, '{}')
            if len(calls) == 3:
                return subprocess.CompletedProcess(cmd, 1, '', 'no installation token')
            return subprocess.CompletedProcess(
                cmd, 0, 'HTTP/2 200 OK\nETag: "v1"\n\n{"workflow_runs":[],"total_count":0}'
            )

        user = Gh(run=run)
        gh = Gh(run=run, actions_apps=['o/r'])
        for reader in (user, gh):
            self.assertEqual(snapshot.head_runs(reader, REPO, 'a' * 40, cache), [])
        self.assertEqual(calls[1][:4], ['gh-as', '--repo', REPO, 'gh'])
        self.assertNotIn('-H', calls[1])
        with self.assertRaisesRegex(GhError, 'no installation token'):
            snapshot.head_runs(gh, REPO, 'a' * 40, cache)
        self.assertIn('If-None-Match: "v1"', calls[2])
        path = 'repos/o/r/actions/runs?status=queued'
        old = {prune.CACHE_V + path: {'etag': '"owner"', 'value': []}}
        self.assertEqual(prune.CachedGet(gh, old).get(path)['workflow_runs'], [])
        self.assertEqual(calls[-1][0], 'gh-as')
        self.assertNotIn('-H', calls[-1])
        gh.rest('POST', 'repos/o/r/actions/runs/1/rerun')
        gh.rest('GET', 'repos/o/other/actions/runs/1')
        gh.get_if_changed('repos/o/r/releases/latest')
        self.assertEqual([cmd[0] for cmd in calls], ['gh', 'gh-as', 'gh-as', 'gh-as', 'gh', 'gh', 'gh'])


class Rules(unittest.TestCase):
    def test_stuck_pr_queues_one_writer_only_when_quiet_and_nobody_has_it(self):
        p = view(pr(5, mergeable='CONFLICTING'))
        a, f, keys = rules.plan_prs(rcfg(), [p], Nobody(), {}, {}, NOW)
        self.assertEqual(a, [])                     # first seen now: the grace starts
        seen = {f'conflict:5:{p["head"][:12]}': NOW - 3600}
        a, f, keys = rules.plan_prs(rcfg(), [p], Nobody(), seen, {}, NOW)
        self.assertEqual([x['type'] for x in a], ['queue.writer'])
        queued = {a[0]['key']: {'id': 'w', 'at': NOW}}
        a2, f2, _ = rules.plan_prs(rcfg(), [p], Nobody(), seen, queued, NOW)
        self.assertEqual(a2, [])                    # runs again: one writer per head
        self.assertTrue(f2[0]['handled'])
        for work in (Nobody(busy=[5]), Nobody(unknown=True)):
            a3, _, _ = rules.plan_prs(rcfg(), [p], work, seen, {}, NOW)
            self.assertEqual(a3, [], 'somebody (or maybe somebody) has it: no writer')
        busy = view(pr(5, mergeable='CONFLICTING', updatedAt=iso(NOW - 60)))
        self.assertEqual(rules.plan_prs(rcfg(), [busy], Nobody(), seen, {}, NOW)[0], [], 'touched a minute ago')
        held = view(pr(5, mergeable='CONFLICTING', labels=['hold']))
        self.assertEqual(rules.plan_prs(rcfg(), [held], Nobody(), seen, {}, NOW)[:2], ([], []))
        # daytime fast lane: every open PR that does not wait on the owner lands or gets a writer once quiet
        day = rcfg(stuck=dict(rcfg()['stuck'], green='queue', idle='queue'))
        prs = [view(pr(6)), view(pr(7, isDraft=True)), view(pr(8, checks='PENDING')),
               view(pr(10, labels=['status:needs-owner-decision'])), view(pr(12, updatedAt=iso(NOW - 600)))]
        seen = {f'{k}:{n}:{prs[i]["head"][:12]}': NOW - 3600 for i, (k, n) in enumerate([('green', 6), ('idle', 7)])}
        a, f, _ = rules.plan_prs(day, prs, Nobody(), seen, {}, NOW)
        self.assertEqual([(x['kind'], x['pr']) for x in a], [('green', 6), ('idle', 7)])
        self.assertEqual([(x['kind'], x['ref']) for x in f if not x['handled']], [('pr.owner', '#10')])
        # parked on purpose (red by design, waiting for upstream): no writer of any kind, listed with its reason
        # (a title that only mentions parking is not parked)
        pk = [view(pr(40, checks='FAILURE', title='Desktop updates (parked for upstream #17588)')),
              view(pr(41, mergeable='CONFLICTING', labels=['parked'])), view(pr(42, title='Un-parked: go')),
              view(pr(43, title='Caretaker: parked PRs get none; show parked PRs')),
              view(pr(44, checks='FAILURE', title='[parked] waits for the new API')),
              view(pr(45, title='feat(parked): report (parked PRs listed apart)')),
              view(pr(46, checks='FAILURE', title='Mobile push (Parked until 2027)'))]
        sk = {f'{k}:{n}:{pk[i]["head"][:12]}': NOW - 3600 for i, (k, n) in enumerate(
            [('red', 40), ('conflict', 41), ('green', 42), ('green', 43), ('red', 44), ('green', 45), ('red', 46)])}
        pa, pf, _ = rules.plan_prs(dict(day, parkedLabels=['parked']), pk, Nobody(), sk, {}, NOW)
        self.assertEqual([x['pr'] for x in pa], [42, 43, 45])
        text = report.render('r', 'write', pf, [], [], NOW, 5)[0]
        self.assertIn('**Parked (4)**: #40 (parked for upstream #17588); #41 (label parked); #44 (parked); '
                      '#46 (Parked until 2027)', text)
        self.assertEqual(rules.plan_prs(rcfg(), prs[:2], Nobody(), seen, {}, NOW)[0], [], 'report mode: idleHours')

    def test_ci_cause_rerun_once_then_the_bypass_writer(self):
        def job(*steps, c='failure'):
            return {'id': 1, 'name': 'j', 'conclusion': c, 'runner': 'x', 'steps': [list(s) for s in steps]}
        self.assertEqual(rules.job_cause(job(('Set up job', 'success'), ('Run actions/checkout@v4', 'failure'),
                                             ('Run tests', 'skipped'))), 'infra')
        self.assertEqual(rules.job_cause(job()), 'infra', 'lost runner: no step ran')
        self.assertEqual(rules.job_cause(job(('Check out the default branch and fetch the commits', 'failure'))),
                         'infra')
        tests_red = job(('Checkout', 'success'), ('Run tests', 'failure'))
        self.assertEqual(rules.job_cause(tests_red), 'real')
        self.assertEqual(rules.job_cause(tests_red, flaky=[r'bg-guard\.test'], log='FAIL bg-guard.test.ts'), 'flaky')
        self.assertIsNone(rules.job_cause(job(c='success')))
        names = [{'name': n} for n in ('Test 1', 'fork-ci-result', 'fork-full-result')]
        self.assertEqual(rules.drop_summaries(names, ['infra', 'real', 'real']), ['infra', None, None])
        self.assertEqual(rules.drop_summaries(names, [None, 'real', None]), [None, 'real', None], 'alone: real')
        run1 = {'id': 5, 'name': 'Fast', 'status': 'completed', 'conclusion': 'failure', 'attempt': 1}
        self.assertEqual(rules.plan_ci([run1], {5: ['infra', None]}), ([run1], []))
        self.assertIsNone(rules.plan_ci([run1], {5: ['infra', 'real']}), 'a real failure: an ordinary red PR')
        self.assertIsNone(rules.plan_ci([dict(run1, status='in_progress')], {}), 'not finished')
        self.assertEqual(rules.plan_ci([dict(run1, attempt=2)], {5: ['flaky']}), ([], [dict(run1, attempt=2)]))
        p = view(pr(5, checks='FAILURE'))
        a, f, _ = rules.plan_prs(rcfg(), [p], Nobody(), {}, {}, NOW, {5: ([run1], [])})
        self.assertEqual([(x['type'], x['run']) for x in a], [('ci.rerun', 5)])
        a, f, _ = rules.plan_prs(rcfg(), [p], Nobody(), {}, {}, NOW, {5: ([], [dict(run1, attempt=2)])})
        self.assertEqual([(x['type'], x['kind']) for x in a], [('queue.writer', 'infra')], 'no grace: CI ran twice')
        a, f, _ = rules.plan_prs(rcfg(), [p], Nobody(), {}, {}, NOW, {5: {'stop': 'runner services are paused'}})
        self.assertEqual((a, [(x['kind'], x['handled']) for x in f]), ([], [('ci.owner', False)]), 'owner, no writer')

    def test_delivered_issue_closes_only_when_clear(self):
        m = view(pr(9, state='MERGED', merged=True, mergedAt=iso(NOW - 600), closes=[3]))
        m['headRef'] = None
        iss = {3: {'number': 3, 'kind': 'issue', 'closed': False, 'closedAt': None, 'labels': [], 'body': ''}}
        a, f = rules.plan_merged(rcfg(), [m], iss, [], 'main', NOW)
        self.assertEqual([x['type'] for x in a], ['issue.close'])
        cases = {
            'owner label': dict(iss[3], labels=['status:needs-owner-decision']),
            'open steps': dict(iss[3], body='<!-- issue-state -->\n- [ ] S1 x\n<!-- /issue-state -->'),
        }
        for why, i in cases.items():
            a, f = rules.plan_merged(rcfg(), [m], {3: i}, [], 'main', NOW)
            self.assertEqual(a, [], why)
            self.assertEqual(f[0]['kind'], 'issue.delivered-open', why)
        reopened = dict(iss[3], closedAt=iso(NOW - 300))      # closed after the merge, then opened again
        self.assertEqual(rules.plan_merged(rcfg(), [m], {3: reopened}, [], 'main', NOW), ([], []))
        self.assertEqual(rules.plan_merged(rcfg(), [m], iss, [], 'main', NOW, {'close:3:9': NOW})[0], [])
        a, f = rules.plan_merged(rcfg(issueState=True), [m], iss, [], 'main', NOW)
        self.assertEqual(a, [])
        other = dict(m, base='dev')
        self.assertEqual(rules.plan_merged(rcfg(), [other], iss, [], 'main', NOW)[0], [])

    def test_merged_branch_deleted_only_when_untouched_and_unused(self):
        m = view(pr(9, state='MERGED', merged=True, mergedAt=iso(NOW - 600)))
        m['headRef'] = {'name': 'b9', 'oid': m['head']}
        self.assertEqual([x['type'] for x in rules.plan_merged(rcfg(), [m], {}, [], 'main', NOW)[0]],
                         ['branch.delete'])
        moved = dict(m, headRef={'name': 'b9', 'oid': 'f' * 40})
        a, f = rules.plan_merged(rcfg(), [moved], {}, [], 'main', NOW)
        self.assertEqual((a, f[0]['kind']), ([], 'branch.moved'))
        user = view(pr(10, baseRefName='b9'))
        self.assertEqual(rules.plan_merged(rcfg(), [m], {}, [user], 'main', NOW)[0], [])
        # with prune on, prune alone deletes branches (its keeps: config globs, parent PRs, worktrees, agents)
        kept = dict(m, headRef={'name': 'fork-follow/x', 'oid': m['head']})
        c = {'stateDir': '/x', 'prune': {}, 'repos': [rcfg(prune={'keep': ['fork-follow/*'], 'prRepos': ['up/r']})]}
        prune.check_config(c, c['repos'])
        self.assertEqual(rules.plan_merged(c['repos'][0], [m, kept], {}, [], 'main', NOW), ([], []))

    def test_board(self):
        b = {'status': {'field': 'Status', 'done': 'Done', 'inProgress': 'In Progress', 'ready': 'Ready',
                        'promoteFrom': ['', 'Ready'], 'keepWhenClosed': []}, 'claimHours': 24}

        def item(i, status, closed=False, kind='issue', upd=NOW - 7200):
            return {'id': f'I{i}', 'archived': False, 'type': 'ISSUE', 'updatedAt': iso(upd), 'status': status,
                    'content': {'repo': REPO, 'number': i, 'kind': kind, 'closed': closed, 'merged': False,
                                'draft': False, 'updatedAt': iso(upd), 'labels': []}}
        board = {'closed': False, 'items': [item(1, 'Ready', closed=True), item(2, 'Done'), item(3, 'Ready'),
                                            item(4, 'In Progress', upd=NOW - 3 * 86400),
                                            item(5, 'In Progress', upd=NOW - 3 * 86400),
                                            dict(item(6, 'Ready'), content=dict(item(6, '')['content'],
                                                                                repo='x/other', closed=True))]}
        prs = [view(pr(30, closes=[3]))]
        a, f = rules.plan_board(b, board, [REPO], {REPO: prs}, Nobody(), {'I4': 'In Progress'}, NOW)
        self.assertEqual(sorted((x['item'], x['to']) for x in a),
                         [('I1', 'Done'), ('I3', 'In Progress'), ('I4', 'Ready')])
        self.assertEqual(sorted((x['ref'], x['kind']) for x in f),
                         [(f'{REPO}#2', 'board.open-done'), (f'{REPO}#5', 'board.stale-claim')])
        a, f = rules.plan_board(dict(b, releaseClaims=True), board, [REPO], {REPO: prs}, Nobody(), {}, NOW)
        self.assertIn(('I5', 'Ready'), [(x['item'], x['to']) for x in a])   # a dead agent's claim is released
        a, f = rules.plan_board(b, board, [REPO], {}, Nobody(), {}, NOW)     # PRs not read: only closed -> Done
        self.assertEqual([(x['item'], x['to']) for x in a], [('I1', 'Done')])

    def test_bulk_guard_holds_a_type_over_its_limit(self):
        acts = [{'type': 'issue.close', 'key': str(i)} for i in range(6)] + [{'type': 'board.status', 'key': 'b'}]
        kept, f, held = rules.bulk_guard(acts)
        self.assertEqual(([x['key'] for x in kept], len(held), f[0]['kind']), (['b'], 6, 'bulk-guard'))

    def test_docs_stale_only_when_everything_named_is_closed(self):
        lines = ['- waiting on #5 and #6', '- waiting on #5', '- #5 merged, done', '```', 'queued #5', '```',
                 '- game waits for #5', '- next: o/r#5', '- waiting on #8']
        c = docs.candidates(lines, REPO, {'game': 'o/sky'})
        st = {(REPO, 5): {'closed': True}, (REPO, 6): {'closed': False}}
        self.assertEqual([x['line'] for x in docs.stale(c, st)], [2, 8])
        self.assertEqual(docs.candidates(['# Handoff (generated by a tool)'] + lines, REPO, {}), [])


class Apply(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.w = World()
        self.j = apply.Journal(os.path.join(self.tmp, 'journal.jsonl'))

    def ctx(self, **k):
        c = {'cfg': rcfg(), 'repo': REPO, 'queued': {}, 'docQueued': {}, 'owned': {}, 'leave': {}}
        c.update(k)
        return c

    def test_reread_wins_over_the_plan_and_shadow_writes_nothing(self):
        self.w.issues[3] = issue(3)
        self.w.prs[9] = pr(9, state='MERGED', merged=True, mergedAt=iso(NOW - 600), closes=[3])
        a = {'type': 'issue.close', 'key': 'close:3:9', 'issue': 3, 'pr': 9, 'mergedAt': iso(NOW - 600),
             'closedAt': None}
        self.assertEqual(apply.Applier(self.w, self.j, False, now=lambda: NOW).apply(a, self.ctx())[0], 'would')
        self.assertEqual(self.w.writes, [])
        self.w.issues[3]['labels'] = ['status:needs-owner-decision']        # a person acted in between
        self.assertEqual(apply.Applier(self.w, self.j, True, now=lambda: NOW).apply(a, self.ctx())[0], 'skip')
        self.w.issues[3]['labels'] = []
        self.w.timeline[3] = [{'event': 'reopened', 'created_at': iso(NOW - 300)}]
        ctx = self.ctx()
        self.assertEqual(apply.Applier(self.w, self.j, True, now=lambda: NOW).apply(a, ctx)[0], 'skip')
        self.assertIn('close:3:9', ctx['leave'])
        self.w.timeline[3] = []
        self.assertEqual(apply.Applier(self.w, self.j, True, now=lambda: NOW).apply(a, self.ctx())[0], 'done')
        self.assertEqual(self.w.writes[0], ('close', 3))
        self.assertEqual(len(self.j.since(0)), 1)

    def test_branch_with_new_commits_is_kept_and_an_odd_name_is_quoted(self):
        self.w.branches['b9'] = 'f' * 40
        a = {'type': 'branch.delete', 'key': 'k', 'branch': 'b9', 'sha': '9' * 40, 'pr': 9}
        self.assertEqual(apply.Applier(self.w, self.j, True, now=lambda: NOW).apply(a, self.ctx())[0], 'skip')
        self.assertEqual(self.w.writes, [])
        self.w.branches['fix#2?x'] = '9' * 40
        a = dict(a, key='k2', branch='fix#2?x')
        self.assertEqual(apply.Applier(self.w, self.j, True, now=lambda: NOW).apply(a, self.ctx())[0], 'done')
        self.assertEqual(self.w.writes, [('delete', 'fix#2?x')])

    def test_writer_rechecks_competing_work_through_add(self):
        filler = Path(HERE).parents[1] / 'slot-filler/bin/slot-filler'
        self.w.prs[44] = pr(44, mergeable='CONFLICTING')
        p, cfg = view(self.w.prs[44]), rcfg()
        t3 = mock.Mock()
        t3.children.return_value = {'children': []}
        for change in ('edit', 'unlink', 'edit at add', 'new job at add', 'unrelated', 'ended', 'corrected start'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as root:
                queue, state, conf = (Path(root, name) for name in ('queue', 'state', 'config.json'))
                queue.mkdir()
                paths = dict(queueDir=str(queue), stateDir=str(state))
                conf.write_text(
                    json.dumps(
                        dict(
                            paths, parentThreadId='t1', repo=REPO, machines={'here': {'maxAgents': 1, 'maxWriters': 1}}
                        )
                    )
                )
                brief = Path(root, 'work.md')
                brief.write_text('Other work')
                job = dict(
                    id='job',
                    kind='writer',
                    title='Work',
                    brief=str(brief),
                    repo='o/other' if change == 'unrelated' else REPO,
                )
                target = 'Use origin/lonely and v2 for PR #44'
                path = queue / 'job.json'
                if change in ('ended', 'corrected start'):
                    path = queue / 'started/job.json'
                    path.parent.mkdir()
                    brief.write_text(target)
                    job.update(parentThreadId='t1', taskId='done')
                    t3.children.return_value = {
                        'children': [dict(taskId='done', live=False), dict(taskId='live', title='Work', live=True)]
                    }
                path.write_text(json.dumps(job))
                work = cli.Work(str(queue), REPO, ['t1'], t3, state_dir=str(state)).load()
                self.assertEqual(work.names(REPO, 43), [])
                if change == 'edit':
                    brief.write_text(target)
                if change in ('unlink', 'unrelated'):
                    brief.unlink()
                seen = {f'conflict:44:{p["head"][:12]}': NOW - 3600}
                plan, _, _ = rules.plan_prs(cfg, [p], work, seen, {}, NOW)

                def submit(cmd, **kw):
                    if change == 'corrected start':
                        path.write_text(json.dumps(dict(job, taskId='live')))
                    if change == 'edit at add':
                        brief.write_text(target)
                    if change == 'new job at add':
                        (queue / 'other.json').write_text(json.dumps(dict(job, id='other', title=target)))
                    return subprocess.run(cmd, **kw)

                command = [sys.executable, '-I', '-B', str(filler), '--config', str(conf)]
                ap = apply.Applier(
                    self.w, self.j, True, dict(paths, command=command), root, now=lambda: NOW, run=submit
                )
                ctx = self.ctx(cfg=cfg, work=work)
                for action in plan:
                    ap._queue_writer(action, ctx)
                expected = change in ('unrelated', 'ended')
                self.assertEqual(bool(list(queue.glob('care-*.json'))), expected)
                self.assertEqual(bool(ctx['queued']), expected)
                if change == 'corrected start':
                    self.assertEqual(work.refresh().names(REPO, 44), ['live task job'])

    def test_filler_call_matches_the_slot_filler_cli(self):
        """The real slot filler of this repository reads the call and takes the items the caretaker really makes, with
        every field a writer config can set (#3071: `add` refused `head`, so no stuck PR ever got a writer)."""
        filler = os.path.join(os.path.dirname(os.path.dirname(HERE)), 'slot-filler', 'bin', 'slot-filler')
        ap = apply.Applier(self.w, self.j, True, {'command': [sys.executable, '-I', '-B', filler, '--config',
                                                              os.path.join(self.tmp, 'none.json')]},
                           self.tmp, now=lambda: NOW)
        got, why = ap._add('care-x', {'id': 'care-x', 'kind': 'writer'})
        self.assertEqual(got, 'error')                          # a missing config is its answer, not a usage error
        self.assertNotIn('usage', why)
        self.assertNotIn('unrecognized', why)
        queue, conf = os.path.join(self.tmp, 'queue'), os.path.join(self.tmp, 'none.json')
        with open(conf, 'w') as f:
            json.dump({'queueDir': queue, 'stateDir': os.path.join(self.tmp, 'filler'), 'parentThreadId': 't1',
                       'repo': REPO, 'machines': {'here': {'maxAgents': 1, 'maxWriters': 1}}}, f)
        ap.filler['localMachine'] = 'here'
        cfg = rcfg(writer={'parentThreadId': 't1', 'priority': 5, 'model': 'claude-opus-5-5', 'effort': 'high',
                           'machines': ['here'], 'account': 'claudeAgent', 'capacityMb': 1536})
        self.w.prs[5] = pr(5, mergeable='CONFLICTING')
        p = view(self.w.prs[5])
        plan, _, _ = rules.plan_prs(cfg, [p], Nobody(), {f'conflict:5:{p["head"][:12]}': NOW - 3600}, {}, NOW)
        doc = {'type': 'queue.doc', 'name': 'HANDOFF.md', 'path': 'docs/HANDOFF.md', 'fileKey': 'handoff',
               'digest': 'abcdef1234', 'lines': [{'line': 3, 'refs': ['#7'], 'text': 'working on #7'}]}
        os.mkdir(queue)
        t3 = mock.Mock()
        t3.children.return_value = {'children': []}
        work = cli.Work(queue, REPO, ['t1'], t3, state_dir=os.path.join(self.tmp, 'filler')).load()
        for a, n, expected in ((plan[0], 1, 'done'), (plan[0], 1, 'skip'), (doc, 2, 'done')):
            got = getattr(ap, '_' + a['type'].replace('.', '_'))(a, self.ctx(cfg=cfg, work=work))
            self.assertEqual(got[0], expected, got[1])
            self.assertEqual(len([x for x in os.listdir(queue) if x.endswith('.json')]), n)
        with open(os.path.join(queue, f'care-r-conflict-5-{p["head"][:7]}.json')) as f:
            self.assertEqual({k: v for k, v in json.load(f).items() if k in ('pr', 'head')}, {'pr': 5, 'head': p['head']})

    def test_a_tidy_writer_runs_at_the_writers_effort_never_a_fixed_medium(self):
        """#2468: a tidy writer takes the configured writer's effort, as a PR writer does; without one the slot
        filler's default (high) applies."""
        added = []
        ap = apply.Applier(self.w, self.j, True, {'command': ['filler']}, self.tmp, now=lambda: NOW)
        ap._add = lambda iid, item: added.append(item) or ('ok', 'queued')
        a = {'type': 'queue.doc', 'name': 'HANDOFF.md', 'path': 'docs/HANDOFF.md', 'fileKey': 'handoff',
             'digest': 'abcdef1234', 'lines': [{'line': 3, 'refs': ['#7'], 'text': 'working on #7'}]}
        for writer, effort in (({'parentThreadId': 't1'}, None), ({'parentThreadId': 't1', 'effort': 'xhigh'}, 'xhigh')):
            self.assertEqual(ap._queue_doc(a, self.ctx(cfg=rcfg(writer=writer)))[0], 'done')
            self.assertEqual(added[-1].get('effort'), effort)

    def test_queue_cancel_moves_the_file_marked_once(self):
        q = os.path.join(self.tmp, 'queue')
        os.makedirs(q)
        p = os.path.join(q, 'w-1.json')
        with open(p, 'w') as f:
            json.dump({'id': 'w-1', 'kind': 'writer', 'pr': 1}, f)
        mt = os.path.getmtime(p)
        filler = {'queueDir': q, 'stateDir': self.tmp, 'command': ['x']}
        a = {'type': 'queue.cancel', 'key': 'cancel:w-1', 'path': p, 'id': 'w-1', 'pr': 1, 'mtime': mt, 'why': 'w'}
        ap = apply.Applier(self.w, self.j, True, filler, self.tmp, now=lambda: NOW)
        self.assertEqual(ap.apply(dict(a, mtime=mt - 1), self.ctx())[0], 'skip')     # changed since the read
        self.assertEqual(ap.apply(a, self.ctx())[0], 'done')
        with open(os.path.join(self.tmp, 'cancelled', 'w-1.json')) as f:
            self.assertEqual(json.load(f)['cancelled']['by'], 'caretaker')
        self.assertEqual(ap.apply(a, self.ctx())[0], 'skip')                         # runs again: gone


class Cycle(unittest.TestCase):
    """The whole cycle against the fake GitHub: what it does, and that it does it once."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        w = self.w = World()
        w.issues[3] = issue(3)
        w.issues[4] = issue(4)
        w.prs[9] = pr(9, state='MERGED', merged=True, mergedAt=iso(NOW - 600), closedAt=iso(NOW - 600),
                      updatedAt=iso(NOW - 600), closes=[3])
        w.branches['b9'] = w.prs[9]['headRefOid']
        w.prs[11] = pr(11, mergeable='CONFLICTING', updatedAt=iso(NOW - 7200))
        w.items = {'I3': {'ref': 3, 'status': 'Ready', 'updatedAt': iso(NOW - 7200)},
                   'I9': {'ref': 9, 'status': 'In Progress', 'updatedAt': iso(NOW - 7200)}}
        self.added = []
        self.cfg = {'mode': 'write', 'stateDir': self.tmp, 'every': dict(cli.EVERY, board=0, heartbeat=10 ** 6),
                    'maxClosingScale': 1, 'aliases': {}, 'docs': [], 'filler': {
                        'command': ['filler'], 'queueDir': os.path.join(self.tmp, 'q'), 'stateDir': self.tmp},
                    'repos': [dict(rcfg(), reportIssue=1)],
                    'boards': [{'ownerType': 'user', 'owner': 'o', 'number': 1, 'repos': [REPO], 'reportTo': 'r',
                                'name': 'o-1', 'claimHours': 24,
                                'status': {'field': 'Status', 'done': 'Done', 'inProgress': 'In Progress',
                                           'ready': 'Ready', 'promoteFrom': ['', 'Ready'],
                                           'keepWhenClosed': []}}]}

    def run_filler(self, cmd, **k):
        with open(cmd[-1]) as f:
            it = json.load(f)
        known = it['id'] in self.added
        self.added.append(it['id'])
        self.last_item = it

        class P:
            returncode = 0
            stdout = json.dumps({'state': 'queued' if not known else 'inQueue', 'id': it['id']})
            stderr = ''
        return P()

    def cycle(self, now=NOW, work=None):
        work = work or Nobody()
        return cli.cycle(self.cfg, self.w, work, now, run=self.run_filler)

    def test_runs_again_stops_half_way_and_empty_state(self):
        self.w.prs[11]['committedAt'] = iso(NOW - 7200)
        old = NOW - 5 * 86400                              # older than a normal run's window: full scans only
        self.w.prs[8] = pr(8, state='MERGED', merged=True, mergedAt=iso(old), closedAt=iso(old), updatedAt=iso(old))
        self.w.branches['b8'] = self.w.prs[8]['headRefOid']
        self.cfg['mode'] = 'shadow'                        # a shadow run first: writes nothing ...
        self.cycle(NOW - 60)
        self.assertEqual(self.w.writes, [])
        self.cfg['mode'] = 'write'                         # ... and its full scan does not hold back the first write run
        s = self.cycle()
        writes = list(self.w.writes)
        kinds = sorted(x[0] for x in writes)
        self.assertIn(('close', 3), writes)
        self.assertIn(('delete', 'b9'), writes)
        self.assertIn(('delete', 'b8'), writes)
        self.assertIn(('status', 'I9', 'Done'), writes)
        self.assertEqual(kinds.count('comment'), 2)        # the closing note and the report
        self.assertEqual(self.added, [])                   # #11 first seen now: its grace starts
        # runs again: nothing new to write (the report is unchanged and its heartbeat is not due)
        self.w.writes.clear()
        self.cycle(NOW + 60)
        self.assertEqual(self.w.writes, [])
        # after the grace: one writer for #11; a run that stopped before saving its state asks again, and the
        # filler's add is the same item (one id per head)
        self.cycle(NOW + 3600)
        self.assertEqual(len(self.added), 1)
        # it names its PR and head: the filler checks both right before it starts and drops it when either moved
        self.assertEqual(self.last_item['ownerChoices']['type'], 'none')
        self.assertEqual((self.last_item['pr'], self.last_item['head']), (11, self.w.prs[11]['headRefOid']))
        os.remove(os.path.join(self.tmp, 'state.json'))
        self.cycle(NOW + 3660)
        self.cycle(NOW + 3660 + 3600)
        self.assertEqual(len(set(self.added)), 1)
        self.assertNotIn(('close', 3), self.w.writes)
        self.assertEqual(s['repos']['r']['errors'], [])

    def test_red_writer_once_per_head_and_failing_check_and_none_when_its_cause_is_told(self):
        w = self.w
        w.prs[30] = pr(30, checks='FAILURE')
        head = w.prs[30]['headRefOid']
        w.runs[601] = {'id': 601, 'name': 'Lint', 'workflow_id': 1, 'status': 'completed', 'conclusion': 'failure',
                       'attempt': 1, 'head': head, 'jobs': []}
        lint = f'care-r-red-30-{head[:7]}-' + apply.digest('Lint')[:6]
        reads, rest = [], w.rest
        w.rest = lambda m, path, body=None: (reads.append(path), rest(m, path, body))[1]
        self.cfg['mode'] = 'shadow'                        # shadow: no writer, and no comment read for one
        self.cycle(NOW)
        self.cycle(NOW + 3600)
        self.assertEqual([i for i in self.added if '-red-' in i], [])
        self.assertEqual([p for p in reads if '/comments' in p], [])
        self.cfg['mode'] = 'write'
        self.cycle(NOW + 3650)                             # quiet past the grace: one writer for (#30, head, Lint)
        self.cycle(NOW + 3700)                             # runs again: no second one
        self.assertEqual([i for i in self.added if '-red-' in i], [lint])
        with open(os.path.join(self.tmp, 'items', lint + '.json')) as f:
            brief = json.load(f)['brief']
        with open(brief) as f:
            self.assertIn(rules.red_mark(head, ['Lint']), f.read())
        # the writer told the cause in a comment; the state is lost: that comment, not a second writer
        # (a mark with a typo is skipped, not a crash; a mark by someone without write access does not count)
        w.comments[88] = {'id': 88, 'issue': 'repos/o/r/issues/30/comments', 'author_association': 'OWNER',
                          'body': f'<!-- caretaker-red head={head} checks=[[1]] -->'}
        w.comments[90] = {'id': 90, 'issue': 'repos/o/r/issues/30/comments', 'author_association': 'OWNER',
                          'body': 'stale base, not this PR\n' + rules.red_mark(head, ['Lint'])}
        self.assertIsNone(rules.red_told([{'body': rules.red_mark(head, ['Lint']), 'association': 'NONE'}], head,
                                         ['Lint']))
        os.remove(os.path.join(self.tmp, 'state.json'))
        self.cycle(NOW + 3800)
        self.cycle(NOW + 7400)
        self.cycle(NOW + 7500)
        self.assertEqual([i for i in self.added if '-red-' in i], [lint])
        with open(os.path.join(self.tmp, 'report-r.md')) as f:
            self.assertIn('its cause is in a PR comment at this head', f.read())
        # a check that newly fails at the same head: one more writer, for it
        w.runs[602] = dict(w.runs[601], id=602, name='Tests', workflow_id=2)
        self.cycle(NOW + 7600)
        self.cycle(NOW + 7700)
        self.assertEqual([i for i in self.added if '-red-' in i], [lint, f'care-r-red-30-{head[:7]}-' + apply.digest('Lint\nTests')[:6]])
        # an entry from before checks were kept (or with unreadable checks) covers every check at its head
        self.assertTrue(rules.covered({'id': 'w', 'at': NOW}, ['Tests']))
        self.assertFalse(rules.covered({'id': 'w', 'at': NOW, 'checks': ['Lint']}, ['Lint', 'Tests']))
        # a check still running when the PR turns red: the writer waits for it, then one writer for all of them
        w.prs[31] = pr(31, checks='FAILURE')
        h31 = w.prs[31]['headRefOid']
        w.runs[611] = dict(w.runs[601], id=611, head=h31)
        w.runs[612] = dict(w.runs[611], id=612, name='Build', workflow_id=2, status='in_progress', conclusion=None)
        self.cycle(NOW + 8000)
        self.cycle(NOW + 11700)
        self.assertEqual([i for i in self.added if '-red-31-' in i], [])
        w.runs[612].update(status='completed', conclusion='failure')
        self.cycle(NOW + 11800)
        self.cycle(NOW + 11900)
        self.assertEqual([i for i in self.added if '-red-31-' in i],
                         [f'care-r-red-31-{h31[:7]}-' + apply.digest('Build\nLint')[:6]])

    def test_red_before_tests_reruns_once_then_bypass_writer_and_names_the_runner(self):
        w = self.w
        self.cfg['repos'][0]['stuck']['infra'] = 'rerun'
        self.cfg['runnerAlert'] = {'hours': 6, 'jobs': 3}
        infra = [['Set up job', 'success'], ['Run actions/checkout@v4', 'failure'], ['Run tests', 'skipped']]
        for n, steps, rid in ((20, infra, 501), (21, [['Checkout', 'success'], ['Run tests', 'failure']], 503),
                              (22, infra, 504)):
            w.prs[n] = pr(n, checks='FAILURE')
            w.runs[rid] = {'id': rid, 'name': f'Fast {n}', 'workflow_id': 1, 'status': 'completed',
                           'conclusion': 'failure', 'attempt': 1, 'head': w.prs[n]['headRefOid'],
                           'jobs': [{'id': rid * 10, 'name': 'tests', 'conclusion': 'failure', 'runner': 'fleet-3',
                                     'steps': steps},
                                    {'id': rid * 10 + 1, 'name': 'fork-ci-result', 'conclusion': 'failure',
                                     'runner': 'hosted 9', 'steps': [['Require every job to pass', 'failure']]}]}
        w.runs[502] = dict(w.runs[501], id=502, workflow_id=2, conclusion='success', jobs=[])
        w.partial_runs = True                              # a runs list cut short: nothing from it
        self.cycle(NOW)
        self.assertNotIn('rerun', [x[0] for x in w.writes])
        w.partial_runs = False
        self.cycle(NOW + 60)
        self.assertEqual(sorted(x[1] for x in w.writes if x[0] == 'rerun'), [501, 504])   # not 503: tests failed
        self.cycle(NOW + 120)                              # runs again: no second rerun (the attempt moved on)
        self.assertEqual(len([x for x in w.writes if x[0] == 'rerun']), 2)
        # the rerun of #20 fails at checkout again: no third run, the owner-bypass writer at once
        w.runs[501].update(status='completed', conclusion='failure',
                           jobs=[dict(w.runs[501]['jobs'][0], id=5011)])
        w.prs[20]['checks'] = 'FAILURE'
        self.cycle(NOW + 240)
        self.assertEqual(len([x for x in w.writes if x[0] == 'rerun']), 2)
        self.assertEqual([i for i in self.added if '-infra-' in i], [f'care-r-infra-20-{w.prs[20]["headRefOid"][:7]}'])
        with open(os.path.join(self.tmp, 'report-r.md')) as f:
            self.assertIn('runner fleet-3', f.read())     # 5010, 5011 and 5040 failed before their tests ran
        # a runner service paused for its spend limit: the owner is told, no writer (one log read per attempt)
        w.runs[504].update(status='completed', conclusion='failure', jobs=[dict(w.runs[504]['jobs'][0], id=5041)])
        w.prs[22]['checks'] = 'FAILURE'
        w.logs[5041] = '2027-01-15T08:00:00Z ##[error]The runner service did not run this job: services are paused.'
        self.cycle(NOW + 270)
        self.assertNotIn(f'care-r-infra-22-{w.prs[22]["headRefOid"][:7]}', self.added)
        with open(os.path.join(self.tmp, 'report-r.md')) as f:
            self.assertIn('CI cannot run: The runner service did not run this job: services are paused.', f.read())
        # a run that stopped before saving its state: no rerun of the second attempt, the same writer id
        os.remove(os.path.join(self.tmp, 'state.json'))
        self.cycle(NOW + 300)
        self.assertEqual(len([x for x in w.writes if x[0] == 'rerun']), 2)
        self.assertEqual(len({i for i in self.added if '-infra-' in i}), 1)

    def test_unchanged_reads_cost_no_quota_and_any_change_reads_again(self):
        w = self.w
        self.cfg['repos'][0]['stuck']['infra'] = 'rerun'
        self.cfg['every']['board'] = 10
        w.prs[20] = pr(20, checks='FAILURE')
        w.runs[601] = {'id': 601, 'name': 'Fast', 'workflow_id': 1, 'status': 'completed', 'conclusion': 'failure',
                       'attempt': 1, 'head': w.prs[20]['headRefOid'], 'jobs': [
                           {'id': 6010, 'name': 'tests', 'conclusion': 'failure', 'runner': 'r',
                            'steps': [['Run tests', 'failure']]}]}
        state = os.path.join(self.tmp, 'state.json')

        def calls(now):
            w.calls = {'rest': 0, 'graphql': 0, 'writes': 0, 'notModified': 0}
            s = self.cycle(now)
            self.assertEqual(s['repos']['r']['errors'], [])
            return dict(w.calls)

        calls(NOW)                                         # plans the close of #3: the next run scans again
        calls(NOW + 60)
        quiet = calls(NOW + 120)                           # nothing changed: open PRs only, runs list unchanged (304)
        self.assertEqual((quiet['graphql'], quiet['rest'], quiet['notModified']), (1, 0, 1))
        with open(os.path.join(self.tmp, 'report-r.md')) as f:
            self.assertIn('#20', f.read())                 # the red PR's finding is still reported
        w.prs[12] = pr(12, state='MERGED', merged=True, mergedAt=iso(NOW + 150), closedAt=iso(NOW + 150),
                       updatedAt=iso(NOW + 150), closes=[4])
        w.runs[601]['attempt'] = 2                         # a merge and a new run attempt: both read again
        busy = calls(NOW + 180)
        self.assertGreater(busy['graphql'], 1)
        self.assertEqual(busy['notModified'], 0)
        self.assertIn(('close', 4), w.writes)
        calls(NOW + 240)
        self.assertEqual(calls(NOW + 300)['graphql'], 1)
        self.assertGreater(calls(NOW + 240 + 1800)['graphql'], 1)   # every.merged minutes: scanned anyway
        # old, empty or hand-edited state: everything is read again, nothing breaks
        with open(state) as f:
            st = json.load(f)
        st['repos']['r']['runsEtag'] = {w.prs[20]['headRefOid']: {'etag': 'x', 'runs': 'bad'}}
        st['repos']['r']['mergedMark'] = 7
        with open(state, 'w') as f:
            json.dump(st, f)
        again = calls(NOW + 240 + 1860)
        self.assertEqual((again['notModified'], again['graphql'] > 1), (0, True))
        os.remove(state)
        again = calls(NOW + 240 + 1920)
        self.assertEqual((again['notModified'], again['graphql'] > 1), (0, True))

    def test_partial_or_unreadable_answers_close_nothing(self):
        self.w.partial = True                              # open PRs and board: a count that does not add up
        s = self.cycle()
        self.assertEqual([x for x in self.w.writes if x[0] in ('close', 'delete', 'status')], [])
        self.assertTrue(s['repos']['r']['errors'])
        self.w.partial = False
        self.w.prs[11]['committedAt'] = iso(NOW - 7200)
        self.cycle(NOW + 3600, work=Nobody(unknown=True))  # T3 unreadable: nobody is known to be free
        self.assertEqual(self.added, [])

    def test_prune_writes_only_when_both_modes_say_write_and_its_details_stay_local(self):
        calls, real = [], prune.run_pass
        self.w = World()
        pin = {'name': 'deploy', 'command': ['sh', '-c', 'echo private >&2; echo offline >&2; exit 7']}
        self.cfg.update(boards=[], prune={'pins': [pin], 'worktrees': [
            {'name': 'trees', 'command': ['echo', 'worktree repo']}]}, repos=[
                rcfg(name=n, repo=f'o/{n}', prune={'branches': False, 'tags': [{'match': '*', 'keep': 1}]})
                for n in ('alpha', 'beta')])
        prune.check_config(self.cfg, self.cfg['repos'])

        def fetch(path, etag):
            if path.count('/') == 2:
                return 200, None, {'full_name': path[6:], 'default_branch': 'main'}
            return 200, None, {'workflow_runs': []} if '/actions/runs' in path else []

        def fake(cfg, gh, work, now, write, save=True, **k):
            calls.append((write, save))
            return real(cfg, gh, work, now, write, save=save, fetch=fetch)

        def cycle(i, mode='write', pmode='write', dry=False):
            self.cfg['mode'], self.cfg['prune']['mode'] = mode, pmode
            with redirect_stderr(io.StringIO()) as err:
                cli.cycle(self.cfg, self.w, Nobody(), NOW + i * 3600, dry_run=dry, run=self.run_filler)
            return err.getvalue().splitlines()

        prune.run_pass = fake
        try:
            first = cycle(0, mode='shadow')
            self.assertEqual(len(first), 1)
            self.assertIn('alpha, beta', first[0])
            self.assertIn('pinned files deploy: exit 7: private offline', first[0])
            self.assertEqual(cycle(1, pmode='shadow'), [])
            pin['command'][-1] = 'echo private-busy >&2; exit 7'
            cycle(2, dry=True)
            changed = cycle(3)
            self.assertEqual(len(changed), 1)
            self.assertIn('exit 7: private-busy', changed[0])
            self.assertEqual(calls, [(False, True), (False, True), (False, False), (True, True)])
            with open(os.path.join(self.tmp, 'report-alpha.md')) as f:
                text = f.read()
            self.assertIn('prune: 1 problem', text)
            self.assertNotIn('private', text)
            self.assertNotIn('exit 7', text)
            pin['command'] = ['echo', 'ok']
            cleared = cycle(4)
            self.assertEqual(len(cleared), 1)
            self.assertIn('cleared', cleared[0])
            self.assertEqual(cycle(5), [])
        finally:
            prune.run_pass = real

    def test_old_state_file_and_corrupt_journal_are_read(self):
        with open(os.path.join(self.tmp, 'state.json'), 'w') as f:
            json.dump({'repos': {'r': {'seen': {'old': 1}}}}, f)         # an older state: keys added since missing
        with open(os.path.join(self.tmp, 'journal.jsonl'), 'w') as f:
            f.write('{"t": 1, "type": "issue.close"}\n{"cut half')           # a line cut by a stop half-way
        s = self.cycle()
        self.assertEqual(s['repos']['r']['errors'], [])
        with open(os.path.join(self.tmp, 'state.json')) as f:
            self.assertNotIn('old', json.load(f)['repos']['r']['seen'])

    def test_red_main_is_the_top_line_told_once_reminded_and_gone_when_green(self):
        w, told = self.w, []
        self.cfg['repos'][0]['mainRed'] = {'workflows': ['daily.yml'], 'threadId': 'orch', 'remindMinutes': 120,
                                           'fixLabel': 'merge-first'}
        t3 = type('T3', (), {'down': False})()

        def notify(thread, rid, text):
            if t3.down:
                raise OSError('T3 down')
            told.append((thread, rid, text))
            return {'state': 'sent'}
        t3.notify = notify
        work = Nobody()
        work.t3 = t3

        def main_run(rid, conclusion, event='push', jobs=()):
            w.runs[rid] = {'id': rid, 'name': 'Daily', 'workflow_id': 7, 'status': 'completed',
                           'conclusion': conclusion, 'attempt': 1, 'head': f'{rid:040x}', 'event': event,
                           'jobs': list(jobs) or [{'id': rid * 10, 'name': 'Tests / Lint', 'conclusion': conclusion,
                                                   'runner': 'r', 'steps': [['Lint', conclusion]]}]}
            w.on_main.setdefault('daily.yml', []).append(rid)
        main_run(601, 'success')
        main_run(602, 'failure')
        main_run(603, 'cancelled')                          # says nothing either way
        main_run(604, 'failure')
        main_run(605, 'failure', event='pull_request')      # a PR's run: not main's verdict
        s = self.cycle(work=work)
        self.assertEqual(len(told), 1)
        self.assertEqual(told[0][0], 'orch')
        self.assertIn('Tests / Lint: Lint', told[0][2])
        self.assertIn('merge-first', told[0][2])
        with open(os.path.join(self.tmp, 'report-r.md')) as f:
            text = f.read()
        self.assertLess(text.index('**Fix first (1)**'), text.index('Fixed by itself'))
        self.assertIn('2 run(s) red in a row', text)
        self.assertEqual(s['repos']['r']['errors'], [])
        # runs again: unchanged runs come back as 304 (no rate limit), nothing told again
        before = w.calls['notModified']
        self.cycle(NOW + 300, work=work)
        self.assertEqual(len(told), 1)
        self.assertGreater(w.calls['notModified'], before)
        # stops half-way (the message went, the state was not saved): told again with the same request id, which T3
        # sends once
        os.remove(os.path.join(self.tmp, 'state.json'))
        self.cycle(NOW + 360, work=work)
        self.assertEqual([x[1] for x in told], [told[0][1]] * 2)
        # T3 down at the reminder: in the report, and the same message is asked again on the next run
        t3.down = True
        s = self.cycle(NOW + 360 + 7200, work=work)
        self.assertTrue(any('T3 not told' in e for e in s['repos']['r']['errors']))
        t3.down = False
        self.cycle(NOW + 360 + 7500, work=work)
        self.assertEqual(len(told), 3)
        self.assertNotEqual(told[2][1], told[0][1])
        self.assertIn('Still red after', told[2][2])
        # shadow mode tells nobody; a green run ends the streak and its line, and sends nothing
        self.cfg['mode'] = 'shadow'
        self.cycle(NOW + 360 + 15000, work=work)
        self.assertEqual(len(told), 3)
        self.cfg['mode'] = 'write'
        main_run(606, 'success')
        self.cycle(NOW + 360 + 15300, work=work)
        self.assertEqual(len(told), 3)
        with open(os.path.join(self.tmp, 'report-r.md')) as f:
            self.assertNotIn('Fix first', f.read())
        with open(os.path.join(self.tmp, 'state.json')) as f:
            self.assertEqual(json.load(f)['repos']['r']['mainRed']['streaks'], {})
        # red again later: a new streak, told at once
        main_run(607, 'timed_out')
        self.cycle(NOW + 360 + 15600, work=work)
        self.assertEqual(len(told), 4)
        self.assertIn(':607:0', told[3][1])
        # a hand-edited or old state entry is read without a crash and without a second message
        sp = os.path.join(self.tmp, 'state.json')
        with open(sp) as f:
            st = json.load(f)
        st['repos']['r']['mainRed']['streaks']['daily.yml'].update(facts='x', jobs=5, finding='junk')
        with open(sp, 'w') as f:
            json.dump(st, f)
        s = self.cycle(NOW + 360 + 15700, work=work)
        self.assertEqual((len(told), s['repos']['r']['errors']), (4, []))
        # its failed run is being run again: unknown, not green; the line stays until a run says green
        w.runs[607].update(status='in_progress', conclusion=None, attempt=2)
        self.cycle(NOW + 360 + 15800, work=work)
        with open(os.path.join(self.tmp, 'report-r.md')) as f:
            self.assertIn('**Fix first (1)**', f.read())
        # T3 refuses the reminder: in the report on every run, and that message is not asked again
        w.runs[607].update(status='completed', conclusion='failure')
        refused = []
        t3.notify = lambda thread, rid, text: refused.append(rid) or {'state': 'refused', 'code': 'gone'}
        for t in (NOW + 360 + 15600 + 7300, NOW + 360 + 15600 + 7600):
            s = self.cycle(t, work=work)
            self.assertIn('main red: T3 refused the message (gone)', s['repos']['r']['errors'])
        self.assertEqual(len(refused), 1)
        cfg = dict(rcfg(), mainRed={'workflows': ['../x']})
        path = os.path.join(self.tmp, 'cfg.json')
        with open(path, 'w') as f:
            json.dump({'mode': 'write', 'repos': [cfg]}, f)
        with self.assertRaises(cli.ConfigError):
            cli.load_config(path)



class OnRelease(unittest.TestCase):
    """onRelease: a published release runs the machine's command until it exits 0 for that tag."""
    cycle, run_filler = Cycle.cycle, Cycle.run_filler

    def setUp(self):
        Cycle.setUp(self)
        self.log, self.code = os.path.join(self.tmp, 'asked'), os.path.join(self.tmp, 'code')
        script = os.path.join(self.tmp, 'follow')
        with open(script, 'w') as f:
            f.write(f'#!{sys.executable}\nimport sys\nopen({self.log!r}, "a").write(sys.argv[-1] + "\\n")\n'
                    f'print("golive: said " + sys.argv[-1])\nsys.exit(int(open({self.code!r}).read()))\n')
        os.chmod(script, 0o755)
        self.cfg['repos'][0]['onRelease'] = {'command': [script, '--target'], 'timeoutSeconds': 30}

    def asked(self):
        try:
            with open(self.log) as f:
                return f.read().split()
        except FileNotFoundError:
            return []

    def answer(self, code):
        with open(self.code, 'w') as f:
            f.write(str(code))

    def report(self):
        with open(os.path.join(self.tmp, 'report-r.md')) as f:
            return f.read()

    def test_runs_until_done_newest_tag_wins_and_unchanged_is_free(self):
        self.answer(0)
        self.cycle()                                        # no release yet: nothing runs, nothing wrong
        self.assertEqual(self.asked(), [])
        self.w.release = 'v1.0.0-fork.1'
        self.answer(cli.onrelease.LATER)                    # a run is going: asked again, a quiet line
        self.cycle(NOW + 300)
        self.assertIn('**In hand (2)**: #11, v1.0.0-fork.1', self.report())
        self.answer(1)                                      # refused: a line that says why, asked again
        s = self.cycle(NOW + 600)
        self.assertIn('- v1.0.0-fork.1: golive: said v1.0.0-fork.1 → asked again', self.report())
        self.assertEqual(s['repos']['r']['errors'], [])
        self.w.release = 'v1.0.0-fork.3'                    # offline meanwhile: only the newest is asked for
        self.answer(0)
        self.cycle(NOW + 900)
        before = self.w.calls['notModified']
        self.cycle(NOW + 1200)                              # done, unchanged: a free 304, nothing runs
        self.assertGreater(self.w.calls['notModified'], before)
        self.assertEqual(self.asked(), ['v1.0.0-fork.1', 'v1.0.0-fork.1', 'v1.0.0-fork.3'])
        self.assertNotIn('release.', self.report())
        os.remove(os.path.join(self.tmp, 'state.json'))     # state lost: asked once more, which says "live" again
        self.cycle(NOW + 1500)
        self.assertEqual(self.asked()[-1], 'v1.0.0-fork.3')

    def test_shadow_mode_runs_nothing_and_bad_config_is_refused(self):
        self.w.release = 'v1.0.0-fork.1'
        self.cfg['mode'] = 'shadow'
        self.cycle()
        self.assertEqual(self.asked(), [])
        self.assertIn('would run', self.report())
        for bad in ({'command': []}, {'command': ['x'], 'timeoutSeconds': 0}, {'command': 'x'}):
            with self.assertRaises(ValueError):
                cli.onrelease.check_config('r', dict(bad))


class UserInstall(unittest.TestCase):
    """caretaker-user-install --report: done only when the scheduler's own first run succeeded; nothing written on a
    pc-agents machine. The scheduler (systemctl, launchctl, log, ssh-keygen) is faked; the files are real."""

    def setUp(self):
        import importlib.machinery, importlib.util, subprocess
        from unittest import mock
        self.tmp = tempfile.mkdtemp()
        path = os.path.join(os.path.dirname(HERE), 'bin', 'caretaker-user-install')
        loader = importlib.machinery.SourceFileLoader('caretaker_user_install', path)
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(m)
        home = os.path.join(self.tmp, 'home')
        for k, v in dict(HOME=home, DEST=os.path.join(home, 'kit'), UNITS=os.path.join(home, 'units'),
                         REPORT_CONFIG=os.path.join(home, 'report.json'), KEY=os.path.join(home, '.ssh', 'key'),
                         PLIST=os.path.join(home, 'job.plist'), PC_AGENTS=(os.path.join(self.tmp, 'pc-agents'),),
                         STEP=0, NOTE=0).items():
            setattr(m, k, v)
        self.m, self.calls, self.answers = m, [], {}

        def call(argv, must=True):
            self.calls.append(argv)
            if argv[0] == 'ssh-keygen':
                f = argv[argv.index('-f') + 1]
                for path, text in ((f, 'PRIVATE'), (f + '.pub', 'ssh-ed25519 AAAAtest c')):
                    with open(path, 'w') as out:
                        out.write(text)
            out = next((v for k, v in self.answers.items() if tuple(argv[:len(k)]) == k), [(0, '')])
            code, text = out.pop(0) if len(out) > 1 else out[0]
            return subprocess.CompletedProcess(argv, code, text, '')
        m.call = call
        self.platform = mock.patch.object(sys, 'platform', 'linux')
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp)

    def report(self):
        import contextlib, io
        self.out = io.StringIO()
        with contextlib.redirect_stdout(self.out):
            return self.m.report_install('box', 'ssh keeper@100.70.0.5', ['~/projects/*'])

    def test_linux_done_only_when_the_timer_unit_s_own_run_succeeded(self):
        unit = 'ActiveState={}\nResult={}\nExecMainStatus={}\nExecMainPID={}\nInvocationID={}\n'.format
        self.answers[('systemctl', '--user', 'show')] = [
            (0, unit('inactive', 'success', 0, 0, '')),           # before: never ran
            (0, unit('inactive', 'success', 0, 0, '')),           # queued, not started yet
            (0, unit('activating', 'success', 0, 77, 'a')),       # running: told, with its pid
            (0, unit('failed', 'exit-code', 255, 0, 'a'))]
        with self.assertRaises(SystemExit) as e:
            self.report()
        self.assertIn('first scheduled run FAILED: exit 255', str(e.exception))
        self.assertIn('still running', self.out.getvalue())
        self.assertIn('(pid 77)', self.out.getvalue())
        self.assertIn(['systemctl', '--user', 'start', '--no-block', 'caretaker-report.service'], self.calls)
        timer_path = os.path.join(self.m.UNITS, 'caretaker-report.timer')
        self.assertTrue(os.path.exists(timer_path))
        with open(timer_path, encoding='utf-8') as f:
            self.assertIn('OnUnitInactiveSec=3min\n', f.read())
        # run again once the key is pinned: the old run's state is not taken for the new run; the key is made once
        self.answers[('systemctl', '--user', 'show')] = [
            (0, unit('failed', 'exit-code', 255, 0, 'a')), (0, unit('failed', 'exit-code', 255, 0, 'a')),
            (0, unit('inactive', 'success', 0, 0, 'b'))]
        self.report()
        self.assertEqual(sum(c[0] == 'ssh-keygen' for c in self.calls), 1)

    def test_an_update_keeps_the_timer_as_it_was_and_an_error_keeps_the_old_copy(self):
        import contextlib, io
        config = os.path.join(self.tmp, 'config.json')

        def install():
            self.calls.clear()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.m.install(config)
            return out.getvalue()
        enable = ['systemctl', '--user', 'enable', '--now', 'caretaker.timer']
        install()
        self.assertIn(enable, self.calls)
        self.answers[('systemctl', '--user', 'is-active')] = [(3, '')]
        self.assertIn('the timer is off, as it was', install())
        self.assertNotIn(enable, self.calls)
        self.answers[('systemctl', '--user', 'show')] = [(0, 'ActiveState=inactive\nResult=success\nInvocationID=a\n'),
                                                         (0, 'ActiveState=inactive\nResult=success\nInvocationID=b\n')]
        self.report()                                         # the reporter's first install starts its timer
        self.calls.clear()
        self.report()
        self.assertFalse([c for c in self.calls if 'enable' in c or 'start' in c], self.calls)
        old = os.path.join(self.m.DEST, 'old')
        open(old, 'w').close()
        self.answers[(sys.executable,)] = [(2, 'bad config')]
        with self.assertRaises(SystemExit):
            install()
        self.assertTrue(os.path.exists(old))

    def test_linux_a_run_going_at_reinstall_is_waited_out_not_taken_for_the_new_one(self):
        unit = 'ActiveState={}\nResult={}\nExecMainStatus={}\nExecMainPID={}\nInvocationID={}\n'.format
        self.answers[('systemctl', '--user', 'show')] = [
            (0, unit('activating', 'success', 0, 5, 'a')),        # the timer's run, with the old report.json
            (0, unit('inactive', 'success', 0, 0, 'a')),          # it succeeded: not ours
            (0, unit('inactive', 'success', 0, 0, 'a')),          # ours queued
            (0, unit('failed', 'core-dump', 11, 0, 'b'))]
        with self.assertRaises(SystemExit) as e:
            self.report()
        self.assertIn('killed by signal 11', str(e.exception))
        start = self.calls.index(['systemctl', '--user', 'start', '--no-block', 'caretaker-report.service'])
        self.assertEqual(sum(c[:3] == ['systemctl', '--user', 'show'] for c in self.calls[:start]), 2)

    def test_linux_a_start_systemd_refuses_is_told_not_waited_on(self):
        self.answers[('systemctl', '--user', 'show')] = [
            (0, 'ActiveState=inactive\nResult=success\nInvocationID=a\n'),
            (0, 'ActiveState=failed\nResult=start-limit-hit\nInvocationID=a\n')]
        with self.assertRaises(SystemExit) as e:
            self.report()
        self.assertIn('start-limit-hit', str(e.exception))

    def test_windows_a_run_that_just_started_is_not_taken_for_its_end(self):
        self.answers[('powershell',)] = [
            (0, 'Ready|0|T0\n'),            # before
            (0, 'Ready|267009|T1\n'),       # state read before the start, info after: still running
            (0, 'Running|267009|T1\n'),
            (0, 'Ready|1|T1\n')]
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.m.first_run_task(), (1, None))
        self.assertEqual(sum(c[0] == 'powershell' for c in self.calls), 4)

    def test_macos_a_privacy_prompt_for_its_run_fails_loudly_with_the_path(self):
        sys.platform = 'darwin'
        py = os.path.realpath(sys.executable)
        job = '\tstate = running\n\truns = 1\n\tpid = 95434\n\tlast exit code = (never exited)\n'
        # real macOS 26 lines (log show --style compact): another program's prompt, then the run's own
        def prompt(pid):
            return ('2026-12-19 14:05:27.940 Df tccd[37295:a6ea22c] [com.apple.TCC:access] AUTHREQ_PROMPTING: '
                    'msgID=66638.11678, service=kTCCServiceSystemPolicyDocumentsFolder, subject=Sub:{/Library/'
                    'Frameworks/Python.framework/Versions/3.14/bin/python3.14}Resp:{TCCDProcess: identifier=python3, '
                    f'pid={pid}, auid=501, euid=501, responsible_path=/Library/Frameworks/Python.framework/Versions/'
                    '3.14/bin/python3.14, binary_path=/Library/Frameworks/Python.framework/Versions/3.14/Resources/'
                    'Python.app/Contents/MacOS/Python},\n')
        self.answers[('launchctl', 'print')] = [(0, job)]
        self.answers[('/usr/bin/log', 'show')] = [(0, prompt(954340)), (0, prompt(954340) + prompt(95434))]
        with self.assertRaises(SystemExit) as e:
            self.report()
        self.assertIn(f'privacy prompt for {py}', str(e.exception))
        self.assertIn('Full Disk Access', str(e.exception))
        self.assertIn('(pid 95434)', self.out.getvalue())                        # told while it waited
        self.assertEqual(sum(c[:2] == ['/usr/bin/log', 'show'] for c in self.calls), 2)
        # granted: launchd's run exits 0 and it is done
        self.answers[('launchctl', 'print')] = [(0, job), (0, '\tstate = not running\n\tlast exit code = 0\n')]
        self.answers[('/usr/bin/log', 'show')] = [(0, '')]
        self.report()

    def test_a_pc_agents_machine_gets_nothing_written(self):
        os.makedirs(self.m.PC_AGENTS[0])
        for run in (self.report, lambda: self.m.install(os.path.join(self.tmp, 'config.json'))):
            with self.assertRaises(SystemExit) as e:
                run()
            self.assertIn('caretakerReport', str(e.exception))
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.exists(self.m.HOME))


if __name__ == '__main__':
    unittest.main(verbosity=1)
