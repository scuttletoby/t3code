"""ci_demand.py: per-day CI hours, runs per workflow, queue wait per runner label and cancelled/failed share, read
with GET-only `gh api` calls. Every case runs the real command against a fake `gh` on PATH that serves recorded
pages (testdata/) and logs each call: no network.
Run: python3 fork-ci/actions/ci-demand/ci_demand.test.py
"""
import contextlib, copy, io, json, os, shutil, subprocess, sys, tempfile, tracemalloc, unittest
from unittest import mock

sys.dont_write_bytecode = True   # leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ci_demand as M   # noqa: E402

R = 'repos/acme/widgets/actions/runs'
DAY1 = f'{R}?created=2026-11-01T00:00:00Z..2026-11-01T23:59:59Z&per_page=100&page=1'
DAY2 = f'{R}?created=2026-11-02T00:00:00Z..2026-11-02T23:59:59Z&per_page=100&page=1'
DAY4 = f'{R}?created=2026-11-04T00:00:00Z..2026-11-04T23:59:59Z&per_page=100&page=1'   # "today" at NOW
J101, J102, J201 = (f'{R}/{n}/jobs?filter=all&per_page=100&page=1' for n in (101, 102, 201))
NOW = 1793793600.0   # 2026-11-04T12:00:00Z
with open(os.path.join(HERE, 'testdata', 'two-days.json')) as f:
    PAGES = json.load(f)['pages']

# The fake gh: answers from $FAKE_GH_ROUTES ({endpoint: [answer, ...]}, the n-th call gets the n-th answer, the
# last one repeats), logs argv to $FAKE_GH_LOG. An answer is {"status", "headers", "body"} or {"raw": stdout}; a
# header set to null is left out. Like the real gh, it writes the body as UTF-8 bytes whatever the locale.
FAKE_GH = r'''
import json, os, sys
log = os.environ['FAKE_GH_LOG']
with open(log, 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\n')
routes = json.load(open(os.environ['FAKE_GH_ROUTES']))
ep = sys.argv[-1]
if ep == 'graphql':   # the query and its variables come on stdin: logged one line per call
    with open(log + '.stdin', 'a') as f:
        f.write(json.dumps(json.loads(sys.stdin.read())) + '\n')
calls = sum(1 for line in open(log) if json.loads(line)[-1] == ep)
answers = routes.get(ep) or [{"status": 404, "body": {"message": "Not Found"}}]
a = answers[min(calls, len(answers)) - 1]
if 'raw' in a:
    sys.stdout.write(a['raw']); sys.stderr.write('connection refused\n'); sys.exit(1)
h = {"X-Ratelimit-Limit": "5000", "X-Ratelimit-Remaining": "4000", "X-Ratelimit-Reset": "1793797200", **a.get('headers', {})}
body = a['body'] if isinstance(a['body'], str) else json.dumps(a['body'], ensure_ascii=False)
head = f"HTTP/2.0 {a['status']} X\r\n" + ''.join(f"{k}: {v}\r\n" for k, v in h.items() if v is not None)
sys.stdout.buffer.write((head + "\r\n" + body).encode('utf-8'))
sys.exit(0 if a['status'] == 200 else 1)
'''


def ok(body, **headers):
    return {'status': 200, 'headers': headers, 'body': body}


class Case(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='ci-demand-')
        self.addCleanup(shutil.rmtree, self.d, True)
        bin_ = os.path.join(self.d, 'bin')
        os.makedirs(bin_)
        with open(os.path.join(bin_, 'gh'), 'w') as f:
            f.write(f'#!{sys.executable}\n{FAKE_GH}')
        os.chmod(os.path.join(bin_, 'gh'), 0o755)
        self.log = os.path.join(self.d, 'gh.log')
        self.routes_file = os.path.join(self.d, 'routes.json')
        self.cache = os.path.join(self.d, 'cache')
        env = {'PATH': bin_ + os.pathsep + os.environ['PATH'], 'FAKE_GH_LOG': self.log,
               'FAKE_GH_ROUTES': self.routes_file}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        self.addCleanup(lambda: [os.environ.pop(k) if v is None else os.environ.__setitem__(k, v) for k, v in old.items()])
        self.slept = []
        for name, val in (('now', lambda: self.clock), ('sleep', self.slept.append)):
            orig = getattr(M, name)
            setattr(M, name, val)
            self.addCleanup(setattr, M, name, orig)
        self.clock = NOW
        self.serve({k: [ok(v)] for k, v in PAGES.items()})

    def serve(self, routes):
        self.routes = routes
        with open(self.routes_file, 'w') as f:
            json.dump(routes, f)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def run_main(self, *args, days=('--since', '2026-11-01', '--until', '2026-11-02'), repo=('--repo', 'acme/widgets')):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = M.main([*repo, *days, '--cache', self.cache, *args])
        self.err = err.getvalue()
        return code, out.getvalue()

    def numbers(self, *args, **kw):
        code, out = self.run_main('--json', *args, **kw)
        return code, json.loads(out) if out else None


class Numbers(Case):
    def test_per_day_numbers(self):
        code, doc = self.numbers()
        self.assertEqual(code, 0, self.err)
        d1, d2, tot = doc['days']['2026-11-01'], doc['days']['2026-11-02'], doc['days']['total']
        # 30m + 5m + 10m (a cancelled job still used its runner) + 60m + 60m (both attempts of run 104)
        self.assertEqual(d1['ci_hours'], 2.75)
        self.assertEqual(d2['ci_hours'], 0.5)
        self.assertEqual(tot['ci_hours'], 3.25)
        self.assertEqual(d1['workflows'], {'ci.yml': 2, 'labels.yml': 1, 'nightly.yml': 1})
        self.assertEqual(tot['runs'], 5)
        self.assertEqual((d1['cancelled_pct'], d1['failed_pct']), (25.0, 25.0))   # of 4 completed runs
        self.assertEqual((d2['cancelled_pct'], d2['failed_pct']), (0.0, 0.0))
        # build waits 60, 30, 600, 120 s: nearest rank p50 60, p90 600; skipped and never-started jobs are left out
        self.assertEqual(d1['queue_wait_s'], {'self-hosted,build': {'n': 4, 'p50': 60.0, 'p90': 600.0, 'max': 600.0},
                                              'ubuntu-latest': {'n': 1, 'p50': 10.0, 'p90': 10.0, 'max': 10.0}})
        self.assertEqual(tot['queue_wait_s']['self-hosted,build']['n'], 5)
        self.assertEqual(tot['queue_wait_s']['self-hosted,build']['max'], 1200.0)
        self.assertEqual(d1['never_started_jobs'], 1)
        self.assertIsNone(doc['incomplete'])
        self.assertIsNone(doc['cache_write_failed'])
        self.assertIsNone(doc['cache_cleanup_failed'])

    def test_text_output(self):
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn('2026-11-01: 2.75 CI hours, 4 runs, cancelled 25.0%, failed 25.0%', out)
        self.assertIn('  wait self-hosted,build: n 4, p50 1m00s, p90 10m00s, max 10m00s', out)
        self.assertIn('total: 3.25 CI hours, 5 runs', out)
        self.assertNotIn('INCOMPLETE', out)

    def test_get_only_and_no_request_for_a_skipped_run(self):
        self.run_main()
        calls = self.calls()
        self.assertTrue(calls)
        for c in calls:
            self.assertEqual(c[:4], ['api', '-X', 'GET', '--include'], c)
            self.assertEqual(len(c), 5, c)   # no -f/-F/--input/--method: nothing can be sent
        self.assertFalse([c for c in calls if '/103/' in c[-1]])   # run 103 was skipped: it ran no job
        self.assertEqual(len(calls), 6)

    def test_percentile_is_nearest_rank(self):
        self.assertEqual(M.pct([5], 90), 5)
        self.assertEqual(M.pct([1, 2, 3, 4], 50), 2)
        self.assertEqual(M.pct(list(range(1, 11)), 90), 9)
        self.assertEqual(M.pct(list(range(1, 11)), 91), 10)

    def test_holds_the_pages_of_one_run_at_a_time(self):
        p, pad = copy.deepcopy(PAGES), 300_000   # text the counting does not use, in every run and every job
        for page in p.values():
            for x in page.get('workflow_runs') or page.get('jobs') or []:
                x['pad'] = 'x' * pad
        self.serve({k: [ok(v)] for k, v in p.items()})
        held, real = [], M.run_jobs

        def run_jobs(*a):   # what is still held when the next run's jobs are asked for
            held.append(tracemalloc.get_traced_memory()[0])
            return real(*a)
        with mock.patch.object(M, 'run_jobs', run_jobs):
            tracemalloc.start()
            self.addCleanup(tracemalloc.stop)
            code, doc = self.numbers()
        self.assertEqual((code, doc['days']['total']['ci_hours'], len(held)), (0, 3.25, 4), self.err)
        self.assertLess(max(held), pad)

    def test_job_still_queued_and_job_in_progress(self):
        p = copy.deepcopy(PAGES)
        p[DAY2]['workflow_runs'][0].update(status='in_progress', conclusion=None)
        j = p[f'{R}/201/jobs?filter=all&per_page=100&page=1']
        j['jobs'][0].update(status='in_progress', completed_at=None)
        j['jobs'].append({**j['jobs'][0], 'status': 'queued', 'runner_name': None, 'started_at': None})
        j['total_count'] = 2
        self.serve({k: [ok(v)] for k, v in p.items()})
        code, doc = self.numbers()
        self.assertEqual(code, 0)
        d2 = doc['days']['2026-11-02']
        self.assertEqual((d2['ci_hours'], d2['still_queued_jobs'], d2['cancelled_pct']), (0.0, 1, None))
        self.assertEqual(d2['queue_wait_s']['self-hosted,build']['n'], 1)   # its wait is known once it started


