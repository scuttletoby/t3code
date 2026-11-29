"""The ci-cost check, run the way the runner runs it (the contract context on stdin) against a fake `gh` that serves
the Actions runs list (its `created` range filter, its paging and its 1000-run cap) and the closed pull requests list.
No network, no root.

  python3 -I -B fork-kit/gardener/tests/ci-cost.test.py
"""
import json, os, subprocess, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gardener_fixture as gf  # noqa: E402
from gardener_fixture import contract  # noqa: E402

REPO = 'example-owner/app'
TODAY = '2026-11-23'


def run(rid, created, minutes=10, event='pull_request', branch='feature-a', conclusion='success', attempt=1,
        status='completed', head=REPO):
    return {'id': rid, 'created_at': created, 'run_started_at': created, 'event': event, 'head_branch': branch,
            'status': status, 'conclusion': conclusion if status == 'completed' else None, 'run_attempt': attempt,
            'updated_at': _plus(created, minutes), 'head_repository': {'full_name': head}}


def _plus(t, minutes):
    import datetime
    d = datetime.datetime.fromisoformat(t.replace('Z', '+00:00')) + datetime.timedelta(minutes=minutes)
    return d.strftime('%Y-%m-%dT%H:%M:%SZ')


def pr(number, ref, created, merged, updated=None, head=REPO):
    return {'number': number, 'created_at': created, 'merged_at': merged, 'updated_at': updated or merged or created,
            'head': {'ref': ref, 'repo': {'full_name': head}}}


