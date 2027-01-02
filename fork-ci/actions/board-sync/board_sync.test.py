"""board-sync: the rules (pure functions) and every run against a fake GitHub that keeps issues, comments and the board,
so reruns, half runs and old state act on real left-over state. Run: python3 fork-ci/actions/board-sync/board_sync.test.py
"""
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_sync as bs

REPO = 'o/r'
CONFIG = {'board': {
    'project': {'owner': 'o', 'number': 5},
    'status': {'labels': {'status:blocked': 'Blocked', 'status:needs-owner-decision': 'Needs owner'}},
    'fields': {'Priority': {'labels': {'prio:high': 'P1 high', 'prio:low': 'P3 low'}, 'follow': True,
                            'keep': ['P0 now']},
               'Area': {'labels': {'plugin:chat*': 'Chat', 'area:world': 'World'}, 'default': 'Other'}},
    'issues': {'onClose': 'remove'},
    'pullRequests': {'onMerge': 'remove'},
    'currentState': {'heading': '## Current state'}}}
OPTIONS = {'Status': ['Todo', 'In progress', 'Done', 'Blocked', 'Needs owner'],
           'Priority': ['P0 now', 'P1 high', 'P3 low'], 'Area': ['Chat', 'World', 'Other']}


def ago(days):
    """An ISO time `days` before the real now (the done backfill counts back from the real clock)."""
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')


def cfg(**board):
    return bs.load_config(write_config({'board': {**CONFIG['board'], **board}}))


def write_config(data):
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
        json.dump(data, f)
        return f.name