class Paging(Case):
    def test_http_success_with_a_short_or_repeated_page_cannot_finish(self):
        rows = [dict(PAGES[DAY1]['workflow_runs'][0], id=i) for i in range(201)]
        first = {'total_count': 201, 'workflow_runs': rows[:100]}
        for middle in ([], rows[:100], rows[100:199]):
            shutil.rmtree(self.cache, True)
            self.serve({DAY1: [ok(first)], DAY1[:-1] + '2': [ok(dict(first, workflow_runs=middle))],
                        DAY2: [ok(PAGES[DAY2])], J201: [ok(PAGES[J201])]})
            code, doc = self.numbers()
            self.assertEqual((code, doc['run_list_complete']), (3, False))
            self.assertIn('page 2', doc['incomplete'])
            self.assertEqual(doc['days']['total']['runs'], 1)
            self.assertEqual(self.calls()[-1][-1], J201)
        self.serve({**{k: [ok(v)] for k, v in PAGES.items()}, J102: [ok({'total_count': 2, 'jobs': []})]})
        shutil.rmtree(self.cache)
        code, doc = self.numbers()
        self.assertEqual((code, doc['run_list_complete']), (3, True))
        self.assertIn('jobs page', doc['incomplete'])
        self.assertEqual(doc['days']['total']['runs_without_jobs'], 1)

    def test_only_the_conflicting_cache_is_refetched_for_lists_and_jobs(self):
        cache = M.Api(self.cache, 100, 1)
        rows = [dict(PAGES[DAY1]['workflow_runs'][0], id=i, conclusion='skipped') for i in range(102)]
        rows[-1] = next(r for r in PAGES[DAY1]['workflow_runs'] if r['id'] == 101)
        jobs = [dict(PAGES[J101]['jobs'][0], id=i) for i in range(102)]
        cache.save(DAY1, dict(total_count=101, workflow_runs=rows[:100]))
        cache.save(J101 + '#attempt=1', dict(total_count=101, jobs=jobs[:100]))
        self.serve({DAY1: [ok(dict(total_count=102, workflow_runs=rows[:100]))],
                    DAY1[:-1] + '2': [ok(dict(total_count=102, workflow_runs=rows[100:]))],
                    J101: [ok(dict(total_count=102, jobs=jobs[:100]))],
                    J101[:-1] + '2': [ok(dict(total_count=102, jobs=jobs[100:]))]})
        days = ('--since', '2026-11-01', '--until', '2026-11-01')
        code, doc = self.numbers(days=days)
        self.assertEqual(code, 0, self.err)
        self.assertEqual(doc['days']['total']['runs'], 102)
        self.assertCountEqual([c[-1] for c in self.calls()], self.routes.keys())
        self.assertEqual(self.numbers(days=days)[1]['requests'], 0)

    def test_split_short_and_unsplittable_cap_leave_the_next_day_readable(self):
        for short in (True, False):
            shutil.rmtree(self.cache, True)
            calls = []

            def get(api, key, kind):
                calls.append(key)
                if key in (DAY2, J201):
                    return PAGES[key]
                if key == DAY1 or not short:
                    return PAGES[DAY1]
                return dict(total_count=0, workflow_runs=[])

            with mock.patch.object(M, 'SEARCH_CAP', 3), mock.patch.object(M.Api, 'get', get):
                code, doc = self.numbers()
            self.assertEqual(code, 3)
            self.assertIn('split lists short' if short else 'run search cap', doc['incomplete'])
            self.assertEqual(calls[-2:], [DAY2, J201])

    def test_an_inconsistent_page_at_the_reserve_still_stops_the_reader(self):
        self.routes[J101] = [ok(dict(total_count=1, jobs=[]), **{'X-Ratelimit-Remaining': '900'})]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual(code, 3)
        self.assertIn('inconsistent jobs page 1 for run 101', doc['incomplete'])
        self.assertIn('900 left, reserve 1000', doc['incomplete'])
        self.assertEqual([c[-1] for c in self.calls()], [DAY1, DAY2, J101])

    def test_runs_and_jobs_over_several_pages(self):
        runs = [{'id': 300 + i, 'path': '.github/workflows/ci.yml', 'status': 'completed', 'conclusion': 'success',
                 'run_attempt': 1, 'created_at': '2026-11-01T08:00:00Z'} for i in range(150)]
        job = {'name': 'j', 'labels': ['x'], 'created_at': '2026-11-01T08:00:00Z', 'started_at': '2026-11-01T08:00:00Z',
               'completed_at': '2026-11-01T08:00:36Z', 'status': 'completed', 'conclusion': 'success', 'runner_name': 'r'}
        routes = {DAY1: [ok({'total_count': 150, 'workflow_runs': runs[:100]})],
                  DAY1.replace('&page=1', '&page=2'): [ok({'total_count': 150, 'workflow_runs': runs[100:]})]}
        for r in runs:
            routes[f'{R}/{r["id"]}/jobs?filter=all&per_page=100&page=1'] = [ok({'total_count': 1, 'jobs': [job]})]
        big = f'{R}/300/jobs?filter=all&per_page=100&page='
        routes[big + '1'] = [ok({'total_count': 120, 'jobs': [job] * 100})]
        routes[big + '2'] = [ok({'total_count': 120, 'jobs': [job] * 20})]
        self.serve(routes)
        code, doc = self.numbers('--max-requests', '500', days=('--since', '2026-11-01', '--until', '2026-11-01'))
        self.assertEqual(code, 0, self.err)
        self.assertEqual(doc['days']['2026-11-01']['runs'], 150)
        self.assertEqual(doc['days']['2026-11-01']['queue_wait_s']['x']['n'], 149 + 120)
        self.assertEqual(doc['days']['2026-11-01']['ci_hours'], round((149 + 120) * 36 / 3600, 2))

    def test_a_window_over_the_1000_run_cap_is_split(self):
        first, second = (f'{R}?created=2026-11-01T00:00:00Z..2026-11-01T11:59:59Z&per_page=100&page=1',
                         f'{R}?created=2026-11-01T12:00:00Z..2026-11-01T23:59:59Z&per_page=100&page=1')
        d1 = PAGES[DAY1]['workflow_runs']
        routes = {k: [ok(v)] for k, v in PAGES.items()}
        routes[DAY1] = [ok({'total_count': 4, 'workflow_runs': d1[:3]})]
        routes[first] = [ok({'total_count': 3, 'workflow_runs': [r for r in d1 if r['created_at'] < '2026-11-01T12']})]
        routes[second] = [ok({'total_count': 1, 'workflow_runs': [r for r in d1 if r['created_at'] >= '2026-11-01T12']})]
        self.serve(routes)
        with mock.patch.object(M, 'SEARCH_CAP', 3):
            code, doc = self.numbers()
        self.assertEqual(code, 0, self.err)
        self.assertEqual(doc['days']['2026-11-01']['runs'], 4)
        self.assertIn(first, [c[-1] for c in self.calls()])


