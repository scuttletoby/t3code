"""The ci-cost check, run the way the runner runs it (the contract context on stdin), against a fake `gh` that serves
closed pull requests, a branch's workflow runs and a run's jobs from a data file and logs every call. No network.

  python3 -I -B fork-kit/gardener/tests/ci_cost.test.py
"""
import json, os, subprocess, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gardener_fixture as gf  # noqa: E402
from gardener_fixture import contract  # noqa: E402

REPO = 'example-owner/app'


def pr(number, created, merged, updated, ref, head_repo=REPO):
    return {'number': number, 'created_at': created, 'merged_at': merged, 'updated_at': updated,
            'head': {'ref': ref, 'repo': {'full_name': head_repo}}}


def run(rid, created, attempt=1, status='completed', conclusion='success', head_repo=REPO, updated=None):
    return {'id': rid, 'created_at': created, 'updated_at': updated or created, 'run_attempt': attempt,
            'status': status, 'conclusion': conclusion, 'head_repository': {'full_name': head_repo}}


def job(attempt, start, end, conclusion='success'):
    return {'run_attempt': attempt, 'started_at': start, 'completed_at': end, 'conclusion': conclusion}


def data():
    """#5: a re-run (two 10-minute attempts and a skipped job) and a cancelled 5-minute run; a run before it opened and
    one of another repository's branch of the same name are not its. #6: one 5-minute run. #7 closed unmerged, #3
    merged before the window (both skipped), #2 updated before the window (the listing stops there)."""
    return {
        'remaining': 4000,
        'pulls': [pr(7, '2026-11-22T08:00:00Z', None, '2026-11-22T09:00:00Z', 'x'),
                  pr(6, '2026-11-21T08:00:00Z', '2026-11-21T10:00:00Z', '2026-11-21T10:00:00Z', 'feat/b'),
                  pr(5, '2026-11-20T08:00:00Z', '2026-11-20T10:00:00Z', '2026-11-20T10:00:00Z', 'fix/a'),
                  pr(3, '2026-11-09T08:00:00Z', '2026-11-10T10:00:00Z', '2026-11-19T10:00:00Z', 'old'),
                  pr(2, '2026-11-09T08:00:00Z', '2026-11-10T10:00:00Z', '2026-11-10T10:00:00Z', 'older'),
                  pr(1, '2026-11-01T08:00:00Z', '2026-11-02T10:00:00Z', '2026-11-02T10:00:00Z', 'oldest')],
        'runs': {'fix/a': [run(101, '2026-11-20T09:00:00Z', attempt=2),
                           run(102, '2026-11-20T09:30:00Z', conclusion='cancelled'),
                           run(103, '2026-11-20T07:00:00Z'),
                           run(104, '2026-11-20T09:40:00Z', head_repo='someone/app')],
                 'feat/b': [run(201, '2026-11-21T09:00:00Z')]},
        'jobs': {'101': [job(1, '2026-11-20T09:00:00Z', '2026-11-20T09:10:00Z', 'failure'),
                         job(2, '2026-11-20T09:20:00Z', '2026-11-20T09:30:00Z'),
                         job(2, '2026-11-20T09:20:00Z', '2026-11-20T09:21:00Z', 'skipped')],
                 '102': [job(1, '2026-11-20T09:30:00Z', '2026-11-20T09:35:00Z', 'cancelled')],
                 '103': [job(1, '2026-11-20T07:00:00Z', '2026-11-20T09:00:00Z')],
                 '104': [job(1, '2026-11-20T09:40:00Z', '2026-11-20T11:00:00Z')],
                 '201': [job(1, '2026-11-21T09:00:00Z', '2026-11-21T09:05:00Z')]},
    }


SUMMARY = ('2 pull requests merged in the last 7 days: 30 job minutes on their branches (median 15 per pull request, '
           'most 25 on #5); 3 runs: 1 re-run (1 more attempt, 10 minutes), 1 cancelled (5.0 minutes)')