class Fake:
    """GitHub behind `gh`: issues and pull requests of o/r, their comments, and project 5 of o. Records which token
    each call used. `fail`: [(substring of the call, error text, times[, what a person does meanwhile])] makes matching
    calls fail. `during`: [(substring of the call, what happens on GitHub just before its answer)], each once. Card
    values carry the time they were set (`now` for the fake's own writes)."""

    def __init__(self):
        self.items, self.comments, self.cards, self.calls, self.fail = {}, {}, {}, [], []
        self.during = []
        self.next_card = 0
        self.page = 2      # board, list and comment pages, small so paging runs
        self.now = '2026-12-19T12:00:00Z'
        self.rate = {'limit': 5000, 'remaining': 4900, 'resetAt': ago(-0.01)}

    def issue(self, n, labels=(), state='OPEN', body='', title=None):
        self.items[n] = {'kind': 'Issue', 'id': f'I{n}', 'number': n, 'state': state, 'labels': list(labels),
                         'title': title or f'Issue {n}', 'body': body, 'repo': REPO, 'reopened': None}
        return self.items[n]

    def pull(self, n, body, state='OPEN', labels=(), closing=(), base='main', repo=REPO, cross=False,
             author='MEMBER', head=None, branch='topic'):
        self.items[n] = {'kind': 'PullRequest', 'id': f'P{n}', 'number': n, 'state': state, 'labels': list(labels),
                         'title': f'Pull {n}', 'body': body, 'repo': repo, 'base': base, 'closing': list(closing),
                         'branch': branch, 'head': head or f'{n:040x}', 'cross': cross, 'author': author}
        return self.items[n]

    def card(self, content_id, archived=False, **values):
        self.next_card += 1
        cid = f'C{self.next_card}'
        self.cards[cid] = {'content': content_id, 'values': dict(values), 'archived': archived,
                           'updated': {k: '2026-12-10T00:00:00Z' for k in values}}
        return cid

    def card_of(self, content_id):
        found = [c for c in self.cards.values() if c['content'] == content_id]
        return found[0] if found else None

    # -- gh

    def __call__(self, args, token, stdin):
        text = ' '.join(args)
        self.calls.append((token, text))
        for hook in [h for h in self.during if h[0] in text]:
            self.during.remove(hook)
            hook[1]()
        for k, (part, error, times, *meanwhile) in enumerate(self.fail):
            if part in text and times:
                self.fail[k] = (part, error, times - 1, *meanwhile)
                for act in meanwhile:
                    act()
                return subprocess.CompletedProcess(args, 1, '', error)
        if args[:2] == ['api', 'graphql']:
            query = args[3][len('query='):]
            variables = {}
            for flag, kv in zip(args[4::2], args[5::2]):
                k, v = kv.split('=', 1)
                variables[k] = int(v) if flag == '-F' else v
            out = {'data': self.graphql(query, variables, token)}
        else:
            out = self.rest(args[2], args[3], json.loads(stdin) if stdin else None, token)
        return subprocess.CompletedProcess(args, 0, json.dumps(out), '')

    def node(self, x):
        out = {'__typename': x['kind'], 'id': x['id'], 'number': x['number'], 'state': x['state'], 'title': x['title'],
               'body': x['body'], 'labels': {'nodes': [{'name': n} for n in x['labels']]},
               'repository': {'nameWithOwner': x['repo']}}
        if x['kind'] == 'PullRequest':
            out.update(baseRefName=x['base'], headRefOid=x['head'], isCrossRepository=x['cross'],
                       closedAt=x.get('closed', self.now) if x['state'] != 'OPEN' else None,
                       mergedAt='2026-12-19T10:00:00Z' if x['state'] == 'MERGED' else None,
                       authorAssociation=x['author'],
                       closingIssuesReferences={'nodes': [{'number': n, 'repository': {'nameWithOwner': REPO}}
                                                          for n in x['closing']]})
        else:
            out['timelineItems'] = {'nodes': [{'createdAt': x['reopened']}] if x['reopened'] else []}
        return out

    @staticmethod
    def values(card, v):
        """The card's fields asked by name (variables v0, v1, ...): null for a field with no value, as GitHub does."""
        return {k: ({'name': card['values'][name], 'updatedAt': card['updated'].get(name)}
                    if name in card['values'] else None) for k, name in v.items() if re.fullmatch(r'v\d+', k)}

    def by_id(self, content_id):
        return next(x for x in self.items.values() if x['id'] == content_id)

    def graphql(self, q, v, token):
        if 'rateLimit' in q:
            return {'rateLimit': self.rate}
        board = 'projectV2' in q or 'projectItems' in q or 'ProjectV2' in q
        assert token == ('board' if board else 'repo'), f'{q[:60]} used the {token} token'
        if 'UNLABELED_EVENT' in q:   # entries: a label name (taken off just after `now`) or (name, time)
            events = [(e, '2026-12-19T12:30:00Z') if isinstance(e, str) else e
                      for e in self.items[v['n']].get('unlabeled', [])]
            return {'repository': {'issueOrPullRequest': {'timelineItems': {'nodes': [
                {'createdAt': at, 'label': {'name': n}} for n, at in events] + [{}]}}}}
        if 'issueOrPullRequest' in q:
            x = self.items.get(v['n'])
            return {'repository': {'issueOrPullRequest': self.node(x) if x else None}}
        if 'comments(first' in q:
            found, start = self.comments.get(v['n'], []), int(v.get('after', 0))
            return {'repository': {'issue': {'comments': {
                'nodes': [{'body': b} for b in found[start:start + self.page]],
                'pageInfo': {'hasNextPage': start + self.page < len(found), 'endCursor': str(start + self.page)}}}}}
        if 'states: OPEN' in q:
            kind = 'Issue' if 'issues(' in q else 'PullRequest'
            found = sorted((x for x in self.items.values() if x['kind'] == kind and x['state'] == 'OPEN'
                            and x['repo'] == REPO), key=lambda x: x['number'])
            start = int(v.get('after', 0))
            page = found[start:start + self.page]
            conn = {'totalCount': len(found), 'pageInfo': {'hasNextPage': start + self.page < len(found),
                                                           'endCursor': str(start + self.page)},
                    'nodes': [self.node(x) for x in page]}
            return {'repository': {'issues' if kind == 'Issue' else 'pullRequests': conn}}
        m = re.search(r'states: (CLOSED|MERGED)', q)
        if m:   # newest-updated first; `at` is when it closed or merged, `updated` its last change (default `at`)
            kind = 'Issue' if 'issues(' in q else 'PullRequest'
            found = sorted((x for x in self.items.values() if x['kind'] == kind and x['state'] == m.group(1)
                            and x['repo'] == REPO), key=lambda x: x.get('updated') or x['at'], reverse=True)
            start = int(v.get('after', 0))
            when = 'closedAt' if kind == 'Issue' else 'mergedAt'
            conn = {'pageInfo': {'hasNextPage': start + self.page < len(found), 'endCursor': str(start + self.page)},
                    'nodes': [{'id': x['id'], 'number': x['number'], 'state': x['state'], when: x['at'],
                               'updatedAt': x.get('updated') or x['at'],
                               **({'isCrossRepository': x['cross']} if kind == 'PullRequest' else {}),
                               'labels': {'nodes': [{'name': n} for n in x['labels']]}}
                              for x in found[start:start + self.page]]}
            self.listed = getattr(self, 'listed', 0) + len(conn['nodes'])
            return {'repository': {'issues' if kind == 'Issue' else 'pullRequests': conn}}
        if 'projectItems' in q:
            nodes = [{'id': cid, 'isArchived': c['archived'], 'project': {'id': 'PROJ'}, **self.values(c, v)}
                     for cid, c in self.cards.items() if c['content'] == v['id']]
            card = {'node': {'projectItems': {'nodes': nodes}}}
        else:
            card = {}
        if 'projectV2(number' in q:   # the login as a user (u) and as an organization (o) in one call
            assert 'u: user(' in q and 'o: organization(' in q, q
            self.meta_reads = getattr(self, 'meta_reads', 0) + 1
            if self.meta_reads <= getattr(self, 'unreadable', 0):
                return {'u': {'projectV2': None}, 'o': None, **card}
            user = None if v['n'] != 5 else {'projectV2': {'id': 'PROJ', 'closed': False, 'fields': {'nodes': [
                {'id': f'F{k}', 'name': k, 'options': [{'id': f'{k}/{o}', 'name': o} for o in opts]}
                for k, opts in OPTIONS.items()] + [{}]}}}
            return {'u': user, 'o': None, **card}
        if card:
            return card
        if 'items(first' in q:
            ids = list(self.cards)
            start = int(v.get('after', 0))
            nodes = []
            for cid in ids[start:start + self.page]:
                c = self.cards[cid]
                content = {'__typename': 'DraftIssue'}
                if c['content'] and not c['content'].startswith('D'):
                    content = self.node(self.by_id(c['content']))
                nodes.append({'id': cid, 'isArchived': c['archived'], 'content': content, **self.values(c, v)})
            return {'node': {'items': {'totalCount': len(ids) + getattr(self, 'hidden', 0), 'nodes': nodes,
                                       'pageInfo': {'hasNextPage': start + self.page < len(ids),
                                                    'endCursor': str(start + self.page)}}}}
        out = {}
        for alias, k in re.findall(r'\b(a(\d+)): addProjectV2ItemById', q):
            content = v[f'c{k}']
            found = [cid for cid, c in self.cards.items() if c['content'] == content]
            out[alias] = {'item': {'id': found[0] if found else self.card(content)}}
        for alias, k in re.findall(r'\b(s(\d+)): updateProjectV2ItemFieldValue', q):
            field, option = v[f'f{k}'][1:], v[f'o{k}']
            assert option.startswith(field + '/'), (field, option)
            self.cards[v[f'i{k}']]['values'][field] = option.split('/', 1)[1]
            self.cards[v[f'i{k}']]['updated'][field] = self.now
            out[alias] = {'projectV2Item': {'id': v[f'i{k}']}}
        for alias, k in re.findall(r'\b(d(\d+)): deleteProjectV2Item', q):
            self.cards.pop(v[f'i{k}'], None)
            out[alias] = {'deletedItemId': v[f'i{k}']}
        assert out, q
        return out

    def rest(self, method, path, data, token):
        assert token == 'repo', path
        m = re.fullmatch(r'repos/o/r/issues/(\d+)(/comments)?', path)
        if method == 'POST' and m and m.group(2):
            self.comments.setdefault(int(m.group(1)), []).append(data['body'])
            return {}
        if method == 'PATCH' and m:
            self.items[int(m.group(1))].update({'state': 'CLOSED'} if data.get('state') == 'closed' else {}, **(
                {'body': data['body']} if 'body' in data else {}))
            return {}
        if method == 'GET' and path.startswith('repos/o/r/pulls?'):
            query = parse_qs(urlsplit(path).query)
            assert query['state'] == ['all'] and query['per_page'] == ['100']
            first = (int(query['page'][0]) - 1) * 100
            return [{'number': x['number'],
                     'head': {'sha': x['head'], 'ref': x['branch'],
                              'repo': {'full_name': 'x/fork' if x['cross'] else REPO}},
                     'base': {'repo': {'full_name': REPO}}}
                    for x in self.items.values() if x['kind'] == 'PullRequest'
                    and query['head'] == [('x:' if x['cross'] else 'o:') + x['branch']]][first:first + 100]
        raise AssertionError(f'{method} {path}')