class State(Case):
    """Runs again, stops half-way, meets existing, old or empty state."""

    def test_second_run_uses_the_cache_only(self):
        self.assertEqual(self.numbers()[0], 0)
        n = len(self.calls())
        code, doc = self.numbers()
        self.assertEqual((code, len(self.calls()) - n, doc['requests'], doc['cached']), (0, 0, 0, 6))

    def test_a_run_event_reads_that_run_only_and_saves_it_once_it_is_completed(self):
        run = copy.deepcopy(PAGES[DAY2]['workflow_runs'][0])   # run 201, created on day 2, completed
        going = {**run, 'status': 'in_progress', 'conclusion': None}
        self.serve({f'{R}/201': [ok(going), ok(run)], J201: [ok(PAGES[J201])]})
        for done in (False, True):   # the same event again (or a dropped one's next): the run is asked for again
            code, doc = self.numbers(days=('--run', '201', '--run', '201'))
            saved = M.Api(self.cache, 1, 1).cached(f'{R}/201#attempt=1', 'run')
            self.assertEqual((code, doc['runs'], doc['days']['2026-11-02']['runs'], saved == run), (0, [201], 1, done))
        self.numbers(days=('--run', '201'))
        self.assertEqual([c[-1] for c in self.calls()], [f'{R}/201', J201, f'{R}/201', J201, f'{R}/201'],
                         'GET only; the jobs page of the completed run is read from the cache')
        self.assertTrue(all(c[:3] == ['api', '-X', 'GET'] for c in self.calls()))

    def test_unfinished_pages_are_not_cached(self):
        p = copy.deepcopy(PAGES)
        p[DAY2]['workflow_runs'][0].update(status='in_progress', conclusion=None)
        self.serve({k: [ok(v)] for k, v in p.items()})
        self.numbers()
        n = len(self.calls())
        self.numbers()
        again = [c[-1] for c in self.calls()[n:]]
        self.assertEqual(sorted(again), sorted([DAY2, f'{R}/201/jobs?filter=all&per_page=100&page=1']))

    def test_a_rerun_is_fetched_again_once_the_list_page_is_old(self):
        self.numbers()
        p = copy.deepcopy(PAGES)
        p[DAY2]['workflow_runs'][0]['run_attempt'] = 2
        self.serve({k: [ok(v)] for k, v in p.items()})
        n = len(self.calls())
        self.clock = NOW + M.LIST_MAX_AGE + 1
        self.numbers()
        again = sorted(c[-1] for c in self.calls()[n:])
        self.assertEqual(again, sorted([DAY1, DAY2, f'{R}/201/jobs?filter=all&per_page=100&page=1']))

    def test_broken_or_foreign_cache_files_are_fetched_again(self):
        self.numbers()
        files = sorted(os.listdir(self.cache))
        with open(os.path.join(self.cache, files[0]), 'w') as f:
            f.write('{"key": "trunc')                                   # a write cut short by hand
        with open(os.path.join(self.cache, files[1]), 'w') as f:
            json.dump({'key': 'something else', 'body': {}}, f)          # not the page it is named for
        n = len(self.calls())
        code, doc = self.numbers()
        self.assertEqual((code, len(self.calls()) - n), (0, 2))
        self.assertEqual(doc['days']['total']['ci_hours'], 3.25)

    def test_old_part_files_go_and_fresh_ones_stay(self):
        os.makedirs(self.cache)
        old, fresh = os.path.join(self.cache, '.part-1-old'), os.path.join(self.cache, '.part-2-new')
        for p in (old, fresh):
            open(p, 'w').close()
        os.utime(old, (NOW - M.PART_AGE - 5,) * 2)
        os.utime(fresh, (NOW - 10,) * 2)
        self.numbers()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(fresh))

    def test_stop_half_way_then_run_again_finishes_without_asking_twice(self):
        code, doc = self.numbers('--max-requests', '4')
        self.assertEqual(code, 3)
        self.assertIn('--max-requests 4', doc['incomplete'])
        self.assertTrue(doc['run_list_complete'])
        self.assertEqual(doc['days']['total']['runs_without_jobs'], 2)
        first = [c[-1] for c in self.calls()]
        code, doc = self.numbers()
        self.assertEqual(code, 0)
        second = [c[-1] for c in self.calls()[len(first):]]
        self.assertFalse(set(first) & set(second), 'a saved page was asked for again')
        self.assertEqual(doc['days']['total']['ci_hours'], 3.25)

    def test_stop_inside_the_run_list_says_so(self):
        code, out = self.run_main('--max-requests', '1')
        self.assertEqual(code, 3)
        self.assertIn('INCOMPLETE: --max-requests 1 reached, run list not finished', out)
        self.assertIn('run again with the same --cache', out)   # the page it got was saved
        self.assertNotIn('cache not written', out)

    def test_cache_folder_is_private(self):
        self.numbers()
        self.assertEqual(os.stat(self.cache).st_mode & 0o777, 0o700)

    def test_cache_files_damaged_or_in_another_format_are_fetched_again(self):
        self.assertEqual(self.numbers()[0], 0)
        damage = {'date not a number': lambda d: d.update(saved='yesterday'), 'no date': lambda d: d.pop('saved'),
                  'date in the future': lambda d: d.update(saved=NOW + 86400), 'body not an object': lambda d: d.update(body=[]),
                  'date NaN': lambda d: d.update(saved=float('nan')),   # json.load reads NaN, never stale
                  'date -Infinity': lambda d: d.update(saved=float('-inf')),
                  'date a huge integer': lambda d: d.update(saved=10 ** 400),   # float() of it overflows
                  'date a huge negative integer': lambda d: d.update(saved=-10 ** 400),
                  'date before 1970': lambda d: d.update(saved=-1),
                  'older format (none)': lambda d: d.pop('v'), 'older format': lambda d: d.update(v=M.FORMAT - 1),
                  'newer format': lambda d: d.update(v=M.FORMAT + 1)}
        for what, change in damage.items():
            for name in os.listdir(self.cache):
                p = os.path.join(self.cache, name)
                with open(p) as f:
                    doc = json.load(f)
                change(doc)
                with open(p, 'w') as f:
                    json.dump(doc, f)
            code, doc = self.numbers()
            self.assertEqual((code, doc['requests'], doc['cached']), (0, 6, 0), (what, self.err))
            self.assertEqual(doc['days']['total']['ci_hours'], 3.25, what)
        self.assertEqual(self.numbers()[1]['requests'], 0)   # the pages fetched again were saved again

    def test_a_cache_file_nested_too_deep_is_fetched_again(self):
        # json.load raises RecursionError (not ValueError) on deep nesting: a damaged file, not a crash on every run.
        self.assertEqual(self.numbers()[0], 0)
        for name in os.listdir(self.cache):
            with open(os.path.join(self.cache, name), 'w') as f:
                f.write('[' * 100000 + ']' * 100000)
        code, doc = self.numbers()
        self.assertEqual((code, doc['requests'], doc['cached']), (0, 6, 0), self.err)
        self.assertEqual(doc['days']['total']['ci_hours'], 3.25)
        self.assertEqual(self.numbers()[1]['requests'], 0)   # saved again

    def test_saved_pages_with_wrong_types_are_fetched_again(self):
        # Wrong types or a missing field inside the body: checked when read, so a damaged page is fetched again (never
        # counted as zero) and the good pages next to it are still used.
        damage = [  # (what, the list it changes: run-list pages or job pages, change)
            ('run list total_count as text', 'workflow_runs', lambda b: b.update(total_count='2')),
            ('runs not a list', 'workflow_runs', lambda b: b.update(workflow_runs={'id': 1})),
            ('a run not an object', 'workflow_runs', lambda b: b.update(workflow_runs=['x'])),
            ('run id a list', 'workflow_runs', lambda b: [r.update(id=[r['id']]) for r in b['workflow_runs']]),
            ('run without created_at', 'workflow_runs', lambda b: [r.pop('created_at') for r in b['workflow_runs']]),
            ('run created_at a number', 'workflow_runs', lambda b: [r.update(created_at=5) for r in b['workflow_runs']]),
            ('run created_at not a date', 'workflow_runs',
             lambda b: [r.update(created_at='yesterday') for r in b['workflow_runs']]),
            ('run path a number', 'workflow_runs', lambda b: [r.update(path=5) for r in b['workflow_runs']]),
            ('run list body empty', 'workflow_runs', lambda b: b.clear()),
            ('run list without total_count', 'workflow_runs', lambda b: b.pop('total_count')),
            ('run list without its runs', 'workflow_runs', lambda b: b.pop('workflow_runs')),
            ('runs an empty object', 'workflow_runs', lambda b: b.update(workflow_runs={})),
            ('run list total_count true', 'workflow_runs', lambda b: b.update(total_count=True)),
            ('run created_at a week date', 'workflow_runs',
             lambda b: [r.update(created_at='2026-W44-7') for r in b['workflow_runs']]),
            ('run created_at in month 13', 'workflow_runs',
             lambda b: [r.update(created_at='2026-13-01T00:00:00Z') for r in b['workflow_runs']]),
            ('run created_at in the basic format', 'workflow_runs',
             lambda b: [r.update(created_at='20261101T120000Z') for r in b['workflow_runs']]),
            ('jobs total_count as text', 'jobs', lambda b: b.update(total_count='9')),
            ('jobs not a list', 'jobs', lambda b: b.update(jobs='abc')),
            ('a job not an object', 'jobs', lambda b: b.update(jobs=[1])),
            ('job labels a number', 'jobs', lambda b: [j.update(labels=5) for j in b['jobs']]),
            ('job labels hold a number', 'jobs', lambda b: [j.update(labels=[5]) for j in b['jobs']]),
            ('job started_at not a date', 'jobs', lambda b: [j.update(started_at='yesterday') for j in b['jobs']]),
            ('job completed_at a number', 'jobs', lambda b: [j.update(completed_at=5) for j in b['jobs']]),
            ('jobs body empty', 'jobs', lambda b: b.clear()),   # was read as a run with no jobs: 0 CI hours
            ('jobs without total_count', 'jobs', lambda b: b.pop('total_count')),   # was: stop after page 1
            ('jobs without its jobs', 'jobs', lambda b: b.pop('jobs')),
            ('jobs an empty text', 'jobs', lambda b: b.update(jobs='')),
            ('jobs total_count negative', 'jobs', lambda b: b.update(total_count=-1)),
            ('job started_at in the basic format', 'jobs',
             lambda b: [j.update(started_at='20261101T100100Z') for j in b['jobs']]),
            ('run created_at with an offset', 'workflow_runs',   # its day is not its first 10 characters
             lambda b: [r.update(created_at='2026-11-01T12:00:00+05:00') for r in b['workflow_runs']]),
            ('run created_at a day only', 'workflow_runs',
             lambda b: [r.update(created_at='2026-11-01') for r in b['workflow_runs']]),
            ('job started_at with an offset', 'jobs',
             lambda b: [j.update(started_at='2026-11-01T10:01:00+05:00') for j in b['jobs']]),
            ('job completed_at a day only', 'jobs', lambda b: [j.update(completed_at='2026-11-01') for j in b['jobs']]),
            # An item without a field the counting reads (only a hand-edited file): was counted as 0 seconds, a run
            # not completed, or a skipped job as one that never reached a runner.
            ('job without started_at', 'jobs', lambda b: [j.pop('started_at') for j in b['jobs']]),
            ('job without completed_at', 'jobs', lambda b: [j.pop('completed_at') for j in b['jobs']]),
            ('job completed_at empty', 'jobs', lambda b: [j.update(completed_at=None) for j in b['jobs']]),
            ('job without runner_name', 'jobs', lambda b: [j.pop('runner_name') for j in b['jobs']]),
            ('job without status', 'jobs', lambda b: [j.pop('status') for j in b['jobs']]),
            ('job not finished', 'jobs', lambda b: [j.update(status='in_progress', conclusion=None) for j in b['jobs']]),
            ('job without conclusion', 'jobs', lambda b: [j.pop('conclusion') for j in b['jobs']]),
            ('run without status', 'workflow_runs', lambda b: [r.pop('status') for r in b['workflow_runs']]),
            ('run without conclusion', 'workflow_runs', lambda b: [r.pop('conclusion') for r in b['workflow_runs']]),
            # A job that ran with no start (was counted as 0 seconds); a list emptied with its total_count kept (was
            # counted as no runs or no jobs); a job without created_at or labels (its queue wait was dropped or filed
            # under "(none)"). The skipped and never-started jobs in the test data already have null dates.
            ('job started_at empty', 'jobs', lambda b: [j.update(started_at=None) for j in b['jobs']]),
            ('jobs emptied, total_count kept', 'jobs', lambda b: b.update(jobs=[])),
            ('runs emptied, total_count kept', 'workflow_runs', lambda b: b.update(workflow_runs=[])),
            ('job without created_at', 'jobs', lambda b: [j.pop('created_at') for j in b['jobs']]),
            ('job created_at empty', 'jobs', lambda b: [j.update(created_at=None) for j in b['jobs']]),
            ('job without labels', 'jobs', lambda b: [j.pop('labels') for j in b['jobs']]),
        ]
        self.assertEqual(self.numbers()[0], 0)
        for what, kind, change in damage:
            for name in os.listdir(self.cache):
                p = os.path.join(self.cache, name)
                with open(p) as f:
                    doc = json.load(f)
                if kind in doc['body']:
                    change(doc['body'])
                with open(p, 'w') as f:
                    json.dump(doc, f)
            code, doc = self.numbers()
            fetched = 2 if kind == 'workflow_runs' else 4   # two run-list pages, four job pages
            self.assertEqual((code, doc['requests'], doc['cached']), (0, fetched, 6 - fetched), (what, self.err))
            self.assertEqual(doc['days']['total']['ci_hours'], 3.25, what)
            self.assertEqual(self.numbers()[1]['requests'], 0, what)   # the pages fetched again were saved again

    def test_a_page_the_read_back_would_refuse_is_never_saved(self):
        # One rule for saving and reading back: an answer that would be refused when read is not written, so a run again
        # asks for it once (counted live, like an unfinished page) and never rewrites the cache with it.
        def no_start(p):
            p[J101]['jobs'][0]['started_at'] = None   # completed, reached a runner, no start: 0 seconds if saved

        def no_created(p):
            p[J201]['jobs'][0]['created_at'] = None

        def run_no_conclusion(p):
            p[DAY2]['workflow_runs'][0].pop('conclusion')

        for what, ep, change in (('runner job without start', J101, no_start),
                                 ('job without created_at', J201, no_created),
                                 ('run without conclusion', DAY2, run_no_conclusion)):
            shutil.rmtree(self.cache, True)
            p = copy.deepcopy(PAGES)
            change(p)
            self.serve({k: [ok(v)] for k, v in p.items()})
            for n in range(3):
                before = len(self.calls())
                code, doc = self.numbers()
                asked = [c[-1] for c in self.calls()[before:]]
                self.assertEqual(code, 0, (what, self.err))
                if n:
                    self.assertEqual(asked, [ep], what)   # the other pages are read from the cache
                self.assertNotIn(ep, self.saved_keys(), what)

    def test_a_skipped_job_or_one_that_never_reached_a_runner_stays_cached_without_dates(self):
        # As GitHub sends them: null dates. Neither counts toward CI hours or waits, so a good page is not refused (a
        # refused page would be asked for on every run). A skipped job counts nowhere whatever its runner says.
        for what, change in (('skipped, runner named', dict(conclusion='skipped', runner_name='runner-1')),
                             ('skipped, runner empty', dict(conclusion='skipped', runner_name='')),
                             ('cancelled in the queue', dict(conclusion='cancelled', runner_name=None))):
            shutil.rmtree(self.cache, True)
            p = copy.deepcopy(PAGES)
            p[J201]['jobs'].append({**p[J201]['jobs'][0], 'name': 'extra', 'started_at': None, 'completed_at': None,
                                    **change})
            p[J201]['total_count'] = 2
            self.serve({k: [ok(v)] for k, v in p.items()})
            code, doc = self.numbers()
            self.assertEqual((code, doc['days']['total']['ci_hours']), (0, 3.25), (what, self.err))
            self.assertIn(J201, self.saved_keys(), what)
            code, doc = self.numbers()
            self.assertEqual((code, doc['requests'], doc['cached'], doc['days']['total']['ci_hours']), (0, 0, 6, 3.25),
                             what)

    def saved_keys(self):
        keys = []
        for name in os.listdir(self.cache) if os.path.isdir(self.cache) else []:
            if not name.startswith('.part-'):
                with open(os.path.join(self.cache, name)) as f:
                    keys.append(json.load(f)['key'].split('#')[0])
        return keys

    def test_read_only_cache_folder_with_an_old_part_file_goes_on(self):
        # The start-up clean-up cannot remove an old .part- file: reported on its own line, not an exit; a page it then
        # cannot save is the failed cache write (reported once).
        self.assertEqual(self.numbers()[0], 0)
        old = os.path.join(self.cache, '.part-1-old')
        open(old, 'w').close()
        os.utime(old, (NOW - M.PART_AGE - 5,) * 2)
        saved = sorted(os.listdir(self.cache))
        os.chmod(self.cache, 0o500)
        self.addCleanup(os.chmod, self.cache, 0o700)
        try:
            open(os.path.join(self.cache, 'probe'), 'w').close()
            self.skipTest('this user can write to a read-only folder (root)')
        except PermissionError:
            pass
        code, doc = self.numbers()
        self.assertEqual((code, doc['requests'], doc['cached']), (0, 0, 6), self.err)
        self.assertIsNone(doc['cache_write_failed'])   # nothing had to be saved
        self.assertIn('Permission denied', doc['cache_cleanup_failed'])   # in --json too, not only on stderr
        self.assertEqual(self.err.count('old .part- file not removed'), 1, self.err)
        self.assertIn('Permission denied', self.err)
        self.assertNotIn('cache not written', self.err)
        self.assertEqual(doc['days']['total']['ci_hours'], 3.25)
        p = copy.deepcopy(PAGES)   # a page it has to fetch and cannot save: still one report, and it goes on
        p[DAY2]['workflow_runs'][0]['run_attempt'] = 2
        self.serve({k: [ok(v)] for k, v in p.items()})
        self.clock = NOW + M.LIST_MAX_AGE + 1
        code, doc = self.numbers()
        self.assertEqual((code, doc['requests']), (0, 3), self.err)
        self.assertIn('Permission denied', doc['cache_write_failed'])
        self.assertEqual(self.err.count('cache not written'), 1, self.err)
        self.assertEqual(sorted(os.listdir(self.cache)), saved)   # the good pages are all still there

    def test_an_old_part_entry_that_cannot_go_does_not_stop_saving(self):
        # A directory named like a .part- file: the clean-up cannot unlink it, but saving works, so the cache is
        # not reported as unwritten and a stop still says to run again.
        os.makedirs(os.path.join(self.cache, '.part-9-dir'))
        os.utime(os.path.join(self.cache, '.part-9-dir'), (NOW - M.PART_AGE - 5,) * 2)
        code, doc = self.numbers('--max-requests', '4')
        self.assertEqual(code, 3)
        self.assertIsNone(doc['cache_write_failed'], self.err)
        self.assertTrue(doc['cache_cleanup_failed'], self.err)
        self.assertEqual(self.err.count('old .part- file not removed'), 1, self.err)
        self.assertNotIn('cache not written', self.err)
        code, out = self.run_main('--max-requests', '1')
        self.assertIn('run again with the same --cache', out)
        code, doc = self.numbers()   # 4 + 1 pages saved by the two stopped runs: one page left of 6
        self.assertEqual((code, doc['requests'], doc['days']['total']['ci_hours']), (0, 1, 3.25), self.err)
        self.assertTrue(doc['cache_cleanup_failed'], self.err)   # still there: said again on every run
        os.rmdir(os.path.join(self.cache, '.part-9-dir'))
        code, doc = self.numbers()   # gone: nothing to report any more
        self.assertEqual((code, doc['cache_cleanup_failed']), (0, None), self.err)

    def test_an_old_part_file_another_run_removed_first_is_ignored(self):
        os.makedirs(self.cache)
        old = os.path.join(self.cache, '.part-1-old')
        open(old, 'w').close()
        os.utime(old, (NOW - M.PART_AGE - 5,) * 2)
        real = os.unlink

        def raced(path, *a, **kw):   # the other run's unlink lands first
            real(path, *a, **kw)
            raise FileNotFoundError(2, 'No such file or directory', path)

        with mock.patch.object(M.os, 'unlink', raced):
            code, doc = self.numbers()
        self.assertEqual((code, doc['cache_write_failed'], self.err), (0, None, ''))
        self.assertFalse(os.path.exists(old))

    def test_a_write_that_fails_half_way_leaves_no_page_and_goes_on(self):
        real = json.dump

        def half(obj, f, **kw):   # the disk fills up in the middle of a page
            f.write(json.dumps(obj)[:40])
            raise OSError(28, 'No space left on device')

        with mock.patch.object(M.json, 'dump', half):
            code, doc = self.numbers()
        self.assertIs(json.dump, real)
        self.assertEqual(code, 0, self.err)
        self.assertEqual(doc['days']['total']['ci_hours'], 3.25)
        self.assertEqual(self.err.count('cache not written'), 1, self.err)
        self.assertEqual(os.listdir(self.cache), [])   # no half page under its final name, no .part- left
        self.assertEqual(self.numbers()[1]['requests'], 6)

    def test_a_cache_that_cannot_be_written_shows_in_the_result(self):
        # A read-only folder or a full disk: nothing is saved, so "run again with the same --cache" would fetch the
        # same pages again (and a range over --max-requests would never finish). The result says so, --json too.
        def read_only(src, dst):
            raise OSError(30, 'Read-only file system')

        with mock.patch.object(M.os, 'replace', read_only):
            code, doc = self.numbers()
            self.assertEqual(code, 0, self.err)
            self.assertIn('Read-only file system', doc['cache_write_failed'])
            self.assertIsNone(doc['incomplete'])
            code, doc = self.numbers('--max-requests', '4')
            self.assertEqual(code, 3)
            self.assertIn('Read-only file system', doc['cache_write_failed'])
            code, out = self.run_main('--max-requests', '4')
        self.assertEqual(code, 3)
        head = out.splitlines()[0]
        self.assertIn('INCOMPLETE: --max-requests 4 reached', head)
        self.assertIn('cache not written (', head)
        self.assertNotIn('run again with the same --cache', head)
        self.assertIn('fix --cache first', head)
        self.assertEqual(os.listdir(self.cache), [])

    def test_a_write_killed_half_way_leaves_only_a_part_file(self):
        class Killed(BaseException):   # the process dies: nothing in the tool gets to clean up
            pass

        def half(obj, f, **kw):
            f.write(json.dumps(obj)[:40])
            f.flush()
            raise Killed

        with mock.patch.object(M.json, 'dump', half), self.assertRaises(Killed):
            self.numbers()
        left = os.listdir(self.cache)
        self.assertEqual(len(left), 1)
        self.assertTrue(left[0].startswith('.part-'), left)   # never under the name a later run reads
        code, doc = self.numbers()
        self.assertEqual((code, doc['requests'], doc['days']['total']['ci_hours']), (0, 6, 3.25))

    def test_run_list_of_today_or_the_last_hour_is_not_cached(self):
        run = {'id': 401, 'path': '.github/workflows/ci.yml', 'status': 'completed', 'conclusion': 'skipped',
               'run_attempt': 1, 'created_at': '2026-11-04T01:00:00Z'}
        self.serve({DAY4: [ok({'total_count': 1, 'workflow_runs': [run]})]})
        today = ('--since', '2026-11-04', '--until', '2026-11-04')
        for clock, cached in ((NOW, False), (NOW, False),                       # today, all runs completed
                              (NOW + 12.5 * 3600, False), (NOW + 12.5 * 3600, False),   # ended 30 min ago
                              (NOW + 13.5 * 3600, False), (NOW + 13.5 * 3600, True)):   # ended over an hour ago
            self.clock = clock
            code, doc = self.numbers(days=today)
            self.assertEqual((code, doc['cached'] == 1), (0, cached), clock)

    def test_jobs_page_with_an_unfinished_job_is_not_cached(self):
        p = copy.deepcopy(PAGES)
        p[J201]['jobs'][0].update(status='in_progress', conclusion=None, completed_at=None)   # the run says completed
        self.serve({k: [ok(v)] for k, v in p.items()})
        self.numbers()
        n = len(self.calls())
        self.numbers()
        self.assertEqual([c[-1] for c in self.calls()[n:]], [J201])

    def test_existing_cache_folder_is_made_private(self):
        os.makedirs(self.cache)
        os.chmod(self.cache, 0o755)
        self.assertEqual(self.numbers()[0], 0, self.err)
        self.assertEqual(os.stat(self.cache).st_mode & 0o777, 0o700)

    def test_cache_folder_that_cannot_be_made_private_is_refused(self):
        # FAT, WSL /mnt/c, some network mounts: chmod "works" but the mode stays open to others.
        os.makedirs(self.cache)
        os.chmod(self.cache, 0o755)
        with mock.patch.object(M.os, 'chmod', lambda path, mode: None):
            code, doc = self.numbers()
        self.assertEqual((code, doc, self.calls()), (2, None, []))
        self.assertIn('cannot be made private (0700)', self.err)

    def test_cache_folder_of_another_user_is_refused(self):
        os.makedirs(self.cache)
        other = os.stat(self.cache).st_uid + 1
        with mock.patch.object(os, 'getuid', lambda: other):
            code, doc = self.numbers()
        self.assertEqual((code, doc, self.calls()), (2, None, []))
        self.assertIn('belongs to another user', self.err)

    def test_os_without_user_ids_runs(self):
        # Windows: no os.getuid and no owner or mode bits; the tool must not crash before its first request.
        real = os.getuid
        del os.getuid
        try:
            code, doc = self.numbers()
            self.assertFalse(hasattr(os, 'getuid'))
        finally:
            os.getuid = real
        self.assertEqual(code, 0, self.err)
        self.assertEqual(doc['days']['total']['ci_hours'], 3.25)

    def test_empty_range_and_new_cache_folder(self):
        self.serve({k: [ok({'total_count': 0, 'workflow_runs': []})] for k in (DAY1, DAY2)})
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn(': 2 requests, 0 cached pages', out)
        self.assertTrue(os.path.isdir(self.cache))
        code, doc = self.numbers()
        self.assertEqual((code, doc['days'], doc['requests'], doc['cached']), (0, {}, 0, 2))   # empty and total 0: saved


