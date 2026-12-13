"""The queue-wait check, run the way the runner runs it (the contract context on stdin), against a fake `gh` that
serves the GitHub GraphQL search (merged pull requests, open ones with the label) from a data file and logs every
call. No network.

  python3 -I -B fork-kit/gardener/tests/queue_wait.test.py
"""
import datetime, json, os, subprocess, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gardener_fixture as gf  # noqa: E402
from gardener_fixture import contract  # noqa: E402

REPO = 'example-owner/app'
LABEL = 'fork:merge-ready'


def ev(kind, at, label=LABEL):
    return {'__typename': kind, 'createdAt': at, 'label': {'name': label}}


def pr(number, merged, *events, more=False):
    return {'number': number, 'mergedAt': merged,
            'timelineItems': {'pageInfo': {'hasNextPage': more}, 'nodes': list(events)}}


def ago(minutes):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes)
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def data():
    """#5: on 1 h, off 30 min, on 30 min until its merge (1 h 30 min; a label put on after the merge does not
    count, and it carried docs for 1 h 50 min). #6: 20 min. #7: merged without the label. #4: merged before the
    window (the search's day is not the check's), skipped. Open: #9 labelled 5 h ago, #8 2 h 40 min ago (taken off
    for 40 min of it)."""
    return {
        'remaining': 4000,
        'merged': [pr(5, '2026-11-20T12:00:00Z', ev('LabeledEvent', '2026-11-20T10:00:00Z'),
                      ev('LabeledEvent', '2026-11-20T10:10:00Z', 'docs'),
                      ev('UnlabeledEvent', '2026-11-20T11:00:00Z'), ev('LabeledEvent', '2026-11-20T11:30:00Z'),
                      ev('LabeledEvent', '2026-11-20T11:40:00Z'), ev('UnlabeledEvent', '2026-11-20T12:30:00Z'),
                      ev('LabeledEvent', '2026-11-20T13:00:00Z')),
                   pr(6, '2026-11-21T10:20:00Z', ev('LabeledEvent', '2026-11-21T10:00:00Z')),
                   pr(7, '2026-11-22T09:00:00Z', ev('LabeledEvent', '2026-11-22T10:00:00Z')),
                   pr(4, '2026-11-15T23:00:00Z', ev('LabeledEvent', '2026-11-15T10:00:00Z'))],
        'open': [pr(9, None, ev('LabeledEvent', ago(300))),
                 pr(8, None, ev('LabeledEvent', ago(160)), ev('UnlabeledEvent', ago(100)),
                    ev('LabeledEvent', ago(60)))],
    }


SUMMARY = ('2 pull requests merged in the last 7 days waited in the queue (label fork:merge-ready): median 55 min, '
           'longest 1 h 30 min on #5; 1 merged without the label; 2 open ones wait now, longest 5 h 00 min on #9')