class CiCost(gf.Temp):

    def setUp(self):
        super().setUp()
        os.makedirs(self.root, exist_ok=True)
        self.cache = os.path.join(self.tmp, 'cache', 'ci-cost')
        self.log = os.path.join(self.tmp, 'gh-calls.jsonl')
        self.data_path = os.path.join(self.tmp, 'gh-data.json')
        self.serve(data())
        self.gh = self.script('gh', f"""
            import json, sys
            from urllib.parse import parse_qs, urlsplit
            a = sys.argv[1:]
            with open({self.log!r}, 'a') as log:
                log.write(json.dumps(a) + '\\n')
            d = json.load(open({self.data_path!r}))
            assert a[0] == 'api' and len(a) == 2, a
            if d.get('fail') and d['fail'] in a[1]:
                sys.stderr.write('HTTP 502: Bad Gateway\\n')
                sys.exit(1)
            if a[1] == 'rate_limit':
                print(json.dumps({{'resources': {{'core': {{'remaining': d['remaining']}}}}}}))
                sys.exit(0)
            u = urlsplit(a[1])
            q = {{k: v[0] for k, v in parse_qs(u.query).items()}}
            page, size = int(q['page']), int(q['per_page'])
            parts = u.path.split('/')
            assert parts[:3] == ['repos', 'example-owner', 'app'], parts
            if parts[3:] == ['pulls']:
                assert q['state'] == 'closed' and q['sort'] == 'updated' and q['direction'] == 'desc', q
                items = [p for p in d['pulls'] if 'base' not in q or p.get('base', 'main') == q['base']]
                print(json.dumps(items[(page - 1) * size:page * size]))
            elif parts[3:] == ['actions', 'runs']:
                items = d['runs'].get(q['branch'], [])
                print(json.dumps({{'total_count': len(items), 'workflow_runs': items[(page - 1) * size:page * size]}}))
            elif parts[3:5] == ['actions', 'runs'] and parts[6:] == ['jobs']:
                assert q['filter'] == 'all', q
                items = d['jobs'][parts[5]]
                print(json.dumps({{'total_count': len(items), 'jobs': items[(page - 1) * size:page * size]}}))
            else:
                raise SystemExit('unknown call ' + a[1])
        """)

    def serve(self, d):
        with open(self.data_path, 'w') as f:
            json.dump(d, f)

    def check(self, options=None, code=0, repo=REPO, **more):
        more.setdefault('cacheDir', self.cache)
        ctx = {'version': contract.VERSION, 'project': {'name': 'example', 'repo': repo, 'root': self.root},
               'check': 'ci-cost', 'options': options or {}, 'fix': False, 'today': '2026-11-23', 'gh': self.gh,
               **more}
        r = subprocess.run([sys.executable, '-I', '-B', os.path.join(gf.CHECKS, 'ci-cost')], input=json.dumps(ctx),
                           capture_output=True, text=True, cwd=self.root, timeout=120)
        self.assertEqual(r.returncode, code, r.stderr)
        self.stderr = r.stderr
        return [contract.parse_finding(ln) for ln in r.stdout.splitlines() if ln.strip()]

    def calls(self, clear=True):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            out = [json.loads(ln)[1] for ln in f]
        if clear:
            os.unlink(self.log)
        return out

    def by_id(self, found):
        return {f['id']: f for f in found}

    def test_job_minutes_reruns_and_cancelled_per_merged_pull_request(self):
        found = self.check({'maxMinutesPerPr': 20, 'maxRerunShare': 0.3, 'maxCancelledShare': 0.5})
        self.assertEqual([f['id'] for f in found], ['ci-cost.summary', 'ci-cost.pr-over', 'ci-cost.reruns'])
        got = self.by_id(found)
        self.assertEqual(got['ci-cost.summary']['text'], SUMMARY)
        self.assertEqual(got['ci-cost.summary']['severity'], 'info')
        over = got['ci-cost.pr-over']
        self.assertEqual((over['severity'], over['where']), ('warn', '#5'))
        self.assertEqual(over['text'], '25 job minutes on its branch (over maxMinutesPerPr 20): 2 runs, 1 re-run, '
                                       '1 cancelled')
        self.assertIn('gh run list -R example-owner/app --branch fix/a', over['fix'])
        self.assertEqual(got['ci-cost.reruns']['text'], '1 of 3 runs in the last 7 days were re-run (33%, over 30%)')
        calls = self.calls()
        self.assertEqual(calls[0], 'rate_limit')
        self.assertEqual([c for c in calls if '/pulls' in c],
                         ['repos/example-owner/app/pulls?state=closed&sort=updated&direction=desc&per_page=100&page=1'])
        # Jobs of the runs that are the pull requests', and only those.
        self.assertEqual(sorted(c.split('/')[5] for c in calls if c.endswith('&page=1') and '/jobs?' in c),
                         ['101', '102', '201'])

    def test_no_threshold_no_warning(self):
        self.assertEqual([f['id'] for f in self.check()], ['ci-cost.summary'])

    def test_a_second_run_reads_only_the_listing_and_the_recent_branches_runs(self):
        self.check()
        self.calls()
        found = self.check()
        self.assertEqual(found[0]['text'], SUMMARY)
        # #6 (merged 2 days ago) has its runs listed again for a re-run; #5 (3 days ago) is read from the cache alone.
        self.assertEqual(self.calls(), ['rate_limit',
                                        'repos/example-owner/app/pulls?state=closed&sort=updated&direction=desc'
                                        '&per_page=100&page=1',
                                        'repos/example-owner/app/actions/runs?branch=feat%2Fb&per_page=100&page=1'])
        with open(os.path.join(self.cache, 'ci-cost.json')) as f:
            cache = json.load(f)
        self.assertEqual(sorted(cache['prs']), ['5', '6'])
        self.assertEqual(cache['runs']['101'], {'created': '2026-11-20T09:00:00Z', 'updated': '2026-11-20T09:00:00Z',
                                                'attempts': 2, 'seconds': 1200, 'rerunSeconds': 600,
                                                'cancelled': False})

    def test_a_run_still_going_is_partial_and_read_again_next_time(self):
        d = data()
        d['runs']['feat/b'] = [run(201, '2026-11-21T09:00:00Z', status='in_progress', conclusion=None)]
        self.serve(d)
        found = self.check()
        self.assertEqual([f['id'] for f in found], ['ci-cost.summary', 'ci-cost.partial'])
        self.assertIn('25 job minutes', found[0]['text'])
        self.assertEqual(found[1]['severity'], 'warn')
        self.assertEqual(found[1]['text'], '1 run not finished (#6): the minutes are of the finished runs only')
        self.calls()
        self.serve(data())
        self.assertEqual(self.check()[0]['text'], SUMMARY)
        calls = self.calls()
        self.assertIn('repos/example-owner/app/actions/runs?branch=feat%2Fb&per_page=100&page=1', calls)
        self.assertNotIn('repos/example-owner/app/actions/runs?branch=fix%2Fa&per_page=100&page=1', calls)

    def test_a_re_run_after_the_pull_request_was_cached_is_read_again(self):
        self.check()
        # The pull request is unchanged (its merge time too); its run has a new attempt with the same update time, so
        # the attempt alone is tested.
        d = data()
        d['runs']['feat/b'] = [run(201, '2026-11-21T09:00:00Z', attempt=2)]
        d['jobs']['201'].append(job(2, '2026-11-22T09:10:00Z', '2026-11-22T09:15:00Z'))
        self.serve(d)
        self.calls()
        self.assertIn('35 job minutes', self.check()[0]['text'])
        self.assertIn('repos/example-owner/app/actions/runs/201/jobs?filter=all&per_page=100&page=1', self.calls())

    def test_a_run_updated_after_the_read_is_read_again(self):
        self.check()
        d = data()      # the same attempt, updated later (its jobs changed)
        d['runs']['feat/b'] = [run(201, '2026-11-21T09:00:00Z', updated='2026-11-22T09:00:00Z')]
        d['jobs']['201'] = [job(1, '2026-11-21T09:00:00Z', '2026-11-21T09:15:00Z')]
        self.serve(d)
        self.calls()
        self.assertIn('40 job minutes', self.check()[0]['text'])
        self.assertIn('repos/example-owner/app/actions/runs/201/jobs?filter=all&per_page=100&page=1', self.calls())
        self.check()
        self.assertNotIn('repos/example-owner/app/actions/runs/201/jobs?filter=all&per_page=100&page=1', self.calls())

    def test_a_still_going_re_run_of_a_cached_pull_request_is_partial(self):
        self.check()
        d = data()
        d['runs']['feat/b'] = [run(201, '2026-11-21T09:00:00Z', attempt=2, status='in_progress', conclusion=None)]
        self.serve(d)
        found = self.check()
        self.assertEqual([f['id'] for f in found], ['ci-cost.summary', 'ci-cost.partial'])
        self.assertEqual(found[1]['text'], '1 run not finished (#6): the minutes are of the finished runs only')

    def test_max_calls_cuts_off_and_the_next_run_goes_on(self):
        found = self.check({'maxCalls': 3})
        got = self.by_id(found)
        self.assertEqual(sorted(got), ['ci-cost.partial', 'ci-cost.summary'])
        self.assertEqual(got['ci-cost.partial']['text'],
                         'maxCalls (3) ran out: 0 of 2 merged pull requests read, 2 not yet')
        self.assertEqual(len([c for c in self.calls() if c != 'rate_limit']), 3)
        found = self.check({'maxCalls': 3})
        self.assertEqual([f['id'] for f in found], ['ci-cost.summary', 'ci-cost.partial'])
        found = self.check({'maxCalls': 3})
        self.assertEqual([(f['id'], f['text']) for f in found], [('ci-cost.summary', SUMMARY)])

    def test_a_low_budget_makes_no_call_and_reports_from_the_cache(self):
        self.check()
        d = data()
        d['remaining'] = 10
        self.serve(d)
        self.calls()
        found = self.check()
        self.assertEqual(found[0]['text'], SUMMARY)
        self.assertEqual(found[1]['id'], 'ci-cost.partial')
        self.assertIn('the REST budget is 10 (under minRemaining 1000): no call made', found[1]['text'])
        self.assertEqual(self.calls(), ['rate_limit'])

    def test_a_github_error_fails_the_check_and_writes_no_cache(self):
        d = data()
        d['fail'] = '/jobs'
        self.serve(d)
        self.check(code=1)
        self.assertIn('HTTP 502', self.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.cache, 'ci-cost.json')))

    def test_a_dry_run_writes_no_cache(self):
        self.assertEqual(self.check(dryRun=True)[0]['text'], SUMMARY)
        self.assertFalse(os.path.exists(self.cache))

    def test_a_broken_or_other_repository_cache_is_read_as_empty(self):
        os.makedirs(self.cache)
        for text in ('{not json', json.dumps({'version': 1, 'key': 'other/repo\0', 'runs': {}, 'prs': {}})):
            with open(os.path.join(self.cache, 'ci-cost.json'), 'w') as f:
                f.write(text)
            self.assertEqual(self.check()[0]['text'], SUMMARY)

    def test_a_cache_entry_with_a_bad_time_is_read_as_empty_and_rewritten(self):
        self.check()
        path = os.path.join(self.cache, 'ci-cost.json')
        with open(path) as f:
            good = json.load(f)
        for where, key in (('prs', '5'), ('runs', '101')):
            for bad in ('', '2026-11-20', '2026-13-45T99:00:00Z'):
                with self.subTest(where=where, bad=bad):
                    broken = json.loads(json.dumps(good))
                    broken[where][key]['mergedAt' if where == 'prs' else 'created'] = bad
                    with open(path, 'w') as f:
                        json.dump(broken, f)
                    self.calls()
                    self.assertEqual(self.check()[0]['text'], SUMMARY)
                    self.assertIn('/actions/runs/101/jobs?', ' '.join(self.calls()))      # the whole window read
                    with open(path) as f:
                        self.assertEqual(json.load(f), good)

    def test_a_newer_cache_is_not_overwritten(self):
        os.makedirs(self.cache)
        path = os.path.join(self.cache, 'ci-cost.json')
        with open(path, 'w') as f:
            f.write('{"version": 99}')
        self.assertEqual(self.check()[0]['text'], SUMMARY)
        with open(path) as f:
            self.assertEqual(f.read(), '{"version": 99}')

    def test_branch_names_are_quoted_in_the_api_path(self):
        d = data()
        d['pulls'][1]['head']['ref'] = 'a&b c'
        d['runs']['a&b c'] = d['runs'].pop('feat/b')
        self.serve(d)
        self.assertEqual(self.check()[0]['text'], SUMMARY)
        self.assertIn('repos/example-owner/app/actions/runs?branch=a%26b%20c&per_page=100&page=1', self.calls())

    def test_the_listing_stops_at_the_first_pull_request_updated_before_the_window(self):
        d = data()
        d['pulls'] = d['pulls'][:4] + [pr(n, '2026-11-01T08:00:00Z', '2026-11-02T10:00:00Z', '2026-11-02T10:00:00Z',
                                          f'b{n}') for n in range(100, 250)]
        self.serve(d)
        self.assertEqual(self.check()[0]['text'], SUMMARY)
        self.assertEqual(len([c for c in self.calls() if '/pulls?' in c]), 1)

    def test_nothing_merged(self):
        d = data()
        d['pulls'] = d['pulls'][3:]
        self.serve(d)
        self.assertEqual([(f['id'], f['text']) for f in self.check()],
                         [('ci-cost.summary', 'no pull request merged in the last 7 days')])

    def test_no_repo_and_bad_options(self):
        self.assertEqual([f['id'] for f in self.check(repo='')], ['ci-cost.no-repo'])
        self.check({'dayz': 7}, code=1)
        self.assertIn('unknown option "dayz"', self.stderr)
        self.check({'days': 0}, code=1)
        self.check({'maxRerunShare': 2}, code=1)
        self.assertEqual(self.calls(), [])