class Answers(Case):
    def test_an_answer_of_the_wrong_shape_is_an_api_error_and_not_saved(self):
        # The same check as a saved page: an answer that would crash the counting stops with exit 2 instead.
        for ep, body in ((DAY1, []), (DAY1, {'total_count': 'many', 'workflow_runs': []}),
                         (DAY1, {'total_count': 1, 'workflow_runs': [{'id': 9, 'created_at': 5}]}),
                         (DAY1, {'total_count': 1, 'workflow_runs': [{'id': 9, 'created_at': '2026-W44-7'}]}),
                         (DAY1, {}), (DAY1, {'workflow_runs': []}), (DAY1, {'total_count': 0}),
                         (DAY1, {'total_count': 0, 'jobs': []}),   # a jobs answer where runs were asked for
                         (J101, {'total_count': 2}), (J101, {'jobs': []})):
            self.serve({**{k: [ok(v)] for k, v in PAGES.items()}, ep: [ok(body)]})
            code, doc = self.numbers()
            self.assertEqual((code, doc), (2, None), body)
            self.assertIn(f'{ep}: unexpected answer', self.err)
            self.assertEqual(len(self.err.splitlines()), 1, self.err)
            for name in os.listdir(self.cache):   # the bad answer was not saved
                with open(os.path.join(self.cache, name)) as f:
                    self.assertFalse(json.load(f)['key'].startswith(ep), body)

    def test_an_answer_nested_too_deep_is_an_api_error(self):
        self.routes[DAY1] = [ok('[' * 100000 + ']' * 100000)]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual((code, doc), (2, None))
        self.assertIn(f'{DAY1}: not JSON', self.err)
        self.assertEqual(len(self.err.splitlines()), 1, self.err)