class Run:
    def __init__(self, fake, config=None):
        self.fake, self.config, self.out = fake, write_config(config or CONFIG), []
        self.sleeps = []

    def __call__(self, *argv, board_token='board', event=None, actions=False, token='repo'):
        env = {'GH_TOKEN': token, **({'GITHUB_ACTIONS': 'true'} if actions else {})}
        if board_token is not None:
            env['BOARD_TOKEN'] = board_token
        if event:
            env.update(GITHUB_EVENT_NAME=event[0], GITHUB_EVENT_PATH=write_config(event[1]))
        self.out = []
        code = bs.cli([*map(str, argv), '--repo', REPO, '--config', self.config], env=env, run=self.fake,
                      out=self.out.append, sleep=self.sleeps.append)
        return code, self.writes()

    def writes(self):
        done = [x for x in self.out if x.startswith('board-sync: done')]
        return int(done[0].split()[2]) if done else None


class Rules(unittest.TestCase):
    def test_config_defaults_and_refusals(self):
        c = cfg()
        self.assertEqual((c['status']['field'], c['status']['new'], c['status']['working'], c['status']['done']),
                         ('Status', 'Todo', 'In progress', 'Done'))
        self.assertEqual((c['pullRequests'], c['closeFixed'], c['ownerLabel']),
                         ({'add': True, 'onMerge': 'remove', 'onClose': 'remove'}, True, bs.OWNER_LABEL))
        self.assertIsNone(bs.load_config(write_config({'labels': {}})))
        for bad in ({'colour': 1}, {'issues': {'onClose': 'archive'}}, {'project': {'owner': 'o', 'number': '5'}},
                    {'fields': {'Status': {}}}, {'currentState': {'heading': 'Current state'}}):
            with self.assertRaises(bs.ConfigError, msg=bad):
                cfg(**bad)

    def test_status_and_fields_from_labels(self):
        c = cfg()
        issue = lambda *labels, state='OPEN', working=False: {'kind': 'Issue', 'state': state, 'labels': list(labels),
                                                               'working': working}
        cases = [
            (issue('prio:high', 'plugin:chatx'), None, ('add', {'Status': 'Todo', 'Priority': 'P1 high', 'Area': 'Chat'})),
            (issue(), None, ('add', {'Status': 'Todo', 'Area': 'Other'})),
            (issue(working=True), {'Status': 'Todo', 'Area': 'Other'}, (None, {'Status': 'In progress'})),
            (issue('status:blocked'), {'Status': 'In progress', 'Area': 'Other'}, (None, {'Status': 'Blocked'})),
            # the label was taken off: back to new; the same status without such a label ever (set by hand) stays
            ({**issue(), 'unlabeled': {'status:blocked'}}, {'Status': 'Blocked', 'Area': 'Other'},
             (None, {'Status': 'Todo'})),
            ({**issue(), 'unlabeled': {'prio:low'}}, {'Status': 'Blocked', 'Area': 'Other'}, (None, {})),
            (issue(), {'Status': 'In progress', 'Area': 'Other'}, (None, {})),
            (issue(), {'Status': 'Done', 'Area': 'Other'}, (None, {'Status': 'Todo'})),
            # follow moves Priority; keep holds a hand-set one; Area only fills an empty field
            (issue('prio:low', 'area:world'), {'Status': 'Todo', 'Priority': 'P1 high', 'Area': 'Other'},
             (None, {'Priority': 'P3 low'})),
            (issue('prio:low'), {'Status': 'Todo', 'Priority': 'P0 now', 'Area': 'Chat'}, (None, {})),
            (issue(state='CLOSED'), {'Status': 'Todo'}, ('remove', {})),
            (issue(state='CLOSED'), None, (None, {})),
            ({'kind': 'PullRequest', 'state': 'OPEN', 'labels': []}, None, ('add', {'Status': 'In progress', 'Area': 'Other'})),
            ({'kind': 'PullRequest', 'state': 'MERGED', 'labels': []}, {'Status': 'In progress'}, ('remove', {})),
        ]
        for item, current, want in cases:
            self.assertEqual(bs.plan(c, item, current), want, (item, current))
        self.assertTrue(bs.history_needed(c, issue(), {'Status': 'Blocked'}))
        self.assertFalse(bs.history_needed(c, issue('status:blocked'), {'Status': 'Blocked'}))
        self.assertFalse(bs.history_needed(c, issue(), {'Status': 'In progress'}))
        done = cfg(issues={'onClose': 'done'})
        self.assertEqual(bs.plan(done, issue(state='CLOSED'), {'Status': 'Todo'}),
                         (None, {'Status': 'Done', 'Area': 'Other'}))       # done cards get their area too
        self.assertEqual(bs.plan(done, issue(state='CLOSED'), {'Status': 'Done', 'Area': 'Other'}), (None, {}))
        # the done backfill adds a finished item without a card; never under `remove`, nor a pull request off the board
        self.assertEqual(bs.plan(done, issue('area:world', state='CLOSED'), None, add_closed=True),
                         ('add', {'Status': 'Done', 'Area': 'World'}))
        self.assertEqual(bs.plan(done, issue(state='CLOSED'), None), (None, {}))
        self.assertEqual(bs.plan(c, issue(state='CLOSED'), None, add_closed=True), (None, {}))
        nopr = cfg(pullRequests={'add': False, 'onMerge': 'done'})
        self.assertEqual(bs.plan(nopr, {'kind': 'PullRequest', 'state': 'MERGED', 'labels': []}, None,
                                 add_closed=True), (None, {}))

    def test_retry_only_on_githubs_own_load_signals(self):
        done = lambda err, out='': bs.transient(subprocess.CompletedProcess([], 1, out, err))
        self.assertTrue(done('gh: Server Error (HTTP 502)'))
        self.assertTrue(done('gh: API rate limit exceeded for user ID 1. (HTTP 403)'))
        self.assertTrue(done('Post "https://api.github.com/graphql": net/http: TLS handshake timeout'))
        self.assertTrue(done('gh: x', json.dumps({'errors': [{'type': 'RATE_LIMITED', 'message': 'x'}]})))
        self.assertTrue(done('gh: HTTP 502: Bad Gateway (https://api.github.com/graphql)',   # a GraphQL timeout
                             json.dumps({'errors': [{'message': 'Something went wrong: maybe a timeout'}]})))
        self.assertTrue(done('gh: Something went wrong', json.dumps({'errors': [{'message': (   # the same with a 200
            'Something went wrong while executing your query. This may be the result of a timeout.')}]})))
        self.assertFalse(done('gh: Validation Failed: body mentions #502 and a timeout (HTTP 422)'))
        self.assertFalse(done('gh: Resource not accessible (HTTP 403)'))
        self.assertFalse(done('gh: x', json.dumps({'errors': [{'type': 'FORBIDDEN', 'message': 'try again timeout'}]})))

    def test_named_and_fixed_issues(self):
        pr = {'number': 9, 'body': 'Fixes #3\nPart of #4: done S1\nThis does not fix #5 yet.', 'closing': [6]}
        self.assertEqual(bs.touched(pr, REPO), ([3, 4, 6], [3, 6]))

    def test_current_state_line(self):
        add = lambda body, n=9: bs.with_state_line(body, n, f'- 12-19: #{n} merged (x)', '## Current state', True)
        self.assertEqual(add('## Current state\n- 12-01: #7 merged (y)\n\n## Plan\nz'),
                         '## Current state\n- 12-01: #7 merged (y)\n- 12-19: #9 merged (x)\n\n## Plan\nz')
        self.assertEqual(add('Some text'), '## Current state\n\n- 12-19: #9 merged (x)\n\nSome text')
        self.assertEqual(add(''), '## Current state\n\n- 12-19: #9 merged (x)\n')
        once = add('## Current State\r\nWorking on it.\r\n---\r\nrest')
        self.assertEqual(once, '## Current State\r\nWorking on it.\r\n\r\n- 12-19: #9 merged (x)\r\n\r\n---\r\nrest')
        self.assertEqual(add(once), once)                                     # a rerun adds nothing
        self.assertNotEqual(add(once, 90), once)                              # #90 is not #9
        fenced = '```\n## Current state\n```\n## Current state\n- a'
        self.assertEqual(add(fenced), fenced + '\n- 12-19: #9 merged (x)')
        self.assertEqual(add('## Current statements\nx'), '## Current state\n\n- 12-19: #9 merged (x)\n\n'
                                                           '## Current statements\nx')
        # only its own line counts as written: a note naming #9 is not it
        self.assertEqual(add('## Current state\n- waits on #9'),
                         '## Current state\n- waits on #9\n- 12-19: #9 merged (x)')
        self.assertEqual(bs.with_state_line('x', 9, '- l', '## Current state', False), 'x')