class CiCost(gf.Temp):

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.tmp, 'gh-calls.log')
        self.cache = os.path.join(self.tmp, 'cache')

    def fake_gh(self, runs, prs=(), remaining=4000, page=None, fail_runs=False):
        """runs and prs: the repository's. page: the runs list's page size (default: as asked)."""
        data = os.path.join(self.tmp, 'gh-data.json')
        with open(data, 'w') as f:
            json.dump({'runs': runs, 'prs': sorted(prs, key=lambda p: p['updated_at'], reverse=True)}, f)
        return self.script('gh', f"""
            import json, sys, urllib.parse
            a = sys.argv[1:]
            with open({self.log!r}, 'a') as log:
                log.write(json.dumps(a) + '\\n')
            assert a[0] == 'api' and len(a) == 2, a
            if a[1] == 'rate_limit':
                print(json.dumps({{'resources': {{'core': {{'remaining': {remaining}}}}}}}))
                sys.exit(0)
            path, _, query = a[1].partition('?')
            q = dict(urllib.parse.parse_qsl(query))
            d = json.load(open({data!r}))
            size, n = int(q['per_page']), int(q['page'])
            if path == 'repos/{REPO}/actions/runs':
                if {fail_runs!r}:
                    sys.stderr.write('HTTP 502: Bad Gateway\\n')
                    sys.exit(1)
                assert q['exclude_pull_requests'] == 'true', q
                lo, hi = q['created'].split('..')
                hit = [r for r in d['runs'] if lo <= r['created_at'] <= hi]
                hit.sort(key=lambda r: r['created_at'], reverse=True)
                size = {page!r} or size
                # GitHub lists at most 1000 runs for one filter; the fake's cap is 4 runs, said as a count over 1000
                total = len(hit) if len(hit) <= 4 else 1000 + len(hit)
                print(json.dumps({{'total_count': total, 'workflow_runs': hit[(n - 1) * size:n * size]}}))
            elif path == 'repos/{REPO}/pulls':
                assert q['state'] == 'closed' and q['sort'] == 'updated' and q['direction'] == 'desc', q
                print(json.dumps(d['prs'][(n - 1) * size:n * size]))
            else:
                raise SystemExit('unexpected ' + a[1])
        """)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(ln)[1] for ln in f]

    def run_lists(self):
        return [c for c in self.calls() if c.startswith(f'repos/{REPO}/actions/runs')]

    def check(self, gh, options=None, code=0, repo=REPO, today=TODAY, **more):
        more.setdefault('cacheDir', self.cache)
        ctx = {'version': contract.VERSION, 'project': {'name': 'example', 'repo': repo, 'root': self.root},
               'check': 'ci-cost', 'options': {'lookbackDays': 0, **(options or {})}, 'fix': False, 'today': today,
               'gh': gh, **more}
        r = subprocess.run([sys.executable, '-I', '-B', os.path.join(gf.CHECKS, 'ci-cost')], input=json.dumps(ctx),
                           capture_output=True, text=True, cwd=self.root, timeout=120)
        self.assertEqual(r.returncode, code, r.stderr)
        self.stderr = r.stderr
        return [contract.parse_finding(ln) for ln in r.stdout.splitlines() if ln.strip()]

    def by_id(self, found):
        out = {}
        for f in found:
            out.setdefault(f['id'], []).append(f)
        return out

    # --- what it reports ------------------------------------------------------------------------------------------

    def test_no_repo_is_a_note(self):
        found = self.check(self.fake_gh([]), repo='')
        self.assertEqual([f['id'] for f in found], ['ci-cost.no-repo'])
        self.assertEqual(self.calls(), [])

    def test_minutes_go_to_merged_pull_requests_main_and_the_rest(self):
        runs = [
            # pull request 7 (opened 11-21 10:00, merged 11-22 12:00): a push before it opened, its runs, one after
            run(1, '2026-11-21T09:30:00Z', 5, event='push'),
            run(2, '2026-11-21T10:05:00Z', 20),
            run(3, '2026-11-22T11:00:00Z', 30, conclusion='failure'),
            run(4, '2026-11-22T12:05:00Z', 1, event='pull_request_target', conclusion='skipped'),
            run(5, '2026-11-22T13:00:00Z', 40),                        # an hour after the merge: not its run
            run(6, '2026-11-19T09:00:00Z', 50),                        # more than a day before it opened
            # the base branch
            run(10, '2026-11-22T12:10:00Z', 15, event='push', branch='main'),
            run(11, '2026-11-23T03:00:00Z', 6, event='schedule', branch='main'),
            # a pull request that closed unmerged, one merged after the window, and a fork's branch of the same name
            run(20, '2026-11-22T08:00:00Z', 9, branch='abandoned'),
            run(21, '2026-11-23T05:00:00Z', 4, branch='later'),
            run(22, '2026-11-22T09:00:00Z', 8, head='someone/app'),
            # still running: not counted
            run(30, '2026-11-23T06:00:00Z', 3, status='in_progress'),
        ]
        prs = [pr(7, 'feature-a', '2026-11-21T10:00:00Z', '2026-11-22T12:00:00Z'),
               pr(8, 'abandoned', '2026-11-21T10:00:00Z', None, updated='2026-11-22T09:00:00Z'),
               pr(9, 'later', '2026-11-23T04:00:00Z', '2026-11-24T01:00:00Z'),
               pr(1, 'old', '2026-11-01T10:00:00Z', '2026-11-02T10:00:00Z')]
        found = self.by_id(self.check(self.fake_gh(runs, prs), {'days': 5, 'prMinutesWarn': 50}))
        self.assertEqual(found['ci-cost.summary'][0]['text'],
                         '2026-11-19 to 2026-11-23 (UTC days): 11 finished runs, 188 run minutes: 56 on the 1 pull '
                         'requests merged in it, 21 on main, 111 on other branches and events')
        self.assertEqual(found['ci-cost.running'][0]['text'], '1 run(s) not finished yet, not counted')
        self.assertEqual(found['ci-cost.merged'][0]['text'],
                         'run minutes per merged pull request: median 56, mean 56, highest 56 (#7); runs started '
                         'before 2026-11-19 are not counted')
        heavy = found['ci-cost.pr-heavy']
        self.assertEqual([(f['where'], f['severity']) for f in heavy], [('#7', 'warn')])
        self.assertEqual(heavy[0]['text'], '56 run minutes over 4 runs (1 failed, 0 cancelled, 0 re-run), over the '
                                           '50 this check warns at')

    def test_a_pull_request_under_its_limit_or_with_no_limit_is_no_warning(self):
        runs = [run(1, '2026-11-22T10:05:00Z', 30)]
        prs = [pr(7, 'feature-a', '2026-11-22T10:00:00Z', '2026-11-22T12:00:00Z')]
        for options in ({}, {'prMinutesWarn': None}):
            found = self.by_id(self.check(self.fake_gh(runs, prs), options))
            self.assertNotIn('ci-cost.pr-heavy', found, options)

    def test_only_the_heaviest_top_pull_requests_warn_and_the_rest_are_counted(self):
        runs, prs = [], []
        for i in range(1, 5):
            runs.append(run(i, '2026-11-22T10:05:00Z', 10 * i, branch=f'b{i}'))
            prs.append(pr(i, f'b{i}', '2026-11-22T10:00:00Z', '2026-11-22T12:00:00Z'))
        found = self.by_id(self.check(self.fake_gh(runs, prs, page=2), {'prMinutesWarn': 5, 'top': 2}))
        self.assertEqual([f['where'] for f in found['ci-cost.pr-heavy']], ['#4', '#3'])
        self.assertEqual(found['ci-cost.pr-heavy-more'][0]['text'], '2 more merged pull requests over 5 run minutes')
        self.assertEqual(found['ci-cost.merged'][0]['text'].split(';')[0],
                         'run minutes per merged pull request: median 25, mean 25, highest 40 (#4)')

    def test_re_runs_cancelled_and_failed_runs_warn_over_their_share(self):
        runs = [run(1, '2026-11-23T01:00:00Z', 10, attempt=2), run(2, '2026-11-23T02:00:00Z', 30,
                                                                    conclusion='cancelled'),
                run(3, '2026-11-23T03:00:00Z', 20, conclusion='failure'), run(4, '2026-11-23T04:00:00Z', 40)]
        found = self.by_id(self.check(self.fake_gh(runs), {'days': 1, 'failedShareWarn': 0.1}))
        self.assertEqual([(f['severity'], f['text']) for f in found['ci-cost.reruns']],
                         [('warn', '1 of 4 runs were re-run (25 %; 10 run minutes in their last attempts) (over the '
                                   '5 % this check warns at)')])
        self.assertEqual([(f['severity'], f['text']) for f in found['ci-cost.cancelled']],
                         [('warn', "1 cancelled runs took 30 run minutes (30 % of the window's) (over the 15 % this "
                                   "check warns at)")])
        self.assertEqual(found['ci-cost.failed'][0]['severity'], 'warn')
        self.assertTrue(found['ci-cost.failed'][0]['fix'])
        quiet = self.by_id(self.check(self.fake_gh(runs), {'days': 1, 'rerunShareWarn': None,
                                                           'cancelledShareWarn': 0.5}))
        for name in ('ci-cost.reruns', 'ci-cost.cancelled', 'ci-cost.failed'):
            self.assertEqual(quiet[name][0]['severity'], 'info', name)
            self.assertEqual(quiet[name][0]['fix'], '', name)

    # --- how it reads GitHub --------------------------------------------------------------------------------------

    def test_a_day_over_the_list_cap_is_read_in_halves_and_every_run_counts_once(self):
        runs = [run(i, '2026-11-23T%02d:00:00Z' % (2 * i), 1) for i in range(10)]
        found = self.by_id(self.check(self.fake_gh(runs, page=3), {'days': 1}))
        self.assertIn('10 finished runs, 10 run minutes', found['ci-cost.summary'][0]['text'])
        ranges = {c.split('created=')[1].split('&')[0] for c in self.run_lists()}
        self.assertIn('2026-11-23T00:00:00Z..2026-11-23T23:59:59Z', ranges)
        self.assertIn('2026-11-23T00:00:00Z..2026-11-23T11:59:59Z', ranges)
        self.assertIn('2026-11-23T12:00:00Z..2026-11-23T23:59:59Z', ranges)

    def test_finished_old_days_are_cached_and_not_read_again(self):
        runs = [run(1, '2026-11-19T10:00:00Z', 10), run(2, '2026-11-20T10:00:00Z', 10, status='queued'),
                run(3, '2026-11-21T10:00:00Z', 10), run(4, '2026-11-22T10:00:00Z', 10),
                run(5, '2026-11-23T10:00:00Z', 10)]
        gh = self.fake_gh(runs)
        first = self.by_id(self.check(gh, {'days': 5}))
        self.assertIn('4 finished runs, 40 run minutes', first['ci-cost.summary'][0]['text'])
        with open(os.path.join(self.cache, 'runs.json')) as f:
            self.assertEqual(sorted(json.load(f)['days']), ['2026-11-19', '2026-11-21'])   # 11-20 has a queued run
        os.unlink(self.log)
        again = self.by_id(self.check(gh, {'days': 5}))
        self.assertEqual(again['ci-cost.summary'], first['ci-cost.summary'])
        days = sorted({c.split('created=')[1][:10] for c in self.run_lists()})
        self.assertEqual(days, ['2026-11-20', '2026-11-22', '2026-11-23'])
        # a day gone out of the window leaves the cache
        self.check(gh, {'days': 4})
        with open(os.path.join(self.cache, 'runs.json')) as f:
            self.assertEqual(sorted(json.load(f)['days']), ['2026-11-21'])

    def test_a_dry_run_writes_no_cache_and_a_broken_or_other_repository_cache_is_read_as_empty(self):
        gh = self.fake_gh([run(1, '2026-11-19T10:00:00Z', 10)])
        self.check(gh, {'days': 5}, dryRun=True)
        self.assertFalse(os.path.exists(self.cache))
        os.makedirs(self.cache)
        path = os.path.join(self.cache, 'runs.json')
        bad_row = [[1, '2026-11-19T10:00:00Z', 'push', 'main', REPO, 'success', 1, 'x']]
        for text in ('{not json', json.dumps({'version': 1, 'repo': 'other/app', 'days': {'2026-11-19': []}}),
                     json.dumps({'version': 99, 'repo': REPO, 'days': {'2026-11-19': []}}),
                     json.dumps({'version': 1, 'repo': REPO, 'days': {'2026-11-19': bad_row}})):
            with open(path, 'w') as f:
                f.write(text)
            os.unlink(self.log)
            found = self.by_id(self.check(gh, {'days': 5}))
            self.assertIn('1 finished runs, 10 run minutes', found['ci-cost.summary'][0]['text'], text)
            self.assertTrue(any('created=2026-11-19' in c for c in self.run_lists()), text)

    def test_a_low_budget_reads_nothing_new_and_says_so(self):
        os.makedirs(self.cache)
        with open(os.path.join(self.cache, 'runs.json'), 'w') as f:
            json.dump({'version': 1, 'repo': REPO,
                       'days': {'2026-11-19': [[1, '2026-11-19T10:00:00Z', 'push', 'main', REPO, 'success', 1, 600]]}},
                      f)
        found = self.by_id(self.check(self.fake_gh([run(2, '2026-11-23T10:00:00Z', 10)], remaining=500),
                                      {'days': 5}))
        self.assertEqual(self.run_lists(), [])
        part = found['ci-cost.partial'][0]
        self.assertEqual(part['severity'], 'warn')
        self.assertIn('4 day(s) of runs (2026-11-20 to 2026-11-23) not read, as the REST budget left this hour is '
                      '500, under minRemaining (1000)', part['text'])
        self.assertIn('1 finished runs, 10 run minutes: 0 on merged pull requests (not read), 10 on main',
                      found['ci-cost.summary'][0]['text'])
        self.assertNotIn('ci-cost.merged', found)

    def test_max_calls_cuts_the_run_short_and_the_cache_keeps_the_finished_days(self):
        runs = [run(i, f'2026-11-{17 + i}T10:00:00Z', 10) for i in range(1, 6)]
        gh = self.fake_gh(runs)
        found = self.by_id(self.check(gh, {'days': 5, 'maxCalls': 2}))
        self.assertIn('3 day(s) of runs (2026-11-21 to 2026-11-23) not read, as maxCalls (2)',
                      found['ci-cost.partial'][0]['text'])
        with open(os.path.join(self.cache, 'runs.json')) as f:
            self.assertEqual(sorted(json.load(f)['days']), ['2026-11-19', '2026-11-20'])   # 11-18: before the window
        found = self.by_id(self.check(gh, {'days': 5, 'maxCalls': 2}))
        self.assertIn('1 day(s) of runs (2026-11-23 to 2026-11-23) not read', found['ci-cost.partial'][0]['text'])
        found = self.by_id(self.check(gh, {'days': 5, 'maxCalls': 5}))
        self.assertNotIn('ci-cost.partial', found)
        self.assertIn('4 finished runs, 40 run minutes', found['ci-cost.summary'][0]['text'])

    def test_a_github_error_fails_the_check_and_writes_nothing(self):
        self.check(self.fake_gh([run(1, '2026-11-19T10:00:00Z', 10)], fail_runs=True), {'days': 5}, code=1)
        self.assertFalse(os.path.exists(self.cache))
        self.assertIn('HTTP 502', self.stderr)

    def test_bad_options_fail_the_check(self):
        gh = self.fake_gh([])
        for options, why in (({'colour': 1}, "unknown key 'colour'"), ({'repo': 'other/app'}, 'no "repo" option'),
                             ({'days': 0}, 'days must be'), ({'days': True}, 'days must be'),
                             ({'rerunShareWarn': 2}, 'rerunShareWarn must be'),
                             ({'prMinutesWarn': -1}, 'prMinutesWarn must be'),
                             ({'branch': 'a b'}, 'branch must be')):
            self.check(gh, options, code=1)
            self.assertIn(why, self.stderr, options)
        self.assertEqual(self.calls(), [])


if __name__ == '__main__':
    unittest.main()
