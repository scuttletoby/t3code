"""Tests for fork-kit/common/hosted_jobs.py: the GitHub-hosted jobs the run caps count (#2438).

  python3 -I -B fork-kit/common/tests/hosted_jobs.test.py
"""
import datetime, json, os, shutil, sys, tempfile, unittest, urllib.parse

COMMON = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, COMMON)
import hosted_jobs  # noqa: E402

REPO = 'example-owner/app'
NOW = datetime.datetime(2026, 12, 22, 12, 0, tzinfo=datetime.timezone.utc)


def iso(minutes_ago):
    return hosted_jobs._iso(NOW - datetime.timedelta(minutes=minutes_ago))


def job(started, group=hosted_jobs.HOSTED_GROUP, status='completed', conclusion='success', attempt=1):
    return {'id': 1, 'status': status, 'conclusion': conclusion, 'runner_group_name': group,
            'started_at': iso(started) if started is not None else None, 'run_attempt': attempt}


class FakeGitHub:
    """The runs list (`created` filter, pages) and each run's jobs (filter=all, pages)."""

    def __init__(self):
        self.runs = {}      # id -> (run row, [jobs])
        self.calls = []
        self.fail = set()   # run ids whose jobs read fails; 'list' fails the runs list

    def add(self, rid, created, jobs, status='completed', conclusion='success', attempt=1):
        self.runs[rid] = ({'id': rid, 'created_at': iso(created), 'status': status, 'conclusion': conclusion,
                           'run_attempt': attempt}, jobs)

    def get(self, path):
        self.calls.append(path)
        base, query = path.split('?', 1)
        q = urllib.parse.parse_qs(query)
        size, page = int(q['per_page'][0]), int(q['page'][0])
        if base == f'repos/{REPO}/actions/runs':
            if 'list' in self.fail:
                raise RuntimeError('gh: HTTP 502')
            since = q['created'][0].removeprefix('>=')
            rows = sorted((r for r, _ in self.runs.values() if r['created_at'] >= since),
                          key=lambda r: r['created_at'], reverse=True)
            return {'total_count': len(rows), 'workflow_runs': rows[(page - 1) * size:page * size]}
        rid = int(base.split('/')[-2])
        if rid in self.fail:
            raise RuntimeError('gh: HTTP 502')
        assert q['filter'] == ['all']
        jobs = self.runs[rid][1]
        return {'total_count': len(jobs), 'jobs': jobs[(page - 1) * size:page * size]}

    def job_reads(self):
        return [c for c in self.calls if '/jobs?' in c]