class RateLimit(Case):
    def test_429_waits_retry_after_and_goes_on(self):
        self.routes[DAY1] = [{'status': 429, 'headers': {'Retry-After': '7'}, 'body': {'message': 'slow down'}},
                             ok(PAGES[DAY1])]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual((code, self.slept), (0, [7]))
        self.assertEqual(doc['days']['total']['ci_hours'], 3.25)

    def test_reserve_without_a_limit_header_is_1000(self):
        self.routes[DAY2] = [ok(PAGES[DAY2], **{'X-Ratelimit-Limit': None, 'X-Ratelimit-Remaining': '900'})]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual(code, 3, self.err)
        self.assertIn('900 left, reserve 1000', doc['incomplete'])

    def test_secondary_limit_without_retry_after_waits_a_minute(self):
        self.routes[DAY1] = [{'status': 403, 'body': {'message': 'You have exceeded a secondary rate limit'}},
                             ok(PAGES[DAY1])]
        self.serve(self.routes)
        self.assertEqual(self.numbers()[0], 0)
        self.assertEqual(self.slept, [60])

    def test_exhausted_limit_with_a_far_reset_stops_incomplete(self):
        self.routes[DAY2] = [{'status': 403, 'headers': {'X-Ratelimit-Remaining': '0',
                                                         'X-Ratelimit-Reset': str(int(NOW) + 1800)},
                              'body': {'message': 'API rate limit exceeded'}}]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual((code, self.slept), (3, []))
        self.assertIn('rate limited (403)', doc['incomplete'])
        self.assertFalse(doc['run_list_complete'])

    def test_exhausted_limit_with_a_near_reset_waits(self):
        self.routes[DAY2] = [{'status': 403, 'headers': {'X-Ratelimit-Remaining': '0',
                                                         'X-Ratelimit-Reset': str(int(NOW) + 30)},
                              'body': {'message': 'API rate limit exceeded'}}, ok(PAGES[DAY2])]
        self.serve(self.routes)
        self.assertEqual(self.numbers()[0], 0)
        self.assertEqual(self.slept, [31])

    def test_reserve_stops_before_the_limit_runs_out(self):
        self.routes[DAY2] = [ok(PAGES[DAY2], **{'X-Ratelimit-Remaining': '900'})]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual(code, 3)
        self.assertIn('900 left, reserve 1000', doc['incomplete'])
        self.assertEqual(len(self.calls()), 2)   # the page that said so is used, no request after it
        self.assertEqual(doc['days']['2026-11-02']['runs'], 1)
        self.assertEqual(self.numbers('--reserve', '100')[0], 0)

    def test_reserve_reached_on_a_jobs_page_stops_there(self):
        self.routes[J101] = [ok(PAGES[J101], **{'X-Ratelimit-Remaining': '900'})]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual(code, 3)
        self.assertIn('900 left, reserve 1000', doc['incomplete'])
        self.assertEqual([c[-1] for c in self.calls()], [DAY1, DAY2, J101])   # no request after it
        self.assertEqual(doc['days']['total']['runs_without_jobs'], 4)   # 101 too: its run was not finished
        n = len(self.calls())
        self.assertEqual(self.numbers('--reserve', '100')[0], 0)
        self.assertNotIn(J101, [c[-1] for c in self.calls()[n:]])   # the page that said stop was saved

    def test_share_of_a_window_waits_for_a_near_reset_and_stops_before_a_far_one(self):
        # A token shared with others (#2625): at most --max-share of the limit per window, read from the answers.
        small = {'X-Ratelimit-Limit': '20', 'X-Ratelimit-Reset': str(int(NOW) + 3600)}   # 10%: 2 requests
        self.serve({k: [ok(v, **small)] for k, v in PAGES.items()})
        code, doc = self.numbers()
        self.assertEqual((code, self.slept, len(self.calls())), (3, [], 2), self.err)
        self.assertIn('2 sent in this window, share 10% of 20', doc['incomplete'])
        # The window resets in 30 s: it waits, and the next window's answers go on to the end.
        shutil.rmtree(self.cache)
        near = {**small, 'X-Ratelimit-Reset': str(int(NOW) + 30)}
        self.serve({k: [ok(v, **(near if k in (DAY1, DAY2) else {}))] for k, v in PAGES.items()})
        code, doc = self.numbers()
        self.assertEqual((code, self.slept), (0, [31]), self.err)
        self.assertEqual(doc['days']['total']['runs_without_jobs'], 0)

    def test_one_share_file_caps_every_process_of_a_run_together(self):
        # #2724: several processes of one run (and the caller's own export) count in one file, so the run as a whole
        # sends at most --max-share of a window; a file of an older window counts from 0, a damaged one as full.
        share_file = os.path.join(self.d, 'share.json')
        small = {'X-Ratelimit-Limit': '40', 'X-Ratelimit-Reset': str(int(NOW) + 3600)}   # 10%: 4 requests
        self.serve({k: [ok(v, **small)] for k, v in PAGES.items()})
        code, doc = self.numbers('--share-file', share_file)
        self.assertEqual((code, len(self.calls())), (3, 4), self.err)
        shutil.rmtree(self.cache)   # a second process of the same run: the window's share is already spent
        code, doc = self.numbers('--share-file', share_file)
        self.assertEqual((code, len(self.calls())), (3, 5), self.err)
        self.assertIn('5 sent in this window, share 10% of 40', doc['incomplete'])
        for old, calls in (({'v': 1, 'window': int(NOW) - 60, 'spent': 99}, 4), ('{"v": 1, "wind', 1)):
            with open(share_file, 'w') as f:
                f.write(old if isinstance(old, str) else json.dumps(old))
            shutil.rmtree(self.cache)
            os.unlink(self.log)
            code, doc = self.numbers('--share-file', share_file)
            self.assertEqual((code, len(self.calls())), (3, calls), (old, self.err))

    def test_default_reserve_follows_the_limit_so_a_workflow_token_works(self):
        token = {'X-Ratelimit-Limit': '1000', 'X-Ratelimit-Remaining': '990'}   # GITHUB_TOKEN: 1000 an hour
        self.serve({k: [ok(v, **token)] for k, v in PAGES.items()})
        self.assertEqual(self.numbers()[0], 0, self.err)
        shutil.rmtree(self.cache)
        self.routes = {k: [ok(v, **token)] for k, v in PAGES.items()}
        self.routes[DAY2] = [ok(PAGES[DAY2], **{**token, 'X-Ratelimit-Remaining': '150'})]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual(code, 3)
        self.assertIn('150 left, reserve 200', doc['incomplete'])

    def test_server_error_is_retried_and_a_dead_network_fails(self):
        self.routes[DAY1] = [{'status': 502, 'body': 'bad gateway'}, ok(PAGES[DAY1])]
        self.serve(self.routes)
        self.assertEqual(self.numbers()[0], 0)
        self.assertEqual(self.slept, [2])
        shutil.rmtree(self.cache)
        self.serve({DAY1: [{'raw': ''}]})
        code, _ = self.numbers()
        self.assertEqual(code, 2)
        self.assertIn('connection refused', self.err)
        self.assertEqual(len([c for c in self.calls() if c[-1] == DAY1]), 2 + M.RETRIES + 1)

    def test_persistent_5xx_on_one_run_jobs_skips_it_and_finishes_the_rest(self):
        j104 = f'{R}/104/jobs?filter=all&per_page=100&page=1'
        self.routes[J102] = [{'status': 502, 'body': {'message': 'Server Error'}}]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual(code, 3, self.err)
        self.assertTrue(doc['run_list_complete'])
        self.assertIn('1 run failed with a server error', doc['incomplete'])
        self.assertIn('102', doc['incomplete'])
        self.assertIn('HTTP 502', doc['incomplete'])
        self.assertEqual(doc['days']['2026-11-01']['runs_without_jobs'], 1)
        self.assertEqual(doc['days']['2026-11-02']['runs_without_jobs'], 0)
        self.assertEqual(doc['days']['2026-11-02']['ci_hours'], 0.5)   # runs after 102 were still fetched
        self.assertIn(j104, [c[-1] for c in self.calls()])
        self.assertIn(J201, [c[-1] for c in self.calls()])
        # Rerunning while 102 is still 502 reuses the cached runs and still exits 3 with the same numbers.
        before = len(self.calls())
        code2, doc2 = self.numbers()
        self.assertEqual(code2, 3, self.err)
        self.assertEqual([c[-1] for c in self.calls()[before:]], [J102] * (M.RETRIES + 1))
        self.assertEqual(doc2['days'], doc['days'])
        # Once 102 recovers, a rerun fetches only 102 and exits 0.
        self.routes[J102] = [ok(PAGES[J102])]
        self.serve(self.routes)
        before = len(self.calls())
        code3, doc3 = self.numbers()
        self.assertEqual((code3, doc3['incomplete'], doc3['days']['total']['runs_without_jobs']), (0, None, 0))
        self.assertEqual([c[-1] for c in self.calls()[before:]], [J102])
        self.assertEqual(doc3['days']['total']['ci_hours'], 3.25)

    def test_consecutive_5xx_outage_on_jobs_aborts_even_with_cached_runs_between(self):
        j104 = f'{R}/104/jobs?filter=all&per_page=100&page=1'
        # Pre-cache J102 (and day lists) so only J101, J104, J201 are fetched live; a cache hit on J102 must not reset
        # the consecutive-error count during a real outage.
        self.serve({**{k: [ok(v)] for k, v in PAGES.items()},
                    J102: [ok(PAGES[J102], **{'X-Ratelimit-Remaining': '900'})]})
        self.assertEqual(self.numbers()[0], 3)   # caches DAY1, DAY2, J101, J102; let us remove J101 from cache
        for name in os.listdir(self.cache):
            p = os.path.join(self.cache, name)
            with open(p) as f:
                if json.load(f)['key'].startswith(J101):
                    os.unlink(p)
        err502 = [{'status': 502, 'body': {'message': 'Server Error'}}]
        self.serve({**{k: [ok(v)] for k, v in PAGES.items()}, J101: err502, j104: err502, J201: err502})
        code, doc = self.numbers()
        self.assertEqual((code, doc), (2, None))
        self.assertIn('HTTP 502', self.err)

    def test_too_many_5xx_runs_in_one_call_abort_even_when_not_consecutive(self):
        j104 = f'{R}/104/jobs?filter=all&per_page=100&page=1'
        err502 = [{'status': 502, 'body': {'message': 'Server Error'}}]
        self.serve({**self.routes, J101: err502, j104: err502})
        self.assertEqual(self.numbers('--max-skipped-runs', '2')[0], 3, self.err)   # both skipped
        code, doc = self.numbers('--max-skipped-runs', '1')   # two failures, not in a row: the cap, not the streak
        self.assertEqual((code, doc), (2, None))
        self.assertIn('more than --max-skipped-runs 1 runs failed', self.err)
        self.assertEqual(self.run_main('--max-skipped-runs', '-1')[0], 2)

    def test_all_jobs_5xx_on_single_run_range_fails_with_api_error(self):
        self.routes[J201] = [{'status': 502, 'body': {'message': 'Server Error'}}]
        self.serve(self.routes)
        code, doc = self.numbers(days=('--since', '2026-11-02', '--until', '2026-11-02'))
        self.assertEqual((code, doc), (2, None))
        self.assertIn('HTTP 502', self.err)

    def test_5xx_then_budget_stop_reports_both_reasons(self):
        self.routes[J101] = [{'status': 502, 'body': {'message': 'Server Error'}}]
        self.routes[J102] = [ok(PAGES[J102], **{'X-Ratelimit-Remaining': '900'})]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual(code, 3, self.err)
        self.assertIn('900 left, reserve 1000', doc['incomplete'])
        self.assertIn('1 run failed with a server error', doc['incomplete'])
        self.assertNotIn(J201, [c[-1] for c in self.calls()])

    def test_5xx_below_rate_limit_reserve_stops_without_extra_retries(self):
        self.routes[J101] = [{'status': 502, 'headers': {'X-Ratelimit-Remaining': '900'},
                              'body': {'message': 'Server Error'}}]
        self.serve(self.routes)
        code, doc = self.numbers()
        self.assertEqual(code, 3, self.err)
        self.assertIn('900 left, reserve 1000', doc['incomplete'])
        self.assertEqual([c[-1] for c in self.calls()], [DAY1, DAY2, J101])   # stopped after 1st 502, no retries

    def test_not_found_or_no_access_fails_without_retry(self):
        self.serve({})
        code, doc = self.numbers()
        self.assertEqual((code, doc), (2, None))
        self.assertIn('HTTP 404', self.err)
        self.assertEqual(len(self.calls()), 1)