class QueueWait(gf.Temp):

    def setUp(self):
        super().setUp()
        os.makedirs(self.root, exist_ok=True)
        self.log = os.path.join(self.tmp, 'gh-calls.jsonl')
        self.data_path = os.path.join(self.tmp, 'gh-data.json')
        self.serve(data())
        self.gh = self.script('gh', f"""
            import json, sys
            a = sys.argv[1:]
            with open({self.log!r}, 'a') as log:
                log.write(json.dumps(a) + '\\n')
            d = json.load(open({self.data_path!r}))
            assert a[0] == 'api', a
            if d.get('fail') and d['fail'] in ' '.join(a):
                sys.stderr.write('HTTP 502: Bad Gateway\\n')
                sys.exit(1)
            if a[1:] == ['rate_limit']:
                print(json.dumps({{'resources': {{'graphql': {{'remaining': d['remaining']}}}}}}))
                sys.exit(0)
            assert a[1] == 'graphql' and a[2] == '-f' and a[3].startswith('query=') and 'search(' in a[3], a
            f = dict(x.split('=', 1) for x in a[5::2])
            kind = 'merged' if ' is:merged ' in f['q'] else 'open'
            items = d[kind]
            at = int(f.get('after', 0))
            page = items[at:at + 100]
            more = at + 100 < len(items)
            print(json.dumps({{'data': {{'search': {{
                'issueCount': d.get(kind + '_count', len(items)),
                'pageInfo': {{'hasNextPage': more, 'endCursor': str(at + 100) if more else None}},
                'nodes': page}}}}}}))
        """)

    def serve(self, d):
        with open(self.data_path, 'w') as f:
            json.dump(d, f)

    def check(self, options=None, code=0, repo=REPO):
        ctx = {'version': contract.VERSION, 'project': {'name': 'example', 'repo': repo, 'root': self.root},
               'check': 'queue-wait', 'options': options or {}, 'fix': False, 'today': '2026-11-23',
               'gh': self.gh}
        r = subprocess.run([sys.executable, '-I', '-B', os.path.join(gf.CHECKS, 'queue-wait')], input=json.dumps(ctx),
                           capture_output=True, text=True, cwd=self.root, timeout=120)
        self.assertEqual(r.returncode, code, r.stderr)
        self.stderr = r.stderr
        return [contract.parse_finding(ln) for ln in r.stdout.splitlines() if ln.strip()]

    def searches(self):
        """The search query strings (and after cursors) asked since the last call."""
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            calls = [json.loads(ln) for ln in f]
        os.unlink(self.log)
        return [' '.join(x for x in c[5::2]) for c in calls if c[1] == 'graphql']

    def test_time_with_the_label_until_the_merge_or_now(self):
        found = self.check({'maxMinutes': 60})
        self.assertEqual([(f['id'], f['where']) for f in found],
                         [('queue-wait.summary', ''), ('queue-wait.pr-over', '#5'), ('queue-wait.waiting', '#8'),
                          ('queue-wait.waiting', '#9')])
        self.assertEqual(found[0]['text'], SUMMARY)
        self.assertEqual(found[0]['severity'], 'info')
        self.assertEqual(found[1]['text'], 'waited 1 h 30 min in the queue before its merge (over maxMinutes 60)')
        self.assertIn('gh pr view 5 -R example-owner/app --comments', found[1]['fix'])
        self.assertEqual(found[2]['text'], 'has waited 2 h 00 min in the queue (over maxMinutes 60)')
        self.assertEqual(self.searches(), ['q=repo:example-owner/app is:pr is:merged merged:>=2026-11-16',
                                           'q=repo:example-owner/app is:pr is:open label:"fork:merge-ready"'])
        # no maxMinutes: no warning; a branch narrows both searches; another label is another queue
        found = self.check({'branch': 'main', 'label': 'docs'})
        self.assertEqual([f['id'] for f in found], ['queue-wait.summary'])
        self.assertEqual(found[0]['text'], '1 pull request merged in the last 7 days into main waited in the queue '
                                           '(label docs): median 1 h 50 min, longest 1 h 50 min on #5; 2 merged '
                                           'without the label; none waits now')
        self.assertEqual(self.searches(), ['q=repo:example-owner/app is:pr is:merged merged:>=2026-11-16 base:"main"',
                                           'q=repo:example-owner/app is:pr is:open label:"docs" base:"main"'])

    def test_pages_and_what_github_leaves_out_is_partial(self):
        d = data()
        d['merged'] = [pr(n, '2026-11-20T12:00:00Z', ev('LabeledEvent', '2026-11-20T11:00:00Z'), more=n == 120)
                       for n in range(100, 250)]
        d['open'] = []
        d['merged_count'] = 160
        self.serve(d)
        found = self.check()
        self.assertEqual([f['id'] for f in found], ['queue-wait.summary', 'queue-wait.partial'])
        self.assertTrue(found[0]['text'].startswith('150 pull requests merged in the last 7 days waited'), found[0])
        self.assertEqual(found[1]['text'], 'GitHub gave 1000 search results at most: 10 pull requests not read; more '
                                           'than 100 label events, the later ones not read: #120')
        self.assertEqual([s.split(' after=')[1:] for s in self.searches()], [[], ['100'], []])

    def test_low_budget_makes_no_search(self):
        d = data()
        d['remaining'] = 150
        self.serve(d)
        found = self.check()
        self.assertEqual([f['id'] for f in found], ['queue-wait.partial'])
        self.assertIn('the GraphQL budget is 150 (under minRemaining 200)', found[0]['text'])
        self.assertEqual(self.searches(), [])
        self.assertEqual([f['id'] for f in self.check({'minRemaining': 100})][0], 'queue-wait.summary')

    def test_no_repo_bad_options_and_a_github_error(self):
        self.assertEqual([f['id'] for f in self.check(repo='')], ['queue-wait.no-repo'])
        self.check({'dayz': 7}, code=1)
        self.assertIn('unknown option "dayz"', self.stderr)
        for bad in ({'days': 0}, {'label': ''}, {'label': 'a"b'}, {'maxMinutes': -1}):
            self.check(bad, code=1)
        self.assertEqual(self.searches(), [])
        d = data()
        d['fail'] = 'is:open'
        self.serve(d)
        self.assertEqual(self.check(code=1), [])
        self.assertIn('HTTP 502', self.stderr)


if __name__ == '__main__':
    unittest.main()