CHECK = 'checks/ci-cost'
MUTATIONS = {
    'runs from before the opening are not the pull request\'s': (
        CHECK, 'not opened <= created <= merged', 'not created <= merged',
        'CiCost.test_job_minutes_reruns_and_cancelled_per_merged_pull_request'),
    'runs of another repository\'s branch of that name are not its': (
        CHECK, '        if head_repo and (', '        if False and (',
        'CiCost.test_job_minutes_reruns_and_cancelled_per_merged_pull_request'),
    'skipped jobs take no time': (
        CHECK, "    if job.get('conclusion') == 'skipped':", '    if False:',
        'CiCost.test_job_minutes_reruns_and_cancelled_per_merged_pull_request'),
    'earlier attempts are re-run time': (
        CHECK, "job['run_attempt'] < attempt", "job['run_attempt'] < 0",
        'CiCost.test_a_second_run_reads_only_the_listing_and_the_recent_branches_runs'),
    'a run still going is not cached': (
        CHECK, "        if run.get('status') != 'completed':", '        if False:',
        'CiCost.test_a_run_still_going_is_partial_and_read_again_next_time'),
    'a run not finished is a partial report': (
        CHECK, '    if unfinished:', '    if False:',
        'CiCost.test_a_run_still_going_is_partial_and_read_again_next_time'),
    'a cached time is checked': (
        CHECK, "and all(stamp(e[k]) for k in TIME_KEYS if k in e)", 'and True',
        'CiCost.test_a_cache_entry_with_a_bad_time_is_read_as_empty_and_rewritten'),
    'a run updated after the read is read again': (
        CHECK, "runs_cache[rid]['updated'] == updated_of(run)", 'True',
        'CiCost.test_a_run_updated_after_the_read_is_read_again'),
    'a recently merged cached pull request is listed again': (
        CHECK, ' and stamp(known[\'mergedAt\']) < relist_from', '',
        'CiCost.test_a_re_run_after_the_pull_request_was_cached_is_read_again'),
    'a run re-run after the read is read again': (
        CHECK, "runs_cache[rid]['attempts'] >= (run.get('run_attempt') or 1)", 'True',
        'CiCost.test_a_re_run_after_the_pull_request_was_cached_is_read_again'),
    'maxCalls is kept': (
        CHECK, '            if self.left <= 0:', '            if False:',
        'CiCost.test_max_calls_cuts_off_and_the_next_run_goes_on'),
    'minRemaining is kept': (
        CHECK, '        if left < min_left:', '        if False:',
        'CiCost.test_a_low_budget_makes_no_call_and_reports_from_the_cache'),
    'a dry run writes no cache': (
        CHECK, '    if not dry and cache_path and not newer:', '    if cache_path and not newer:',
        'CiCost.test_a_dry_run_writes_no_cache'),
    'a newer cache is not overwritten': (
        CHECK, '    if not dry and cache_path and not newer:', '    if not dry and cache_path:',
        'CiCost.test_a_newer_cache_is_not_overwritten'),
    'the listing stops at the window': (
        CHECK, '            if updated is not None and updated < start:\n                break',
        '            if updated is not None and updated < start:\n                continue',
        'CiCost.test_the_listing_stops_at_the_first_pull_request_updated_before_the_window'),
    'branch names are quoted': (
        CHECK, "urllib.parse.quote(s, safe='')", 's', 'CiCost.test_branch_names_are_quoted_in_the_api_path'),
}


class RedCheck(unittest.TestCase):

    def test_each_guard_has_a_test_that_fails_without_it(self):
        gf.red_check(self, os.path.abspath(__file__), MUTATIONS)


if __name__ == '__main__':
    unittest.main()