class Arguments(Case):
    def test_config_file_names_the_repo(self):
        cfg = os.path.join(self.d, 'fleet.json')
        with open(cfg, 'w') as f:
            json.dump({'ciDemand': {'repo': 'acme/widgets'}, 'other': 1}, f)
        self.assertEqual(self.numbers(repo=('--config', cfg))[0], 0)
        with open(cfg, 'w') as f:
            json.dump({'repo': 'acme/widgets'}, f)   # a top-level repo is some other tool's
        self.assertEqual(self.numbers(repo=('--config', cfg))[0], 2)
        self.assertIn('no ciDemand.repo', self.err)

    def test_config_of_the_wrong_shape_is_refused_by_name(self):
        cfg = os.path.join(self.d, 'project.json')
        for text in ('[]', '"x"', '5', 'true', '{"ciDemand": [1]}', '{"ciDemand": "x"}', '{"ciDemand": {"repo": 5}}',
                     '{"ciDemand": {"repo": ["a/b"]}}', '[' * 100000 + ']' * 100000):
            with open(cfg, 'w') as f:
                f.write(text)
            code, doc = self.numbers(repo=('--config', cfg))
            self.assertEqual((code, doc), (2, None), text[:40])
            self.assertEqual(len(self.err.splitlines()), 1, self.err)
            self.assertIn(f'ci-demand: {cfg}: ', self.err, text[:40])
        self.assertEqual(self.calls(), [])

    def test_config_with_a_utf8_bom_is_read(self):
        cfg = os.path.join(self.d, 'project.json')   # some Windows editors save UTF-8 with a byte-order mark
        with open(cfg, 'w', encoding='utf-8-sig') as f:
            json.dump({'ciDemand': {'repo': 'acme/widgets'}}, f)
        code, doc = self.numbers(repo=('--config', cfg))
        self.assertEqual(code, 0, self.err)
        self.assertEqual(doc['repo'], 'acme/widgets')

    def test_a_locale_that_is_not_utf8_reads_names_and_config_as_utf8(self):
        # The script itself, in the C locale with UTF-8 mode off (ASCII): gh output and the config file are UTF-8
        # whatever the locale (a Windows code page, an old server), so non-ASCII names survive and nothing is refused.
        env = {**os.environ, 'LC_ALL': 'C', 'PYTHONCOERCECLOCALE': '0', 'PYTHONUTF8': '0'}
        probe = subprocess.run([sys.executable, '-I', '-X', 'utf8=0', '-c', 'import locale; print(locale.getencoding())'],
                               env=env, capture_output=True, text=True, check=True).stdout.strip()
        if probe.lower().replace('-', '') in ('utf8', 'utf8mb4'):
            self.skipTest(f'the C locale is UTF-8 here ({probe})')
        p = copy.deepcopy(PAGES)
        p[DAY2]['workflow_runs'][0]['path'] = '.github/workflows/bäck-énd.yml'
        self.serve({k: [ok(v)] for k, v in p.items()})
        cfg = os.path.join(self.d, 'project.json')
        with open(cfg, 'w', encoding='utf-8') as f:
            json.dump({'owner': 'Zoë Ångström', 'ciDemand': {'repo': 'acme/widgets'}}, f, ensure_ascii=False)
        r = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8=0', os.path.join(HERE, 'ci_demand.py'),
                            '--config', cfg, '--since', '2026-11-01', '--until', '2026-11-02', '--cache', self.cache,
                            '--json'], env=env, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr.decode('utf-8', 'replace'))
        doc = json.loads(r.stdout)
        self.assertEqual(doc['days']['2026-11-02']['workflows'], {'bäck-énd.yml': 1})

    def test_days_means_full_utc_days_before_today(self):
        self.routes[DAY1.replace('11-01T', '11-03T')] = [ok({'total_count': 0, 'workflow_runs': []})]
        self.serve(self.routes)
        code, doc = self.numbers(days=('--days', '3'))
        self.assertEqual((code, doc['since'], doc['until']), (0, '2026-11-01', '2026-11-03'))

    def test_bad_arguments(self):
        for repo, days in ((('--repo', 'acme'), ('--days', '1')),
                           (('--repo', 'a/b;rm'), ('--days', '1')),
                           ((), ('--days', '1')),
                           (('--repo', 'a/b'), ('--days', '0')),
                           (('--repo', 'a/b'), ('--days', '1', '--since', '2026-11-01')),
                           (('--repo', 'a/b'), ('--since', '2026-11-02', '--until', '2026-11-01')),
                           (('--repo', 'a/b'), ('--since', '2026-11-02')),
                           (('--repo', 'a/b'), ('--run', '12x')),
                           (('--repo', 'a/b'), ('--run', '12', '--days', '1'))):
            self.assertEqual(self.run_main(repo=repo, days=days)[0], 2, (repo, days))
        self.assertEqual(self.calls(), [])