class Count(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hosted-jobs-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache = os.path.join(self.tmp, hosted_jobs.cache_name(REPO))
        self.gh = FakeGitHub()

    def count(self, now=NOW, ttl=0, page=100):
        return hosted_jobs.count(self.gh.get, REPO, now, self.cache, page=page, ttl=ttl)

    def test_only_started_hosted_jobs_count_also_in_a_run_that_mixes_hosted_and_self_hosted(self):
        self.gh.add(1, 5, [job(4), job(3, group='Default'), job(None, group=None, conclusion='skipped'),
                           job(2, group=None, conclusion='cancelled'),          # cancelled before a runner took it
                           job(2, group=hosted_jobs.HOSTED_GROUP, conclusion='skipped')])
        self.gh.add(2, 30, [job(29), job(28, attempt=1), job(20, attempt=2)])  # a re-run uses runners again
        self.gh.add(3, 50, [job(49, group='Default')] * 4)                      # all self-hosted
        self.gh.add(4, 40, [], conclusion='skipped')                            # skipped: not even read
        self.gh.add(5, 70, [job(69)])                                           # created before the hour
        self.assertEqual(self.count(), (1, 4))
        self.assertFalse(any('/runs/4/' in c or '/runs/5/' in c for c in self.gh.calls))

    def test_finished_runs_are_read_once_and_a_young_count_needs_no_call(self):
        self.gh.add(1, 5, [job(4)])
        self.gh.add(2, 3, [job(2, status='in_progress', conclusion=None)], status='in_progress', conclusion=None)
        self.assertEqual(self.count(), (2, 2))
        self.gh.runs[2] = (dict(self.gh.runs[2][0], status='completed', conclusion='success'),
                           [job(2), job(1)])
        self.gh.calls.clear()
        self.assertEqual(self.count(), (3, 3))
        self.assertEqual(self.gh.job_reads(), [f'repos/{REPO}/actions/runs/2/jobs?filter=all&per_page=100&page=1'])
        self.gh.calls.clear()
        later = NOW + datetime.timedelta(seconds=30)
        self.assertEqual(self.count(now=later, ttl=120), (3, 3))
        self.assertEqual(self.gh.calls, [])
        self.gh.runs[1] = (dict(self.gh.runs[1][0], run_attempt=2), [job(4), job(0, attempt=2)])  # re-run: read again
        self.assertEqual(self.count(now=later), (4, 4))

    def test_complete_even_empty_counts_renew_once_but_failures_never_renew(self):
        def at(seconds):
            return self.count(now=NOW + datetime.timedelta(seconds=seconds), ttl=120)
        self.assertEqual(at(0), (0, 0))
        self.assertEqual(at(119), (0, 0))
        self.assertEqual(at(120), (0, 0))
        self.gh.fail = {'list'}
        self.assertEqual(at(239), (0, 0))
        self.assertEqual(len(self.gh.calls), 2)
        for t in (240, 241):
            with self.assertRaises(hosted_jobs.CountError):
                at(t)

    def test_a_long_run_created_before_the_hour_is_read_until_it_finishes(self):
        self.gh.add(1, 50, [job(30, status='in_progress', conclusion=None)], status='in_progress', conclusion=None)
        self.assertEqual(self.count(), (0, 1))
        self.gh.runs[1][1].append(job(-15, status='in_progress', conclusion=None))
        later = NOW + datetime.timedelta(minutes=20)   # not listed any more
        self.gh.add(2, 1, [job(0)])   # a partial refresh writes the new run while the old one fails
        self.gh.fail = {1}
        with self.assertRaises(hosted_jobs.CountError):
            self.count(now=later)
        self.gh.fail.clear()
        self.assertEqual(self.count(now=later, ttl=120), (1, 3))

    def test_a_failed_read_is_no_count_and_keeps_what_was_read(self):
        self.gh.add(1, 5, [job(4)])
        self.gh.add(2, 6, [job(5)])
        self.gh.fail = {2}
        with self.assertRaises(hosted_jobs.CountError) as e:
            self.count(ttl=120)
        self.assertIn('jobs of run 2', str(e.exception))
        self.assertIsInstance(e.exception.__cause__, RuntimeError)           # the caller's own error, for its checks
        self.gh.fail, self.gh.calls = set(), []
        self.assertEqual(self.count(ttl=120), (2, 2))                        # counted again at once, run 1 not re-read
        self.assertEqual(self.gh.job_reads(), [f'repos/{REPO}/actions/runs/2/jobs?filter=all&per_page=100&page=1'])
        self.gh.fail = {'list'}
        with self.assertRaises(hosted_jobs.CountError):
            self.count()

    def test_missing_broken_old_or_future_cache_is_read_again_never_trusted(self):
        self.gh.add(1, 5, [job(4)])
        young = {'format': 1, 'repo': REPO, 'at': iso(0), 'ten': 0, 'hour': 0, 'runs': {}}
        for content in ('', '{"format": 1, "repo": "', json.dumps(dict(young, format=0)),
                        json.dumps(dict(young, repo='other/repo')), json.dumps(dict(young, at=iso(-5))),
                        json.dumps(dict(young, ten='0')), json.dumps(dict(young, at='soon')),
                        json.dumps(dict(young, ten=None, runs={'1': {'attempt': 1, 'done': True, 'starts': ['x']}}))):
            with self.subTest(content=content[:60]):
                with open(self.cache, 'w') as f:
                    f.write(content)
                self.assertEqual(self.count(ttl=120), (1, 1))
        os.unlink(self.cache)
        self.assertEqual(self.count(), (1, 1))

    def test_a_partial_refresh_never_extends_or_reduces_the_last_complete_count(self):
        def last(minutes):
            return hosted_jobs.last_complete(self.cache, REPO, NOW + datetime.timedelta(minutes=minutes),
                                             datetime.timedelta(minutes=5))
        self.gh.add(1, 2, [job(1)], status='in_progress')
        self.assertEqual(self.count(), (1, 1))
        self.gh.add(2, 1, [job(1)])
        self.gh.fail = {1}
        with self.assertRaises(hosted_jobs.CountError):
            self.count(now=NOW + datetime.timedelta(minutes=3))
        self.assertEqual(last(4), (2, 2, NOW))
        self.assertIsNone(last(5))
        self.assertIsNone(last(-1))
        with open(self.cache, 'w') as f:
            f.write('{"format": 1,')
        self.assertIsNone(last(1))
        with self.assertRaises(hosted_jobs.CountError):
            hosted_jobs.count(lambda _: {'total_count': 1, 'workflow_runs': []}, REPO, NOW, self.cache)
        self.assertIsNone(last(1))

    def test_more_runs_than_its_pages_is_no_count(self):
        for rid in range(1, 12):
            self.gh.add(rid, 5, [job(4)])
        self.assertEqual(self.count(page=2)[1], 11)
        old = hosted_jobs.MAX_RUNS
        hosted_jobs.MAX_RUNS = 10
        self.addCleanup(setattr, hosted_jobs, 'MAX_RUNS', old)
        with self.assertRaises(hosted_jobs.CountError):
            self.count(page=2)


if __name__ == '__main__':
    unittest.main()