class Runs(unittest.TestCase):
    def setUp(self):
        self.gh = Fake()
        self.run = Run(self.gh)

    def card(self, content_id):
        c = self.gh.card_of(content_id)
        return c and c['values']

    def test_issue_events_add_move_and_remove_its_card_and_reruns_write_nothing(self):
        self.gh.issue(3, ['prio:high', 'plugin:chatx'])
        event = ('issues', {'issue': {'number': 3}})
        self.assertEqual(self.run('event', event=event), (0, 4))     # one add, three fields
        reads = [c for t, c in self.gh.calls if t == 'board' and 'mutation' not in c]
        self.assertEqual(len(reads), 1)                               # the project and the card in one call (1 point)
        self.assertEqual(self.card('I3'), {'Status': 'Todo', 'Priority': 'P1 high', 'Area': 'Chat'})
        self.assertEqual(self.run('event', event=event), (0, 0))
        self.gh.items[3]['labels'] = ['status:blocked', 'prio:low']
        self.run('event', event=event)
        self.assertEqual(self.card('I3'), {'Status': 'Blocked', 'Priority': 'P3 low', 'Area': 'Chat'})
        self.gh.items[3].update(labels=['prio:low'], unlabeled=['status:blocked'])
        self.run('event', event=('issue_comment', {'issue': {'number': 3}}))
        self.assertEqual(self.card('I3')['Status'], 'Todo')
        card = self.gh.cards[next(iter(self.gh.cards))]           # a person sets Blocked after the label went
        card['values']['Status'], card['updated']['Status'] = 'Blocked', '2026-12-19T13:00:00Z'
        self.assertEqual(self.run('event', event=event), (0, 0))
        self.gh.items[3]['state'] = 'CLOSED'
        self.assertEqual(self.run('event', event=event), (0, 1))
        self.assertIsNone(self.gh.card_of('I3'))
        self.assertEqual(self.run('event', event=event), (0, 0))      # closed and gone: never added back
        self.assertEqual(self.run('event', event=('issues', {'issue': {'number': 3, 'pull_request': {}}})), (0, 0))

    def test_merged_pull_request_closes_fixes_writes_state_and_moves_cards(self):
        self.gh.issue(3, body='## Current state\n- 12-01: started')
        self.gh.issue(4, body='Plan only.')
        self.gh.issue(5, [bs.OWNER_LABEL])
        self.gh.issue(6, state='CLOSED')
        self.gh.pull(9, 'Fixes #3\nPart of #4: done S1\nFixes #5\nFixes #6')
        self.assertEqual(self.run('pr', 9)[0], 0)                     # open: its card, the issues move to working
        self.assertEqual(self.card('P9')['Status'], 'In progress')
        self.assertEqual(self.card('I3')['Status'], 'In progress')
        self.assertEqual(self.card('I5')['Status'], 'Needs owner')
        self.assertIsNone(self.gh.card_of('I6'))
        self.gh.items[9]['state'] = 'MERGED'
        self.assertEqual(self.run('pr', 9)[0], 0)
        self.assertEqual([self.gh.items[n]['state'] for n in (3, 4, 5, 6)], ['CLOSED', 'OPEN', 'OPEN', 'CLOSED'])
        self.assertEqual(self.gh.comments, {3: ['<!-- board-sync: fixed by #9 -->\nFixed by #9, merged into `main`.']})
        self.assertRegex(self.gh.items[3]['body'], r'^## Current state\n- 12-01: started\n- \d\d-\d\d: #9 merged '
                                                   r'\(Pull 9\)$')
        self.assertRegex(self.gh.items[4]['body'], r'^## Current state\n\n- \d\d-\d\d: #9 merged \(Pull 9\)\n\nPlan')
        self.assertIsNone(self.gh.card_of('P9'))
        self.assertIsNone(self.gh.card_of('I3'))
        self.assertEqual(self.card('I4')['Status'], 'Todo')
        self.assertEqual(self.run('pr', 9), (0, 0))                   # a rerun: nothing more
        self.gh.items[3].update(state='OPEN', reopened='2026-12-19T11:00:00Z')   # a person reopens it after the merge
        self.assertEqual(self.run('pr', 9)[0], 0)
        self.assertEqual(self.gh.items[3]['state'], 'OPEN')

    def test_last_pull_merged_then_a_person_sets_working(self):
        self.gh.issue(3)
        self.gh.pull(9, 'Part of #3: work', state='MERGED')
        self.gh.card('I3', Status='In progress')
        self.assertEqual(self.run('pr', 9)[0], 0)
        self.assertEqual(self.card('I3')['Status'], 'Todo')
        self.card('I3')['Status'] = 'In progress'
        self.gh.card_of('I3')['updated']['Status'] = '2026-12-19T13:00:00Z'
        self.assertEqual(self.run('pr', 9), (0, 0))

    def test_merge_with_another_open_pull_then_that_pull_closes(self):
        for n in (3, 4):
            self.gh.issue(n)
            self.gh.card(f'I{n}', Status='In progress')
        self.gh.pull(9, 'Part of #3: work\nPart of #4: work', state='MERGED')
        other = self.gh.pull(10, 'Part of #3: more', closing=[4])
        self.gh.pull(11, 'Fixes #3', cross=True)
        self.gh.pull(12, 'Fixes #4', author='CONTRIBUTOR')
        self.assertEqual(self.run('pr', 9)[0], 0)
        self.assertEqual([self.card(f'I{n}')['Status'] for n in (3, 4)], ['In progress'] * 2)
        self.assertEqual(sum('states: OPEN' in q for _, q in self.gh.calls), 2)  # two pages shared by both issues
        other.update(state='CLOSED')
        self.assertEqual(self.run('pr', 10)[0], 0)
        self.assertEqual([self.card(f'I{n}')['Status'] for n in (3, 4)], ['Todo'] * 2)

    def test_two_pulls_of_one_issue_that_close_together_leave_no_card_on_working(self):
        write = 'updateProjectV2ItemFieldValue'
        for name, person, want in (('its own write', None, 'Todo'), ('a person moved the card', 'Blocked', 'Blocked')):
            with self.subTest(name):
                self.setUp()
                self.gh.issue(3)
                self.gh.card('I3', Status='Todo')
                self.gh.pull(9, 'Part of #3: work', state='MERGED')
                other = self.gh.pull(10, 'Part of #3: more')
                self.gh.during.append((write, lambda: other.update(state='CLOSED', closed='2026-12-19T11:59:58Z')))
                if person:   # the open pull requests are read for the second time after the write
                    self.gh.during.append((write, lambda: self.gh.during.append(
                        ('states: OPEN', lambda: self.card('I3').update(Status=person)))))
                self.assertEqual(self.run('pr', 9)[0], 0)
                self.assertEqual(self.card('I3')['Status'], want)
                self.assertEqual(self.run('pr', 10)[0], 0)
                self.assertEqual(self.card('I3')['Status'], want)
                self.assertEqual(self.run('pr', 9), (0, 0))

    def test_working_label_holds_the_card_without_a_pull_scan(self):
        self.gh.issue(3, ['status:in-progress'])
        self.gh.card('I3', Status='In progress')
        self.gh.pull(9, 'Part of #3: work', state='CLOSED')
        self.assertEqual(self.run('pr', 9)[0], 0)
        self.assertEqual(self.card('I3')['Status'], 'In progress')
        self.assertFalse(any('states: OPEN' in q for _, q in self.gh.calls))

    def test_label_only_status_without_its_label(self):
        status = {**CONFIG['board']['status'], 'labelOnly': ['Needs owner']}
        run = Run(self.gh, {'board': {**CONFIG['board'], 'status': status}})
        for n in (3, 4):
            self.gh.issue(n)
            self.gh.card(f'I{n}', Status='Needs owner')
        self.gh.pull(9, '')['title'] = 'Change (Part of #3)'
        self.assertEqual(run('issue', 3)[0], 0)
        self.assertEqual(self.card('I3')['Status'], 'In progress')
        self.assertEqual(run('backfill')[0], 0)
        self.assertEqual(self.card('I4')['Status'], 'Todo')
        self.assertFalse(any('UNLABELED_EVENT' in q for _, q in self.gh.calls))
        for bad in ('Needs owner', ['Typo']):
            with self.assertRaises(bs.ConfigError):
                cfg(status={**status, 'labelOnly': bad})

    def test_title_references_only_change_cards(self):
        for n in (3, 4):
            self.gh.issue(n, body='Plan')
        pr = self.gh.pull(9, '')
        pr['title'] = 'Work (Part of #3, Fixes #4)'
        self.assertEqual(self.run('pr', 9)[0], 0)
        self.assertEqual([self.card(f'I{n}')['Status'] for n in (3, 4)], ['In progress'] * 2)
        pr['state'] = 'MERGED'
        self.assertEqual(self.run('pr', 9)[0], 0)
        for n in (3, 4):
            self.assertEqual(self.card(f'I{n}')['Status'], 'Todo')
            self.assertEqual((self.gh.items[n]['state'], self.gh.items[n]['body']), ('OPEN', 'Plan'))
        self.assertEqual(self.gh.comments, {})

    def test_a_run_stopped_after_the_comment_is_finished_by_the_next_without_a_second_comment(self):
        self.gh.issue(3)
        self.gh.issue(4)
        self.gh.comments[3] = ['a', 'b', 'c']                         # the marker lands on the second page
        self.gh.pull(9, 'Fixes #3\nFixes #4', state='MERGED')
        self.gh.fail = [('PATCH repos/o/r/issues/3', 'HTTP 422: Validation Failed', 1)]
        self.assertEqual(self.run('pr', 9)[0], 1)                     # red, but #3's failure does not stop #4
        self.assertEqual((self.gh.items[3]['state'], len(self.gh.comments[3])), ('OPEN', 4))
        self.assertEqual(self.gh.items[4]['state'], 'CLOSED')
        self.assertEqual(self.run('pr', 9)[0], 0)
        self.assertEqual((self.gh.items[3]['state'], len(self.gh.comments[3])), ('CLOSED', 4))

    def test_load_refusals_are_tried_again_then_red_and_a_comment_never_blindly(self):
        self.gh.issue(3)
        self.gh.fail = [('addProjectV2ItemById', 'gh: API rate limit exceeded (HTTP 403)', 2)]
        self.assertEqual(self.run('issue', 3)[0], 0)
        self.assertEqual(self.run.sleeps, [5, 10])
        self.gh.issue(4)
        self.gh.fail = [('addProjectV2ItemById', 'HTTP 502: Bad Gateway', bs.ATTEMPTS)]
        self.assertEqual(self.run('issue', 4)[0], 1)
        self.assertIn('::error::', self.run.out[-1])
        self.gh.pull(9, 'Fixes #4', state='MERGED')
        self.gh.fail = [('/comments', 'HTTP 502: Bad Gateway', 1)]
        self.assertEqual(self.run('pr', 9)[0], 1)
        self.assertEqual(len([c for t, c in self.gh.calls if 'POST' in c]), 1)
        # a body write refused for load is planned again from the body as it is then: a person's edit meanwhile stays
        self.gh.issue(5, body='## Current state\n- old')
        self.gh.pull(10, 'Part of #5: S1', state='MERGED')
        edit = lambda: self.gh.items[5].update(body='## Current state\n- old\n- a person')
        self.gh.fail = [('PATCH repos/o/r/issues/5', 'HTTP 502: Bad Gateway', 1, edit)]
        self.assertEqual(self.run('pr', 10)[0], 0)
        self.assertRegex(self.gh.items[5]['body'], r'- a person\n- \d\d-\d\d: #10 merged')

    def relay(self, pr, repository=REPO):
        run = {'event': 'pull_request', 'head_sha': pr['head'], 'head_branch': pr['branch'],
               'head_repository': {'full_name': repository}, 'pull_requests': []}
        return self.run('event', event=('workflow_run', {'workflow_run': run}))

    def test_closed_unmerged_on_a_reused_branch(self):
        for n in range(100, 200):
            self.gh.pull(n, '', branch='fix/a+b&c')
        pr = self.gh.pull(9, '', state='CLOSED', branch='fix/a+b&c')
        self.gh.card('P9', Status='In progress')
        self.assertEqual(self.relay(pr), (0, 1))
        self.assertEqual(self.gh.cards, {})

    def test_merged_through_another_pull_request(self):
        pr = self.gh.pull(9, '', state='MERGED')
        self.gh.pull(10, '', state='MERGED', branch='integration')
        self.gh.card('P9', Status='In progress')
        self.gh.card('P10', Status='In progress')
        self.assertEqual(self.relay(pr), (0, 1))
        self.assertIsNone(self.card('P9'))
        self.assertIsNotNone(self.card('P10'))

    def test_conflicted_close_uses_the_number_only(self):
        self.gh.pull(9, '', state='CLOSED')
        self.gh.card('P9', Status='In progress')
        event = ('pull_request_target', {'action': 'closed', 'pull_request': {'number': 9, 'mergeable': False}})
        self.assertEqual(self.run('pr', 9, event=event), (0, 1))
        self.assertIsNone(self.card('P9'))
        self.assertEqual(self.run('event', event=event)[0], 1)
        self.assertEqual(self.run('event', event=('pull_request', event[1]))[0], 1)

    def test_unreadable_project_retries_then_caches_only_the_final_failure(self):
        self.gh.issue(3)
        self.gh.unreadable = 2
        self.assertEqual(self.run('issue', 3)[0], 0)
        self.assertEqual(self.run.sleeps, [5, 10])
        self.assertEqual(self.card('I3')['Status'], 'Todo')
        self.gh.pull(9, 'Part of #3: work')
        self.gh.unreadable = 99
        self.assertEqual(self.run('pr', 9)[0], 1)
        self.assertEqual(self.gh.meta_reads, 3 + bs.ATTEMPTS)
        self.assertIn('not readable', self.run.out[-1])

    def test_fork_and_outside_pull_requests_never_move_close_or_edit_issues(self):
        for n in (3, 4, 5):
            self.gh.issue(n, body='## Current state')
        own = self.gh.pull(9, 'Part of #3: S1', state='MERGED')
        fork = self.gh.pull(10, 'Fixes #4', cross=True, head=own['head'])
        self.gh.pull(11, 'Fixes #5', state='MERGED', author='CONTRIBUTOR', head=own['head'])   # a writer's branch
        self.assertEqual(self.relay(own)[0], 0)
        self.assertIsNone(self.card('P10'))
        self.assertEqual(self.relay(fork, 'x/fork')[0], 0)
        self.assertIsNotNone(self.card('P10'))
        fork['state'] = 'MERGED'
        self.assertEqual(self.relay(fork, 'x/fork'), (0, 1))
        self.assertIsNone(self.card('P10'))
        self.assertIn('#9 merged', self.gh.items[3]['body'])
        for n in (4, 5):
            self.assertEqual((self.gh.items[n]['state'], self.gh.items[n]['body'], self.gh.card_of(f'I{n}')),
                             ('OPEN', '## Current state', None))
        self.assertEqual(self.run('pr', 10), (0, 0))
        self.assertEqual(self.gh.items[4]['state'], 'OPEN')

    def test_without_or_with_a_broken_board_token_the_issue_side_still_runs(self):
        self.gh.issue(3)
        self.gh.pull(9, 'Fixes #3', state='MERGED')
        self.assertEqual(self.run('pr', 9, board_token=None, actions=True)[0], 0)   # in Actions: never the gh login
        self.assertIn('::warning::', self.run.out[0])
        self.assertEqual(self.gh.items[3]['state'], 'CLOSED')
        self.assertEqual(self.gh.cards, {})
        self.gh.issue(4)
        self.gh.pull(10, 'Fixes #4', state='MERGED')
        self.gh.fail = [('projectV2(number', 'gh: Bad credentials (HTTP 401)', 99)]   # an expired board token
        self.assertEqual(self.run('pr', 10)[0], 1)                     # red, but the issue side is done
        self.assertEqual(self.gh.items[4]['state'], 'CLOSED')
        self.assertEqual(self.gh.fail[0][2], 97)   # with the first card, then the project alone: 2 calls, not per card
        self.gh.fail = []
        self.gh.issue(5)
        self.gh.pull(11, 'Closes #5')
        self.gh.fail = [('projectItems', 'gh: Resource not accessible (HTTP 403)', 1)]   # only the pull request's card
        self.assertEqual(self.run('pr', 11)[0], 1)                     # red, but the project read alone and #5 moved
        self.assertEqual(self.card('I5')['Status'], 'In progress')
        self.gh.fail = []
        self.assertEqual(self.run('pr', 10, actions=True, token='')[0], 1)   # an empty repository token: red

    def test_backfill_adds_missing_cleans_closed_and_refuses_a_partial_board(self):
        for n in (1, 2, 3):
            self.gh.issue(n, ['prio:high'] if n == 2 else [])
        self.gh.issue(4, state='CLOSED')
        self.gh.pull(8, 'x', state='MERGED')
        self.gh.pull(9, 'x')
        self.gh.pull(10, 'x', cross=True)                                   # from a fork: never added
        self.gh.card('I1', Status='In progress', Area='World')
        self.gh.card('I4', Status='Todo')
        self.gh.card('P8', Status='In progress')
        self.gh.card('D1')                                                  # a draft
        self.gh.items[50] = {**self.gh.issue(50, state='CLOSED'), 'repo': 'x/other'}
        self.gh.card('I50', Status='Todo')                                  # another repository's
        self.gh.items[51] = self.gh.issue(51, state='CLOSED')
        self.gh.card('I51', archived=True)
        self.gh.hidden = 1
        self.assertEqual(self.run('backfill')[0], 1)                        # the pages miss one: nothing written
        self.assertEqual(len(self.gh.cards), 6)
        self.gh.hidden = 0
        self.assertEqual(self.run('backfill')[0], 0)
        self.assertEqual(self.card('I1'), {'Status': 'In progress', 'Area': 'World'})
        self.assertEqual(self.card('I2'), {'Status': 'Todo', 'Priority': 'P1 high', 'Area': 'Other'})
        self.assertEqual(self.card('P9')['Status'], 'In progress')
        self.assertIsNone(self.gh.card_of('I4'))
        self.assertIsNone(self.gh.card_of('P8'))
        self.assertIsNone(self.gh.card_of('P10'))
        self.assertIsNotNone(self.gh.card_of('I50'))
        self.assertIsNotNone(self.gh.card_of('I51'))
        self.assertEqual(self.run('backfill'), (0, 0))
        pages = [c for t, c in self.gh.calls if 'items(first' in c]
        self.assertTrue(pages and not any('fieldValues' in c for c in pages))   # no list per card: 1 point a page

    def test_done_backfill_adds_recent_finished_work_once_and_waits_for_the_budget(self):
        done = {'board': {**CONFIG['board'], 'issues': {'onClose': 'done'}, 'pullRequests': {'onMerge': 'done'}}}
        run = Run(self.gh, done)
        at = lambda x, days, updated=None: x.update(at=ago(days), **({'updated': ago(updated)} if updated else {}))
        at(self.gh.issue(60, ['prio:high', 'area:world'], state='CLOSED'), 2)
        at(self.gh.issue(61, state='CLOSED'), 40)                           # finished before the window
        at(self.gh.issue(62, state='CLOSED'), 50, updated=1)                # old, only commented on lately
        at(self.gh.issue(63, state='CLOSED'), 3)
        self.gh.card('I63', archived=True)                                  # archived (by hand or auto): left alone
        at(self.gh.issue(64, state='CLOSED'), 5)
        self.gh.card('I64', Status='Todo')
        at(self.gh.pull(70, 'x', state='MERGED'), 1)
        at(self.gh.pull(71, 'x', state='MERGED', cross=True), 1)            # from a fork: never added
        at(self.gh.pull(72, 'x', state='CLOSED'), 1)                        # closed unmerged: not finished work
        for _ in range(30):                                                 # older than the window: never read
            n = 100 + _
            at(self.gh.issue(n, state='CLOSED'), 60 + _)
        self.assertEqual(run('backfill', '--done-days', 30, '--dry-run'), (0, 0))
        self.assertEqual(len(self.gh.cards), 2)
        self.gh.rate.update(remaining=100)                                  # under the floor: one wait, then on
        self.assertEqual(run('backfill', '--done-days', 30)[0], 0)
        self.assertEqual(len(run.sleeps), 1)
        self.assertEqual(self.card('I60'), {'Status': 'Done', 'Priority': 'P1 high', 'Area': 'World'})
        self.assertEqual(self.card('I64'), {'Status': 'Done', 'Area': 'Other'})
        self.assertEqual(self.card('P70'), {'Status': 'Done', 'Area': 'Other'})
        for gone in ('I61', 'I62', 'P71', 'P72', 'I100'):
            self.assertIsNone(self.gh.card_of(gone), gone)
        self.assertEqual(self.gh.card_of('I63')['values'], {})
        self.assertLess(self.gh.listed, 30)                                 # the read stopped at the window's end
        self.gh.rate.update(remaining=4900)
        self.assertEqual(run('backfill', '--done-days', 30), (0, 0))       # again: nothing to write
        self.assertEqual(len(run.sleeps), 1)
        with self.assertRaises(SystemExit):                                 # backfill only
            run('issue', 60, '--done-days', 3)

    def test_a_project_without_a_configured_option_is_a_red_run(self):
        self.gh.issue(3)
        bad = {'board': {**CONFIG['board'], 'fields': {'Area': {'labels': {'area:x': 'Nowhere'}}}}}
        self.assertEqual(Run(self.gh, bad)('issue', 3)[0], 1)
        self.assertEqual(self.gh.cards, {})


if __name__ == '__main__':
    unittest.main()