# --jobs batch (#2625 S5): the jobs of many runs per GraphQL query, as check runs.
GQL = {'X-Ratelimit-Resource': 'graphql', 'X-Ratelimit-Remaining': '4900', 'X-Ratelimit-Reset': str(int(NOW) + 1800)}


def check_run(cid, conclusion, started, completed, status='COMPLETED'):
    return {'databaseId': cid, 'status': status, 'conclusion': conclusion, 'startedAt': started,
            'completedAt': completed}


def node(rid, *runs, attempt=1, total=None):
    return {'databaseId': rid, 'runAttempt': attempt,
            'checkSuite': {'checkRuns': {'totalCount': len(runs) if total is None else total, 'nodes': list(runs)}}}


def gql(*nodes, cost=1, **headers):
    return ok({'data': {'rateLimit': {'cost': cost}, 'nodes': list(nodes)}}, **{**GQL, **headers})


# The same jobs as the REST pages of testdata/two-days.json, as GraphQL sends them: a cancelled job has a start, also
# when it only waited.
NODES = {
    101: node(101, check_run(1, 'SUCCESS', '2026-11-01T10:01:00Z', '2026-11-01T10:31:00Z'),
              check_run(2, 'SUCCESS', '2026-11-01T10:00:10Z', '2026-11-01T10:05:10Z'),
              check_run(3, 'SKIPPED', None, None)),
    102: node(102, check_run(4, 'CANCELLED', '2026-11-01T11:10:00Z', '2026-11-01T11:20:00Z'),
              check_run(5, 'CANCELLED', '2026-11-01T11:00:00Z', '2026-11-01T11:20:00Z')),   # it never got a runner
    201: node(201, check_run(6, 'SUCCESS', '2026-11-02T09:20:00Z', '2026-11-02T09:50:00Z')),
}
J104 = f'{R}/104/jobs?filter=all&per_page=100&page=1'


def with_node_ids(pages):
    p = copy.deepcopy(pages)
    for k, v in p.items():
        for r in v.get('workflow_runs', []):
            r['node_id'] = f'WFR_{r["id"]}'
    return p


class Batch(Case):
    """--jobs batch: one GraphQL query for many runs; re-runs and odd runs still read their REST jobs page."""

    def setUp(self):
        super().setUp()
        self.pages = with_node_ids(PAGES)
        self.serve({**{k: [ok(v)] for k, v in self.pages.items()}, 'graphql': [gql(*NODES.values())]})

    def queries(self):
        path = self.log + '.stdin'
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f]

    def test_one_query_reads_the_jobs_of_many_runs_with_the_same_hours(self):
        rest = self.numbers()[1]['days']
        shutil.rmtree(self.cache)
        os.unlink(self.log)
        code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual(code, 0, self.err)
        for day, r in rest.items():
            self.assertEqual([doc['days'][day][k] for k in ('ci_hours', 'never_started_jobs')],
                             [r[k] for k in ('ci_hours', 'never_started_jobs')], day)
        # Run 102 has cancelled jobs: only REST says which of them had a runner.
        self.assertEqual(sorted(c[-1] for c in self.calls()), sorted([DAY1, DAY2, J102, J104, 'graphql']))
        self.assertEqual([q['variables'] for q in self.queries()], [{'ids': ['WFR_101', 'WFR_102', 'WFR_201']}])
        query = self.queries()[0]['query']
        self.assertTrue(query.startswith('query(') and 'mutation' not in query)
        self.assertEqual(self.calls()[[c[-1] for c in self.calls()].index('graphql')],
                         ['api', '--include', '--input', '-', 'graphql'])
        d1, d2 = doc['days']['2026-11-01'], doc['days']['2026-11-02']
        self.assertEqual((d1['ci_hours'], d2['ci_hours'], doc['days']['total']['ci_hours']), (2.75, 0.5, 3.25))
        # Queue wait only from 102 and the re-run 104, read through REST; the check runs that started have none.
        self.assertEqual(d1['queue_wait_s'], {'self-hosted,build': {'n': 3, 'p50': 120.0, 'p90': 600.0, 'max': 600.0}})
        self.assertEqual((d1['jobs_without_queue_time'], d2['jobs_without_queue_time']), (2, 1))
        self.assertEqual((d1['never_started_jobs'], d1['runs_without_jobs'], doc['jobs']), (1, 0, 'batch'))
        code, out = self.run_main('--jobs', 'batch')
        self.assertIn('  queue wait not known for 2 jobs (read in batches)', out)

    def test_a_saved_batch_page_with_a_cancelled_job_is_unknown_until_rest_reads_it(self):
        # Pages an older version saved, when a start still meant "it ran": 102 would count 20 minutes of waiting.
        self.numbers('--jobs', 'batch')
        for name in os.listdir(self.cache):
            with open(os.path.join(self.cache, name)) as f:
                if '/jobs?' in json.load(f)['key']:
                    os.unlink(os.path.join(self.cache, name))
        api = M.Api(self.cache, 1, 1)
        for rid in (102, 201):
            runs = NODES[rid]['checkSuite']['checkRuns']['nodes']
            api.save(M.batch_key('acme/widgets', rid), {'total_count': len(runs), 'jobs': [
                {'id': c['databaseId'], 'run_attempt': 1, 'status': 'completed', 'conclusion': c['conclusion'].lower(),
                 'started_at': c['startedAt'], 'completed_at': c['completedAt']} for c in runs]})
        self.serve({**self.routes, 'graphql': [gql(NODES[101], NODES[102])]})
        code, out = self.run_main('--jobs', 'batch', '--max-requests', '0')
        self.assertEqual(code, 3)
        self.assertIn('2026-11-01: unknown CI hours, 4 runs', out)   # nothing of the day is known: not 0 hours
        self.assertIn('3 runs without jobs (INCOMPLETE)', out)
        # The query and one REST read, then it stops; the next run reads only what is left.
        code, doc = self.numbers('--jobs', 'batch', '--max-requests', '2')
        self.assertEqual((code, doc['days']['2026-11-01']['runs_without_jobs']), (3, 1), self.err)
        code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual((code, doc['days']['total']['ci_hours'], doc['requests']), (0, 3.25, 1), self.err)

    def test_runs_again_from_the_cache_without_a_request(self):
        self.assertEqual(self.numbers('--jobs', 'batch')[0], 0, self.err)
        n = len(self.calls())
        code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual((code, len(self.calls()) - n, doc['days']['total']['ci_hours']), (0, 0, 3.25))

    def test_a_busy_day_takes_one_query_per_batch_well_inside_the_cap(self):
        runs = [{'id': 1000 + i, 'node_id': f'WFR_{1000 + i}', 'path': '.github/workflows/ci.yml',
                 'status': 'completed', 'conclusion': 'success', 'run_attempt': 1,
                 'created_at': '2026-11-01T10:00:00Z'} for i in range(120)]
        nodes = [node(r['id'], check_run(r['id'], 'SUCCESS', '2026-11-01T10:00:00Z', '2026-11-01T10:06:00Z'))
                 for r in runs]
        day = DAY1.replace('&page=1', '')
        self.serve({f'{day}&page=1': [ok({'total_count': 120, 'workflow_runs': runs[:100]})],
                    f'{day}&page=2': [ok({'total_count': 120, 'workflow_runs': runs[100:]})],
                    'graphql': [gql(*nodes[:50]), gql(*nodes[50:100]), gql(*nodes[100:])]})
        code, doc = self.numbers('--jobs', 'batch', '--max-requests', '6', days=('--since', '2026-11-01',
                                                                                  '--until', '2026-11-01'))
        self.assertEqual((code, doc['requests']), (0, 5), self.err)   # 2 list pages, 3 queries: not 120 jobs pages
        self.assertEqual((doc['days']['total']['ci_hours'], doc['days']['total']['runs_without_jobs']), (12.0, 0))
        self.assertEqual([len(q['variables']['ids']) for q in self.queries()], [50, 50, 20])

    def test_stops_half_way_says_so_and_goes_on_without_asking_twice(self):
        with mock.patch.object(M, 'BATCH', 2):
            self.serve({**self.routes, 'graphql': [gql(NODES[101], NODES[102]), gql(NODES[201])]})
            code, doc = self.numbers('--jobs', 'batch', '--max-requests', '3')
            self.assertEqual(code, 3)
            self.assertIn('--max-requests 3 reached', doc['incomplete'])
            self.assertIn('acme/widgets INCOMPLETE (exit 3): --max-requests 3 reached; 3 runs without jobs', self.err)
            self.assertEqual(doc['days']['2026-11-01']['runs_without_jobs'], 2)   # 102, 104: REST comes after
            self.serve({**self.routes, 'graphql': [gql(NODES[102], NODES[201])]})
            n = len(self.queries())
            code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual((code, doc['days']['total']['ci_hours']), (0, 3.25), self.err)
        self.assertEqual([q['variables']['ids'] for q in self.queries()[n:]], [['WFR_102', 'WFR_201']])

    def test_a_rerun_an_unknown_run_and_a_big_run_are_read_through_rest(self):
        big = node(201, *[check_run(i, 'SUCCESS', '2026-11-02T09:20:00Z', '2026-11-02T09:21:00Z')
                          for i in range(100)], total=150)
        self.serve({**self.routes, 'graphql': [gql(node(101, attempt=2), None, big)]})
        code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual(code, 0, self.err)
        self.assertEqual(sorted(c[-1] for c in self.calls() if c[-1] != 'graphql'),
                         sorted([DAY1, DAY2, J101, J102, J104, J201]))
        self.assertEqual(doc['days']['total']['ci_hours'], 3.25)
        self.assertEqual(doc['days']['total']['jobs_without_queue_time'], 0)

    def test_a_saved_rest_page_is_kept_so_its_queue_times_stay(self):
        self.numbers()   # --jobs rest saved every jobs page (an old cache, before the switch to batch)
        code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual((code, self.queries(), doc['requests']), (0, [], 0), self.err)
        self.assertEqual(doc['days']['2026-11-01']['jobs_without_queue_time'], 0)

    def test_a_run_without_node_id_is_read_through_rest(self):
        self.pages[DAY2]['workflow_runs'][0].pop('node_id')
        self.serve({**{k: [ok(v)] for k, v in self.pages.items()}, 'graphql': [gql(NODES[101], NODES[102])]})
        code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual((code, doc['days']['total']['ci_hours']), (0, 3.25), self.err)
        self.assertEqual([q['variables']['ids'] for q in self.queries()], [['WFR_101', 'WFR_102']])
        self.assertIn(J201, [c[-1] for c in self.calls()])

    def test_an_unfinished_run_is_not_saved_and_is_asked_again(self):
        going = node(201, check_run(6, None, '2026-11-02T09:20:00Z', None, status='IN_PROGRESS'))
        self.pages[DAY2]['workflow_runs'][0].update(status='in_progress', conclusion=None)
        self.serve({**{k: [ok(v)] for k, v in self.pages.items()},
                    'graphql': [gql(NODES[101], NODES[102], going), gql(going)]})
        self.assertEqual(self.numbers('--jobs', 'batch')[0], 0, self.err)
        self.numbers('--jobs', 'batch')
        self.assertEqual([q['variables']['ids'] for q in self.queries()], [['WFR_101', 'WFR_102', 'WFR_201'],
                                                                           ['WFR_201']])

    def test_a_job_github_never_finishes_is_closed_a_day_after_its_run_in_both_reads(self):
        # #3305: a job still queued, and one in progress although it has its result and end, on completed runs.
        ends = {'status': 'queued', 'conclusion': None, 'completed_at': None}
        for r in self.pages[DAY1]['workflow_runs'] + self.pages[DAY2]['workflow_runs']:
            r['updated_at'] = '2026-11-03T12:00:00Z'   # 24 hours before NOW: not yet over the limit
        self.pages[J102]['jobs'][1].update(ends, started_at='2026-11-01T11:00:00Z')
        self.pages[J201]['jobs'][0]['status'] = 'in_progress'
        nodes = [NODES[101], node(102, check_run(
            4, 'FAILURE', '2026-11-01T11:10:00Z', '2026-11-01T11:20:00Z'), check_run(
            5, None, '2026-11-01T11:00:00Z', None, status='QUEUED')), node(201, check_run(
                6, 'SUCCESS', '2026-11-02T09:20:00Z', '2026-11-02T09:50:00Z', status='IN_PROGRESS'))]
        self.serve({**{k: [ok(v)] for k, v in self.pages.items()},
                    'graphql': [gql(*nodes), gql(nodes[1])] * 2})
        count = lambda doc: [doc['days']['total'][k] for k in (
            'ci_hours', 'jobs_result_unknown', 'still_queued_jobs', 'never_started_jobs', 'runs_without_jobs')]
        for mode, asked in (('rest', J102), ('batch', 'graphql')):
            with self.subTest(mode):
                shutil.rmtree(self.cache, True)
                if os.path.exists(self.log):
                    os.unlink(self.log)
                self.clock = NOW
                code, doc = self.numbers('--jobs', mode)
                self.assertEqual((code, count(doc)[:2], count(doc)[3:]), (0, [3.25, 0], [0, 0]), self.err)
                self.clock = NOW + 1   # only the young unsettled run is asked for again, and now closed
                n = len(self.calls())
                code, doc = self.numbers('--jobs', mode)
                self.assertEqual((code, count(doc)), (0, [3.25, 1, 0, 0, 0]), self.err)
                self.assertEqual([c[-1] for c in self.calls()[n:]], [asked])
                code, doc = self.numbers('--jobs', mode)
                self.assertEqual((code, count(doc), doc['requests']), (0, [3.25, 1, 0, 0, 0], 0), self.err)
        self.assertIn('never finished (result unknown): 1', self.run_main()[1])

    def test_a_re_run_still_going_is_not_closed_by_the_age_of_the_attempt_before_it(self):
        run = {'id': 7, 'run_attempt': 1, 'status': 'completed', 'updated_at': '2026-11-01T00:00:00Z'}
        jobs = [{'id': a, 'run_attempt': a, 'status': 'queued'} for a in (1, 2)]
        self.assertEqual([j['status'] for j in M.close_jobs({'jobs': jobs}, run)['jobs']], ['result_unknown', 'queued'])

    def test_graphql_points_count_in_a_share_of_their_own(self):
        share_file = os.path.join(self.d, 'share.json')
        self.serve({**self.routes, 'graphql': [gql(*NODES.values(), cost=7)]})
        self.assertEqual(self.numbers('--jobs', 'batch', '--share-file', share_file)[0], 0, self.err)
        with open(share_file) as f:
            core = json.load(f)
        with open(share_file + '.graphql') as f:
            graphql = json.load(f)
        self.assertEqual((core['spent'], graphql), (4, {'v': 1, 'window': int(NOW) + 1800, 'spent': 7}))

    def test_graphql_share_reached_waits_for_its_reset(self):
        self.serve({**self.routes, 'graphql': [gql(*NODES.values(), cost=500)]})   # 10% of 5000
        code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual((code, self.slept), (3, []), self.err)   # the reset is 1800 s away: over --max-wait
        self.assertIn('graphql rate limit: 500 sent in this window, share 10% of 5000', doc['incomplete'])

    def test_a_used_up_graphql_limit_waits_for_its_reset_and_goes_on(self):
        limited = ok({'errors': [{'type': 'RATE_LIMITED', 'message': 'API rate limit exceeded'}]},
                     **{**GQL, 'X-Ratelimit-Remaining': '0', 'X-Ratelimit-Reset': str(int(NOW) + 60)})
        self.serve({**self.routes, 'graphql': [limited, gql(*NODES.values())]})
        code, doc = self.numbers('--jobs', 'batch')
        self.assertEqual((code, self.slept, doc['days']['total']['ci_hours']), (0, [61], 3.25), self.err)

    def test_a_broken_answer_stops_with_exit_2(self):
        for bad in (ok({'errors': [{'type': 'FORBIDDEN'}]}, **GQL), gql(NODES[101]),
                    gql(NODES[101], NODES[102], node(999)),
                    gql(NODES[101], NODES[102], node(201, {'databaseId': 'x'}))):
            shutil.rmtree(self.cache, True)
            self.serve({**self.routes, 'graphql': [bad]})
            self.assertEqual(self.numbers('--jobs', 'batch')[0], 2, bad)

    def test_config_names_the_way_and_the_argument_wins(self):
        cfg = os.path.join(self.d, 'project.json')
        for jobs, args, queried in (('batch', (), True), ('batch', ('--jobs', 'rest'), False), ('rest', (), False)):
            with open(cfg, 'w') as f:
                json.dump({'ciDemand': {'repo': 'acme/widgets', 'jobs': jobs}}, f)
            shutil.rmtree(self.cache, True)
            n = len(self.queries())
            self.assertEqual(self.numbers(*args, repo=('--config', cfg))[0], 0, self.err)
            self.assertEqual(len(self.queries()) > n, queried, (jobs, args))
        with open(cfg, 'w') as f:
            json.dump({'ciDemand': {'repo': 'acme/widgets', 'jobs': 'fast'}}, f)
        self.assertEqual(self.numbers(repo=('--config', cfg))[0], 2)
        self.assertIn('ciDemand.jobs must be one of rest, batch', self.err)

    def test_rest_mode_also_says_a_stop_on_stderr(self):
        code, doc = self.numbers('--max-requests', '1')
        self.assertEqual(code, 3)
        self.assertIn('INCOMPLETE (exit 3): --max-requests 1 reached', self.err)


if __name__ == '__main__':
    unittest.main()
