"""Tests for the common measurement ledger, outbox drainer, bounded sysstat/snapshot samplers,
Gardener measurement-ledger check, and rescued-data dry-run importer.

  python3 -I -B fork-kit/gardener/tests/ledger.test.py
"""
import concurrent.futures
import datetime as dt
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMMON = os.path.join(os.path.dirname(KIT), 'common')
HEAVY_LIB = os.path.join(os.path.dirname(KIT), 'heavy', 'lib')
sys.path.insert(0, os.path.join(KIT, 'lib'))
sys.path.insert(0, COMMON)

import measurement  # noqa: E402
from gardener import cli, ledger, ledger_collect  # noqa: E402


def _epoch(iso_str):
    return int(dt.datetime.fromisoformat(iso_str.replace('Z', '+00:00')).timestamp())


class CIHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = ledger.database(self.root / 'ledger')
        self.addCleanup(self.db.close)
        sys.path.insert(0, str(Path(KIT).parents[1] / 'fork-ci/actions/ci-demand'))
        import history
        self.module = history
        self.history = history.History(ledger, self.db)
        self.repo = 'acme/widgets'
        self.history.begin(self.repo)
        self.api = history.demand
        self.enterContext(mock.patch.object(self.api, 'now', return_value=_epoch('2026-11-05T12:00:00Z')))
        self.prefix = self.history.prefix
        self.cache = str(self.root / 'cache')

    def day(self, day, page=1):
        date = f'2026-11-{day:02d}'
        return f'{self.prefix}?created={date}T00:00:00Z..{date}T23:59:59Z&per_page=100&page={page}'

    def run_row(self, rid, day, **more):
        return dict({'id': rid, 'status': 'completed', 'run_attempt': 1, 'conclusion': 'skipped',
                     'head_sha': 'a' * 40, 'created_at': f'2026-11-{day:02d}T00:00:00Z'}, **more)

    def report(self, day=5):
        card = self.module.scorecard
        source = card.Source(self.cache)
        source.history = self.history
        end = card.day_start(dt.date(2026, 11, day))
        runs, missing, _, _ = card.read_ci(source, {'repo': self.repo}, end)
        self.history.publish(source.intervals, [(r, []) for r in runs.values()], [], source.bad)
        return missing, runs

    def test_two_missing_pages_are_one_repeated_gap_and_repair_survives_a_stop(self):
        first = [self.run_row(i, 1) for i in range(369)]
        second = [self.run_row(i + 400, 2) for i in range(752)]
        cache = self.api.Api(self.cache, 100, 1)
        routes = {}
        for day, rows in [(1, first), (2, second)]:
            for i in range(0, len(rows), 100):
                key = self.day(day, i // 100 + 1)
                body = dict(total_count=len(rows), workflow_runs=rows[i:i + 100])
                routes[key] = body
                if key not in (self.day(1), self.day(2, 8)):
                    cache.save(key, body)
        self.assertEqual(self.history.seed(self.cache), 0)
        shutil.rmtree(self.cache)
        self.assertEqual([self.report(d)[0] for d in (3, 4)], [152, 152])
        self.assertEqual(self.db.execute("SELECT sum(missing) FROM ci_day").fetchone()[0], 152)
        routes.update({self.day(d): dict(total_count=0, workflow_runs=[]) for d in (3, 4)})
        calls = []

        def fetch(api, key, kind):
            calls.append(key)
            if len(calls) == 4:
                raise self.api.Budget('rate limited')
            return routes[key]

        args = ['--cache', self.cache, '--repo', self.repo, '--days', '2']
        with mock.patch.object(self.api.Api, 'get', fetch), mock.patch('sys.stdout'), mock.patch('sys.stderr'):
            self.assertEqual(self.api.main(args, self.history), 3)
            self.assertEqual(self.report()[0], 52)
            self.assertEqual(self.api.main(args, self.history), 0)
            self.assertEqual(self.report()[0], 0)
            self.assertEqual(self.api.main(args, self.history), 0)
        self.assertEqual(calls, [self.day(3), self.day(4), self.day(1), self.day(2, 8), self.day(2, 8)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM ci_transition WHERE status='complete'").fetchone()[0], 4)
        self.assertFalse(self.db.execute('SELECT * FROM gaps').fetchall())

    def test_limit_during_a_mixed_age_retry_keeps_old_coverage_open_until_verified(self):
        rows = [self.run_row(i, 4) for i in range(102)]
        first, last = self.day(4), self.day(4, 2)
        self.history.keep(first, dict(total_count=101, workflow_runs=rows[:100]), self.api.now())
        self.history.keep(last, dict(total_count=101, workflow_runs=rows[100:101]), 1)
        self.report()
        calls = []

        def get(api, key, kind):
            calls.append(key)
            if len(calls) == 2:
                raise self.api.Budget('request cap')
            return dict(total_count=102, workflow_runs=rows[:100] if key == first else rows[100:])

        args = ['--repo', self.repo, '--cache', self.cache, '--days', '1']
        with mock.patch.object(self.api.Api, 'get', get), mock.patch('sys.stdout'), mock.patch('sys.stderr'):
            self.assertEqual(self.api.main(args, self.history), 3)
            self.report()
            self.assertEqual(self.db.execute("SELECT status FROM ci_day").fetchone(), ('open',))
            self.assertEqual(self.api.main(args, self.history), 0)
            self.report()
            self.assertEqual(self.db.execute("SELECT status FROM ci_day").fetchone(), ('complete',))
            self.assertEqual(calls, [last, first, last, first])

    def test_batch_fallback_skips_bad_runs_even_after_restart_and_repairs_them(self):
        rows = [self.run_row(i, 4, node_id=str(i), conclusion='success') for i in (1, 2, 3)]
        calls = []
        bad = True

        def get(api, key, kind):
            if kind == 'workflow_runs':
                return dict(total_count=3, workflow_runs=rows)
            rid = int(key.split('/')[-2])
            calls.append(rid)
            if bad and rid == 1:
                return dict(total_count=1, jobs=[dict(id=1, status='queued')])
            return dict(total_count=int(bad and rid == 2), jobs=[])

        args = ['--repo', self.repo, '--cache', self.cache, '--days', '1', '--jobs', 'batch']
        with mock.patch.object(self.api.Api, 'get', get), mock.patch.object(
                self.api.Api, 'graphql', side_effect=lambda q, v: {'nodes': [None] * len(v['ids'])}), \
                mock.patch('sys.stdout'), mock.patch('sys.stderr', new_callable=io.StringIO) as err:
            for _ in range(2):
                self.history = self.module.History(ledger, self.db)
                self.assertEqual(self.api.main(args, self.history), 3)
                runs = self.report()[1]
                self.assertEqual([runs[str(i)]['no_jobs'] for i in (1, 2, 3)], [True, True, False])
                self.assertIn('unsettled jobs for completed run 1', err.getvalue())
                self.assertIn('inconsistent jobs page 1 for run 2', err.getvalue())
            self.assertEqual(calls, [1, 2, 3, 1, 2])
            bad = False
            self.assertEqual(self.api.main(args, self.history), 0)
            self.report()
            self.assertEqual(self.db.execute("SELECT status FROM ci_day").fetchone(), ('complete',))

    def test_a_gap_left_for_a_job_github_never_finishes_clears_once_and_is_counted(self):
        # #3305. The state a version without the limit left: an old open day, its run in ci_gap and no jobs page.
        row = self.run_row(1, 1, node_id='1', conclusion='failure', updated_at='2026-11-01T00:05:00Z')
        self.history.keep(self.day(1), dict(total_count=1, workflow_runs=[row]), 1)
        self.history.gap(1, 'unsettled jobs for completed run 1')
        for day in (2, 3, 4):
            self.history.keep(self.day(day), dict(total_count=0, workflow_runs=[]), 1)
        self.assertTrue(self.report()[1]['1']['no_jobs'])
        job = dict(id=1, run_attempt=1, status='completed', conclusion='failure', labels=[], runner_name='r',
                   created_at='2026-11-01T00:00:00Z', started_at='2026-11-01T00:01:00Z',
                   completed_at='2026-11-01T00:03:00Z')
        stuck = dict(job, id=2, status='queued', conclusion=None, runner_name=None, completed_at=None)
        calls = []

        def get(api, key, kind):
            calls.append(kind)
            if kind == 'jobs':
                return dict(total_count=2, jobs=[job, stuck])
            return dict(total_count=int(key == self.day(1)), workflow_runs=[row][:int(key == self.day(1))])

        for args in (['--jobs', 'batch'], ['--jobs', 'rest']):   # the second pass reads the saved page
            with mock.patch.object(self.api.Api, 'get', get), mock.patch('sys.stdout'), mock.patch('sys.stderr'):
                self.assertEqual(self.api.main(['--repo', self.repo, '--cache', self.cache, '--days', '4', *args],
                                               self.history), 0)
            run = self.report()[1]['1']
            self.assertEqual((run['no_jobs'], run['unknown'], run['minutes']), (False, 1, 2))
        self.assertEqual((calls.count('jobs'), self.history.read_gaps()), (1, {}))
        self.assertEqual(self.db.execute('SELECT DISTINCT status FROM ci_day').fetchall(), [('complete',)])
        stats = self.module.unpack(self.db.execute(
            "SELECT stats FROM hour WHERE kind='day' ORDER BY hour").fetchone()[0])
        self.assertEqual((stats['jobs'], stats['unknownResult'], stats['incomplete']), (1, 1, 0))

    def test_current_jobs_precede_rotating_repairs_and_old_receipts_cannot_close_a_bad_day(self):
        self.history.begin(self.repo, dt.date(2026, 11, 1), dt.date(2026, 11, 4))
        for day in range(1, 4):
            self.history.keep(self.day(day), dict(total_count=0, workflow_runs=[]), 1)
        calls = []

        def get(api, key, kind):
            calls.append(key)
            if kind == 'jobs':
                return dict(total_count=0, jobs=[])
            if key == self.day(5):
                return dict(total_count=1, workflow_runs=[self.run_row(5, 5, conclusion='success')])
            return dict(total_count=int(key in (self.day(1), self.day(2), self.day(3))), workflow_runs=[])

        args = ['--repo', self.repo, '--cache', self.cache, '--days', '1']
        self.api.now.return_value += 86400
        with mock.patch.object(self.api.Api, 'get', get), mock.patch('sys.stdout'), mock.patch('sys.stderr'):
            self.assertEqual(self.api.main(args, self.history), 3)
            self.assertEqual(calls, [self.day(5), self.prefix + '/5/jobs?filter=all&per_page=100&page=1',
                                     self.day(1), self.day(2), self.day(3)])
            self.report(6)
            self.assertEqual(self.db.execute("SELECT count(*) FROM ci_day WHERE status='open'").fetchone(), (4,))
            self.history = self.module.History(ledger, self.db)
            self.api.now.return_value += 86400
            self.assertEqual(self.api.main(args, self.history), 3)
            self.assertEqual(calls[5:], [self.day(6), self.day(4), self.day(1), self.day(2)])

    def test_unfinished_neighbour_late_attempt_and_private_delivery(self):
        rows = [self.run_row(1, 4), self.run_row(2, 4, status='queued', conclusion=None)]
        job = dict(id=5, run_attempt=1, status='completed', conclusion='cancelled', labels=['pool'],
                   created_at='2026-11-04T00:00:00Z', started_at=None, completed_at='2026-11-04T00:00:10Z',
                   runner_name=None, steps=['PRIVATE OUTPUT'])
        args = ['--repo', self.repo, '--cache', self.cache, '--days', '1']

        def fetch(api, key, kind):
            if kind == 'workflow_runs':
                return dict(total_count=2, workflow_runs=rows)
            if kind == 'run':
                return rows[-1]
            return dict(total_count=len(jobs), jobs=jobs)

        jobs = []
        with mock.patch.object(self.api.Api, 'get', fetch), mock.patch('sys.stdout'), mock.patch('sys.stderr'):
            self.assertEqual(self.api.main(args, self.history), 3)
            self.assertEqual(len(self.report()[1]), 2)
            rows[-1].update(status='completed', conclusion='cancelled')
            jobs.append(job)
            self.assertEqual(self.api.main(args, self.history), 0)
            self.assertFalse(self.report()[1]['2']['no_jobs'])
            rows[-1].update(run_attempt=2, conclusion='success')
            jobs.append(dict(job, id=6, run_attempt=2, runner_name='PRIVATE NAME', started_at='2026-11-04T00:00:03Z',
                             conclusion='success'))
            self.assertEqual(self.api.main([*args[:-2], '--run', '2'], self.history), 0)
        run = self.report()[1]['2']
        self.assertEqual((run['attempts'], len(run['jobs'])), (2, 2))
        day = '2026-11-04'
        self.history.publish({day: {'missing': 0, 'holes': 0}}, [(run, ['1']), (self.report()[1]['1'], [])],
                             [{'change': '1', 'milestones': dict(merged='a', released='b', verified='c')}], 0)
        self.assertEqual(self.db.execute('SELECT merged,verified FROM ci_delivery').fetchone(), ('a', 'c'))
        stats = self.module.unpack(self.db.execute("SELECT stats FROM hour WHERE kind='day'").fetchone()[0])
        self.assertEqual((stats['neverStarted'], stats['retries'], stats['waitedS'][1]), (1, 1, 3))
        self.assertNotIn('PRIVATE', str(list(self.history.pages())))

    def test_an_old_batch_page_with_a_cancelled_job_reopens_its_day_until_rest_reads_it(self):
        # An older version saved the page and counted the job's hour of waiting as running.
        job = dict(id=9, run_attempt=1, status='completed', conclusion='cancelled',
                   started_at='2026-11-01T00:00:00Z', completed_at='2026-11-01T01:00:00Z')
        page = dict(total_count=1, jobs=[job])
        cache = self.api.Api(self.cache, 1, 1)
        cache.save(self.api.batch_key(self.repo, 42), page)
        self.assertEqual(self.history.seed(self.cache), 0)   # an old page is no damaged one
        shutil.rmtree(self.cache)
        row = self.run_row(42, 1, conclusion='cancelled', node_id='WFR_42')
        for day in range(1, 5):
            self.history.keep(self.day(day), dict(total_count=int(day == 1), workflow_runs=[row][:day == 1]), 1)
        self.history.keep(self.api.batch_key(self.repo, 42), page, 1)
        stats = lambda: self.module.unpack(self.db.execute(
            "SELECT stats FROM hour WHERE kind='day' ORDER BY hour").fetchone()[0])
        status = lambda: self.db.execute('SELECT status FROM ci_day ORDER BY day').fetchone()[0]
        ledger.replace_hour(self.db, self.repo, 'ci', _epoch('2026-11-01T00:00:00Z'), 'day',
                            dict(rows=2, runs=1, jobs=1, seconds=[1, 3600, 3600, 3600, {}]), 1)
        self.report()
        self.assertEqual((status(), stats()['incomplete'], stats()['unknownRunTime'], stats().get('seconds')),
                         ('open', 1, 1, None))
        rest = dict(job, runner_name=None, labels=['pool'], created_at='2026-11-01T00:00:00Z')
        calls = []

        def get(api, key, kind):
            calls.append(kind)
            return dict(total_count=1, jobs=[rest]) if kind == 'jobs' else dict(
                total_count=int(key == self.day(1)), workflow_runs=[row][:key == self.day(1)])
        node = dict(databaseId=42, runAttempt=1, checkSuite=dict(checkRuns=dict(totalCount=1, nodes=[dict(
            databaseId=9, status='COMPLETED', conclusion='CANCELLED', startedAt=job['started_at'],
            completedAt=job['completed_at'])])))
        args = ['--repo', self.repo, '--cache', self.cache, '--days', '1', '--jobs', 'batch']
        with mock.patch.object(self.api.Api, 'get', get), mock.patch('sys.stdout'), \
                mock.patch.object(self.api.Api, 'graphql', return_value=dict(nodes=[node])):
            self.assertEqual(self.api.main(args, self.history), 0)
        self.report()
        self.assertEqual((status(), stats()['incomplete'], stats().get('seconds'), stats()['neverStarted']),
                         ('complete', 0, None, 1))
        self.assertEqual(calls.count('jobs'), 1)

    def test_batch_detail_repair_uses_the_shared_budget_once_and_survives_cache_expiry(self):
        config = self.root / 'config.json'
        config.write_text(json.dumps({'ciDemand': {'repo': self.repo, 'scorecard': {'project': 'widgets'}}}))
        row = self.run_row(42, 4, conclusion='success')
        batch = dict(id=9, run_attempt=1, status='completed', conclusion='success',
                     started_at='2026-11-04T00:01:00Z', completed_at='2026-11-04T00:02:00Z')
        self.history.keep(self.day(4), dict(total_count=1, workflow_runs=[row]), self.api.now())
        self.history.keep(self.api.batch_key(self.repo, 42), dict(total_count=1, jobs=[batch]), self.api.now())
        self.report()
        rest = dict(batch, runner_name='runner', labels=['pool'], created_at='2026-11-04T00:00:00Z')
        args = ['--lib', os.path.join(KIT, 'lib'), '--ledger', str(self.root / 'ledger'), 'enrich',
                '--config', str(config), '--cache', self.cache, '--share-file', str(self.root / 'share')]
        response = ('HTTP/2 200 OK\r\nX-RateLimit-Limit: 5000\r\nX-RateLimit-Reset: 1793890000\r\n\r\n'
                    + json.dumps(dict(total_count=1, jobs=[rest])))
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout=response)) as gh, mock.patch('sys.stdout'):
            self.assertEqual(self.module.main(args), 0)
            shutil.rmtree(self.cache)
            self.assertEqual(self.module.main(args), 0)
            self.assertEqual(gh.call_count, 1)
            self.assertIn('/42/jobs?', gh.call_args.args[0][-1])
        self.assertEqual(json.loads((self.root / 'share').read_text())['spent'], 1)
        self.report()
        stats = self.module.unpack(self.db.execute("SELECT stats FROM hour WHERE kind='day'").fetchone()[0])
        self.assertEqual((stats['jobs'], stats['waitedS'][1], stats.get('unknownPool')), (1, 60, None))

        # A bad first REST detail must not hide a later one, even with a one-request budget.
        rows = [self.run_row(i, 4, conclusion='success') for i in (41, 42, 43)]
        self.history.keep(self.day(4), dict(total_count=3, workflow_runs=rows), self.api.now())
        for rid in (41, 43):
            self.history.keep(self.api.batch_key(self.repo, rid), dict(total_count=1, jobs=[batch]), self.api.now())
        calls = []

        def get(api, key, kind):
            if api.requests == api.max_requests:
                raise self.api.Budget('request cap')
            api.requests += 1
            rid = int(key.split('/')[-2])
            calls.append(rid)
            return dict(total_count=1, jobs=[dict(rest, status='queued', completed_at=None) if rid == 41 else rest])

        with mock.patch.object(self.api.Api, 'get', get), mock.patch('sys.stdout'), \
                mock.patch('sys.stderr', new_callable=io.StringIO) as err:
            for _ in range(2):
                self.assertEqual(self.module.main([*args, '--max-requests', '1']), 3)
            self.assertEqual(calls, [41, 43])
            self.assertEqual(self.module.main(args), 3)
            self.assertEqual(calls, [41, 43, 41])
            self.assertIn('unsettled jobs for completed run 41', err.getvalue())
            self.assertTrue(self.report()[1]['41']['no_jobs'])
            self.api.now.return_value += 86401   # its run was completed when the batch page was saved (#3305)
            for _ in range(2):
                self.assertEqual(self.module.main(args), 0)
            self.assertEqual(calls, [41, 43, 41, 41])
            self.assertEqual([self.report()[1]['41'][k] for k in ('no_jobs', 'unknown')], [False, 0])

    def test_shorter_refresh_keeps_the_facts_and_marks_the_interval_until_repaired(self):
        good = dict(total_count=2, workflow_runs=[self.run_row(1, 4), self.run_row(2, 4)])
        self.history.keep(self.day(4), good, 1)
        self.report()
        self.history.keep(self.day(4), dict(total_count=1, workflow_runs=good['workflow_runs'][:1]), 2)
        missing, runs = self.report()
        self.assertEqual((missing, len(runs)), (1, 2))
        with self.db:
            self.history.transition('2026-11-04', 'lost', 1, 0, 0)
        self.report()
        self.assertEqual(self.history.repairs(dt.date(2026, 11, 5)), [])
        self.history.keep(self.day(4), good, 3)
        self.assertEqual(self.report()[0], 0)
        self.assertEqual([r[0] for r in self.db.execute('SELECT status FROM ci_transition ORDER BY rowid')],
                         ['complete', 'open', 'lost', 'complete'])

    def test_overlapping_fleet_exports(self):
        rows = [dict(k='rest', route='heartbeat', status=204), dict(k='rest-304-summary', total=4),
                dict(k='dispatch-error'), dict(k='rest', status=502)]
        lines = [json.dumps(dict(__CURSOR=str(i), MESSAGE=json.dumps(dict(row, t=1700000000, u='fleet'))))
                 for i, row in enumerate(rows)]
        self.assertEqual(self.history.fleet([*lines, '{'], 'host'), 1)
        self.assertEqual(self.history.fleet(lines, 'host'), 0)
        stats = self.module.unpack(self.db.execute("SELECT stats FROM hour WHERE source='fleet'").fetchone()[0])
        self.assertEqual((stats['heartbeats'], stats['dispatchErrors'], stats['counted'], stats['free']), (1, 1, 2, 4))


class LedgerCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='ledger-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ledger_dir = Path(self.tmp) / 'ledger'
        self.outbox_parent = Path(self.tmp) / 'heavy'
        self.outbox_parent.mkdir(mode=0o700)
        self.outbox = self.outbox_parent / '.measurements'
        self.outbox.mkdir(mode=0o700)
        os.chmod(self.outbox, 0o700)

    def _write_segment(self, name, rows):
        path = self.outbox / name
        with path.open('wb') as f:
            for row in rows:
                f.write((json.dumps(row, separators=(',', ':')) + '\n').encode())
        return path

    def _row(self, gen, seq, first, at_s, data):
        return {'v': 1, 'gen': gen, 'seq': seq, 'first': first, 'time': at_s, 'data': data}

    def test_duplicate_delivery_and_crash_before_and_after_commit(self):
        gen = 'a' * 32
        t0 = _epoch('2026-12-27T10:00:00Z')
        p1 = self._write_segment(f'runs.0.{gen}.1.2.ready', [
            self._row(gen, 1, 1, t0, {'at': t0, 'kind': 'build', 'call': '0123456789abcdef', 'peakMb': 500, 'seconds': 10}),
            self._row(gen, 2, 1, t0 + 5, {'at': t0 + 5, 'kind': 'build', 'call': 'fedcba9876543210', 'peakMb': 700, 'seconds': 20}),
        ])
        # Copy segment to simulate duplicate delivery under a second filename.
        p1_dup = Path(self.outbox / f'runs.0.{gen}.dup.2.ready')
        shutil.copyfile(p1, p1_dup)

        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)

        # 1) Crash BEFORE commit: SQLite rolls back AND segment stays on disk.
        def boom_before(stage):
            if stage == 'before':
                raise RuntimeError('crash before commit')

        with self.assertRaises(RuntimeError):
            ledger.drain(db, 'host-a', 'runs', [p1], t0 + 60, hook=boom_before)
        self.assertTrue(p1.exists())
        self.assertEqual(ledger.summarize(db)['rows'], 0)

        # 2) Crash AFTER commit (before unlink): SQLite commits, segment stays un-unlinked.
        def boom_after(stage):
            if stage == 'after':
                raise RuntimeError('crash after commit')

        with self.assertRaises(RuntimeError):
            ledger.drain(db, 'host-a', 'runs', [p1], t0 + 60, hook=boom_after)
        self.assertTrue(p1.exists())
        self.assertEqual(ledger.summarize(db)['rows'], 2)

        # 3) Re-run with both original and duplicate delivery: 0 new rows, both .ready files acknowledged & removed.
        res = ledger.drain(db, 'host-a', 'runs', [p1, p1_dup], t0 + 120)
        self.assertEqual(res['ingested'], 0)
        self.assertEqual(res['acked'], 2)
        self.assertFalse(p1.exists())
        self.assertFalse(p1_dup.exists())
        self.assertEqual(ledger.summarize(db)['rows'], 2)

    def test_torn_write_commits_valid_prefix_preserves_file_and_records_gap(self):
        gen = 'b' * 32
        t0 = _epoch('2026-12-27T11:00:00Z')
        p = self.outbox / f'waits.0.{gen}.1.2.ready'
        good = json.dumps(self._row(gen, 1, 1, t0, {
            'at': t0, 'kind': 'build', 'call': '1111222233334444', 'mb': 1024, 'waitedS': 1.5, 'outcome': 'admitted',
        })).encode() + b'\n'
        p.write_bytes(good + b'{"v":1,"gen":"' + gen.encode() + b'","seq":2,"first":1')

        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)

        res1 = ledger.drain(db, 'host-a', 'waits', [p], t0 + 30)
        self.assertEqual(res1['ingested'], 1)
        self.assertEqual(res1['acked'], 0)
        self.assertEqual(res1['gaps'], 1)
        self.assertTrue(p.exists())
        gaps = db.execute('SELECT reason FROM gaps WHERE host=? AND source=?', ('host-a', 'waits')).fetchall()
        self.assertEqual(gaps, [('torn-or-invalid',)])

        # Re-running against the preserved torn file does not double-count row 1.
        res2 = ledger.drain(db, 'host-a', 'waits', [p], t0 + 60)
        self.assertEqual(res2['ingested'], 0)
        self.assertEqual(ledger.summarize(db)['rows'], 1)

    def test_rotation_twice_between_passes_with_clock_skew(self):
        gen = 'c' * 32
        t0 = _epoch('2026-12-27T12:00:10Z')
        # Segment 2 has a slightly earlier timestamp than segment 1 (clock step), yet sequence order 1..6 must hold.
        seg1 = self._write_segment(f'runs.0.{gen}.1.2.ready', [
            self._row(gen, 1, 1, t0, {'at': t0, 'kind': 'test', 'peakMb': 100, 'seconds': 1}),
            self._row(gen, 2, 1, t0 + 1, {'at': t0 + 1, 'kind': 'test', 'peakMb': 120, 'seconds': 2}),
        ])
        seg2 = self._write_segment(f'runs.0.{gen}.2.4.ready', [
            self._row(gen, 3, 3, t0 - 2, {'at': t0 + 2, 'kind': 'test', 'peakMb': 140, 'seconds': 3}),
            self._row(gen, 4, 3, t0 - 1, {'at': t0 + 3, 'kind': 'test', 'peakMb': 160, 'seconds': 4}),
        ])
        active = self._write_segment('runs.0.open', [
            self._row(gen, 5, 5, t0 + 4, {'at': t0 + 4, 'kind': 'test', 'peakMb': 180, 'seconds': 5}),
            self._row(gen, 6, 5, t0 + 5, {'at': t0 + 5, 'kind': 'test', 'peakMb': 200, 'seconds': 6}),
        ])

        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)

        res = ledger.drain(db, 'host-a', 'runs', [active, seg2, seg1], t0 + 30)
        self.assertEqual(res, {'ingested': 6, 'acked': 2, 'gaps': 0})
        self.assertFalse(seg1.exists())
        self.assertFalse(seg2.exists())
        self.assertTrue(active.exists())
        self.assertEqual(ledger.summarize(db)['rows'], 6)

        # Sequence hole: segment starting at 10 when cursor is at 6 must not skip past hole.
        hole = self._write_segment(f'runs.0.{gen}.3.10.ready', [
            self._row(gen, 10, 10, t0 + 20, {'at': t0 + 20, 'kind': 'test', 'peakMb': 300, 'seconds': 7}),
        ])
        res_hole = ledger.drain(db, 'host-a', 'runs', [hole], t0 + 40)
        self.assertEqual(res_hole['ingested'], 0)
        self.assertEqual(res_hole['gaps'], 1)
        self.assertTrue(hole.exists())
        self.assertEqual(
            db.execute('SELECT reason FROM gaps WHERE host=? AND source=?', ('host-a', 'runs')).fetchall(),
            [('sequence-hole',)],
        )

    def test_empty_old_format_and_unknown_schema_rejected(self):
        t0 = _epoch('2026-12-27T13:00:00Z')
        empty = self.outbox / 'runs.0.empty.ready'
        empty.write_bytes(b'')
        old_raw = self.outbox / 'runs.0.legacy.ready'
        old_raw.write_text('{"at":"2026-12-27T13:00:00Z","kind":"test","peakMb":10}\n', encoding='utf-8')
        future_v2 = self.outbox / 'runs.0.v2.ready'
        future_v2.write_text(json.dumps({'v': 2, 'gen': 'd' * 32, 'seq': 1, 'first': 1, 'time': t0, 'data': {'at': t0}}) + '\n', encoding='utf-8')

        db = ledger.database(self.ledger_dir)
        res = ledger.drain(db, 'host-a', 'runs', [empty, old_raw, future_v2], t0 + 60)
        self.assertEqual(res['ingested'], 0)
        self.assertEqual(res['acked'], 0)
        self.assertEqual(res['gaps'], 3)
        db.close()

        # Unknown future SQLite schema version is refused cleanly.
        raw_conn = sqlite3.connect(self.ledger_dir / 'ledger.sqlite')
        raw_conn.execute('PRAGMA user_version=99')
        raw_conn.commit()
        raw_conn.close()
        with self.assertRaises(ValueError):
            ledger.database(self.ledger_dir)
        with self.assertRaises(ValueError):
            ledger.database(self.ledger_dir, read_only=True)

    def test_missed_week_and_utc_rollover_oldest_first(self):
        gen = 'e' * 32
        base = _epoch('2026-12-20T23:30:00Z')
        # 8 UTC days, 2 segments per day spanning UTC midnight rollover.
        paths = []
        seq = 0
        for day in range(8):
            t_late = base + day * 86400
            t_early = t_late + 3600  # 00:30 next UTC day
            seq += 1
            p = self._write_segment(f'runs.0.{gen}.{day:02d}a.{seq}.ready', [
                self._row(gen, seq, seq, t_late, {'at': t_late, 'kind': 'build', 'peakMb': 400 + day, 'seconds': 15}),
            ])
            os.utime(p, (t_late, t_late))
            paths.append(p)
            seq += 1
            p2 = self._write_segment(f'runs.0.{gen}.{day:02d}b.{seq}.ready', [
                self._row(gen, seq, seq, t_early, {'at': t_early, 'kind': 'build', 'peakMb': 450 + day, 'seconds': 18}),
            ])
            os.utime(p2, (t_early, t_early))
            paths.append(p2)

        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)

        # Drain in bounded chunks of 5 files per pass -> catches up oldest first with zero holes.
        hosts_cfg = [{'host': 'host-a', 'outboxes': [{'dir': str(self.outbox), 'sources': ['runs']}]}]
        passes = 0
        while True:
            passes += 1
            res = ledger_collect.collect_outboxes(db, hosts_cfg, base + 9 * 86400, max_files=5)
            self.assertEqual(res['gaps'], 0)
            if res['ingested'] == 0:
                break
            self.assertLess(passes, 10)
        self.assertEqual(passes, 5)  # 5 + 5 + 5 + 1 + 0
        summary = ledger.summarize(db)
        self.assertEqual(summary['rows'], 16)
        self.assertEqual(summary['hours'], 16)
        # Verify UTC days span 9 distinct UTC dates (Dec 20 23:00 .. Dec 28 00:00).
        days = {
            dt.datetime.fromtimestamp(h, tz=dt.timezone.utc).strftime('%Y-%m-%d')
            for (h,) in db.execute('SELECT hour FROM hour')
        }
        self.assertEqual(len(days), 9)

    def test_simultaneous_readers_in_wal_mode(self):
        gen = 'f' * 32
        t0 = _epoch('2026-12-27T14:00:00Z')
        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)
        # Seed initial row so DB file and WAL exist before readers start.
        p0 = self._write_segment(f'runs.0.{gen}.0.1.ready', [
            self._row(gen, 1, 1, t0, {'at': t0, 'kind': 'test', 'peakMb': 100, 'seconds': 1}),
        ])
        ledger.drain(db, 'host-a', 'runs', [p0], t0 + 1)

        segments = []
        for i in range(2, 22):
            segments.append(self._write_segment(f'runs.0.{gen}.{i}.{i}.ready', [
                self._row(gen, i, i, t0 + i, {'at': t0 + i, 'kind': 'test', 'peakMb': 100 + i, 'seconds': 2}),
            ]))

        def reader_loop():
            seen = []
            for _ in range(30):
                r = ledger.database(self.ledger_dir, read_only=True)
                try:
                    seen.append(ledger.summarize(r)['rows'])
                finally:
                    r.close()
            return seen

        def writer_loop():
            w = ledger.database(self.ledger_dir)
            try:
                for i, seg in enumerate(segments):
                    ledger.drain(w, 'host-a', 'runs', [seg], t0 + 100 + i)
            finally:
                w.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            f_w = pool.submit(writer_loop)
            f_rs = [pool.submit(reader_loop) for _ in range(3)]
            f_w.result()
            for fr in f_rs:
                counts = fr.result()
                self.assertTrue(all(1 <= c <= 21 for c in counts))
                self.assertEqual(counts, sorted(counts))  # monotonic snapshots, never shrank
        self.assertEqual(ledger.summarize(db)['rows'], 21)

    def test_scorecard_coverage_rule_refuses_shrinking_hour(self):
        t0 = _epoch('2026-12-27T15:00:00Z')
        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)
        with db:
            db.execute('BEGIN IMMEDIATE')
            self.assertTrue(ledger.replace_hour(db, 'host-a', 'runs', t0, 'build', {'rows': 10}, t0 + 60))
            self.assertFalse(ledger.replace_hour(db, 'host-a', 'runs', t0, 'build', {'rows': 4}, t0 + 120))
        rows, blob = db.execute('SELECT rows, stats FROM hour WHERE host=? AND source=?', ('host-a', 'runs')).fetchone()
        self.assertEqual(rows, 10)
        self.assertEqual(json.loads(zlib.decompress(blob))['rows'], 10)
        gaps = db.execute('SELECT reason FROM gaps WHERE host=? AND source=?', ('host-a', 'runs')).fetchall()
        self.assertEqual(gaps, [('coverage-shrank',)])

    def test_all_adapter_joins_and_metrics(self):
        t0 = _epoch('2026-12-27T16:00:00Z')
        call_id = 'a1b2c3d4e5f60718'
        # Write via common/measurement.py outbox for heavy + slot-filler sources.
        measurement.record(str(self.outbox_parent / 'waits.log'), {
            'at': '2026-12-27T16:00:00Z', 'id': call_id, 'attempt': 1, 'kind': 'build.gradle',
            'mb': 2048, 'waitedS': 3.5, 'outcome': 'admitted', 'refused': {'memory': {'n': 1, 's': 3.5}},
        })
        measurement.record(str(self.outbox_parent / 'measured.jsonl'), {
            'at': '2026-12-27T16:01:00Z', 'id': call_id, 'attempt': 1, 'kind': 'build.gradle',
            'peakMb': 1500, 'needMb': 1400, 'usedMb': 1350, 'seconds': 55.2, 'code': 0, 'end': 'exited',
            'project': 'owner/repo', 'commit': 'b' * 40,
        })
        measurement.record(str(self.outbox_parent / 'capacity-shadow.jsonl'), {
            'atS': t0 + 10, 'callId': call_id, 'attempt': 1, 'kind': 'build.gradle', 'mode': 'shadow',
            'reserveAdmit': False, 'realAdmit': True, 'reserveOwedMb': 4000, 'realOwedMb': 2000,
        })
        measurement.record(str(self.outbox_parent / 'growth-decisions.jsonl'), {
            'atS': t0 + 12, 'callId': call_id, 'attempt': 1, 'kind': 'build.gradle',
            'admit': True, 'otherAdmit': False, 'costMb': 2048, 'owedMb': 6000,
        })
        measurement.record(str(self.outbox_parent / 'agent-growth.jsonl'), {
            'atS': t0, 'agents': 4, 'tagged': 3, 'untagged': 1, 'growMb': [300, 100], 'otherGrowMb': [50],
            'availableMb': 8000, 'level': 'ok', 'waiting': 1,
        })
        measurement.record(str(self.outbox_parent / 'agent-growth.jsonl'), {
            'atS': t0 + 30, 'agents': 4, 'tagged': 3, 'untagged': 1, 'growMb': [400], 'otherGrowMb': [],
            'availableMb': 7000, 'level': 'elevated', 'waiting': 2,
        })
        measurement.record(str(self.outbox_parent / 'tier-runs.jsonl'), {
            'type': 'run', 'at': '2026-12-27T16:02:00Z', 'id': 'item-1', 'taskId': 'task-1',
            'requestId': 'req-1', 'childThreadId': 'thread-1', 'machine': 'host-a', 'kind': 'writer',
            'jobKind': 'writer', 'provider': 'claude', 'model': 'claude-opus', 'effort': 'high',
            'repo': 'owner/repo', 'head': 'c' * 40,
        })
        measurement.record(str(self.outbox_parent / 'tier-runs.jsonl'), {
            'at': '2026-12-27T16:03:00Z', 'id': 'item-2', 'kind': 'writer', 'jobKind': 'writer', 'model': 'claude-opus',
        }, source='expiry')
        measurement.record(str(self.outbox_parent / 'link-latency.jsonl'), {
            'at': '2026-12-27T16:03:10Z', 'ms': {'peer-a': 45, 'peer-b': 900}, 'failed': ['peer-b'],
        })
        # Also write server slots & stalls segments in measurement.ts format.
        gen_s = '1' * 32
        self._write_segment(f'slots.{gen_s}.1.ready', [
            self._row(gen_s, 1, 1, t0 + 20, {
                'at': '2026-12-27T16:00:20Z', 'today': 'admit', 'rule': 'refuse', 'reason': 'memory',
                'level': 'elevated', 'costMb': 1024, 'owedMb': 5000, 'freeMb': 200, 'marginMb': 512, 'kind': 'writer',
            }),
        ])
        self._write_segment(f'stalls.{gen_s}.1.ready', [
            self._row(gen_s, 1, 1, t0 + 25, {
                'at': '2026-12-27T16:00:25Z', 'delayMaxMs': 6500, 'utilization': 0.92, 'rssMb': 640,
            }),
        ])

        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)
        hosts_cfg = [{
            'host': 'host-a',
            'outboxes': [{
                'dir': str(self.outbox),
                'sources': ['waits', 'runs', 'shadow', 'decisions', 'growth', 'starts', 'expiry', 'links', 'slots', 'stalls'],
            }],
        }]
        res = ledger_collect.collect_outboxes(db, hosts_cfg, t0 + 300)
        self.assertEqual(res['gaps'], 0)
        self.assertEqual(res['ingested'], 11)

        # Verify waits + runs joined into one jobs row on (host, call, attempt).
        job = db.execute(
            'SELECT kind, reserved, peak, waited, seconds, outcome, code, revision FROM jobs WHERE host=? AND job=? AND attempt=?',
            ('host-a', call_id, 1),
        ).fetchone()
        self.assertEqual(job, ('build.gradle', 2048, 1500, 3.5, 55.2, 'admitted', 0, 'b' * 40))

        # Verify agents table recorded both start (with child/request/project/commit) and expiry (with unknown joins counted).
        self.assertEqual(db.execute('SELECT count(*) FROM agents').fetchone()[0], 2)
        exp_blob = db.execute('SELECT stats FROM hour WHERE source=? AND kind=?', ('expiry', 'writer')).fetchone()[0]
        exp_stats = json.loads(zlib.decompress(exp_blob))
        self.assertEqual(exp_stats['unknown.child'], 1)
        self.assertEqual(exp_stats['tier.writer'], 1)

        # Verify growth interval covered 30s at okS, plus percentile calculation.
        g_blob = db.execute('SELECT stats FROM hour WHERE source=?', ('growth',)).fetchone()[0]
        g_stats = json.loads(zlib.decompress(g_blob))
        self.assertEqual(g_stats['coveredS'], 30)
        self.assertEqual(g_stats['okS'], 30)
        p50 = ledger.percentile(g_stats['growthMb'], 0.5)
        self.assertTrue(400 <= p50 <= 450)

        # Verify shadow, decisions and slots counted disagree, and stalls recorded noticeableMs.
        for src in ('shadow', 'decisions', 'slots'):
            blob = db.execute('SELECT stats FROM hour WHERE source=?', (src,)).fetchone()[0]
            self.assertEqual(json.loads(zlib.decompress(blob))['disagree'], 1)
        st_blob = db.execute('SELECT stats FROM hour WHERE source=?', ('stalls',)).fetchone()[0]
        self.assertEqual(json.loads(zlib.decompress(st_blob))['noticeableMs'], 6500)


class SamplerAndCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='ledger-sampler-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ledger_dir = Path(self.tmp) / 'ledger'

    def test_snapshot_sampler_thresholds_reset_and_unsampled_gaps(self):
        proc = Path(self.tmp) / 'proc'
        cg = Path(self.tmp) / 'cgroup'
        (proc / 'sys' / 'kernel' / 'random').mkdir(parents=True)
        (proc / 'pressure').mkdir(parents=True)
        cg.mkdir(parents=True)
        db_file = Path(self.tmp) / 'app.sqlite'
        wal_file = Path(self.tmp) / 'app.sqlite-wal'
        db_file.write_bytes(b'x' * 4096)
        wal_file.write_bytes(b'y' * 1024)

        def write_host(boot, psi_some, psi_full, mem, oom, oom_kill, cpu_usec, rbytes):
            (proc / 'sys' / 'kernel' / 'random' / 'boot_id').write_text(boot + '\n')
            (proc / 'pressure' / 'memory').write_text(
                f'some avg10={psi_some:.2f} avg60=0.00 avg300=0.00 total=1\n'
                f'full avg10={psi_full:.2f} avg60=0.00 avg300=0.00 total=1\n'
            )
            (cg / 'memory.current').write_text(str(mem) + '\n')
            (cg / 'memory.stat').write_text(f'anon {mem // 2}\n')
            (cg / 'memory.events').write_text(f'oom {oom}\noom_kill {oom_kill}\n')
            (cg / 'io.stat').write_text(f'8:0 rbytes={rbytes} wbytes=500\n')
            (cg / 'cpu.stat').write_text(f'usage_usec {cpu_usec}\n')

        t0 = _epoch('2026-12-27T17:00:00Z')
        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)

        write_host('boot-1', 15.0, 2.5, 1000, 1, 0, 10000, 2000)
        s1 = ledger_collect.read_snapshot(t0, [self.tmp], [db_file], cg, proc, self.tmp)
        write_host('boot-1', 1.0, 0.0, 2000, 2, 1, 50000, 9000)
        s2 = ledger_collect.read_snapshot(t0 + 120, [self.tmp], [db_file], cg, proc, self.tmp)
        # Boot reset after 60s.
        write_host('boot-2', 0.0, 0.0, 500, 0, 0, 100, 100)
        s3 = ledger_collect.read_snapshot(t0 + 180, [self.tmp], [db_file], cg, proc, self.tmp)
        # Unsampled gap > 450s.
        write_host('boot-2', 0.0, 0.0, 600, 0, 0, 200, 200)
        s4 = ledger_collect.read_snapshot(t0 + 900, [self.tmp], [db_file], cg, proc, self.tmp)

        res = ledger.ingest_samples(db, 'host-a', 'snapshot', 'snapshot', [s1, s2, s3, s4], t0 + 900)
        self.assertEqual(res['ingested'], 4)
        # Re-ingesting the same samples is idempotent.
        self.assertEqual(ledger.ingest_samples(db, 'host-a', 'snapshot', 'snapshot', [s1, s2, s3, s4], t0 + 905)['ingested'], 0)

        blob = db.execute('SELECT stats FROM hour WHERE source=?', ('snapshot',)).fetchone()[0]
        stats = json.loads(zlib.decompress(blob))
        self.assertEqual(stats['coveredS'], 120)
        self.assertEqual(stats['psiSomePctHighS'], 120)
        self.assertEqual(stats['psiFullPctHighS'], 120)
        self.assertEqual(stats['dbBytes'][3], 4096)
        self.assertEqual(stats['walBytes'][3], 1024)
        self.assertEqual(stats['oomKillDelta'][3], 1)
        reasons = {r for (r,) in db.execute('SELECT reason FROM gaps WHERE source=?', ('snapshot',))}
        self.assertEqual(reasons, {'reset', 'unsampled'})

    def test_sysstat_bounded_pass_restarts_and_idempotency(self):
        sa_dir = Path(self.tmp) / 'sysstat'
        sa_dir.mkdir()
        (sa_dir / 'sa27').write_bytes(b'dummy')
        fake_sadf = Path(self.tmp) / 'fake-sadf'
        sample_json = {
            'sysstat': {
                'hosts': [{
                    'nodename': 'host-a',
                    'restarts': [{'boot': {'date': '2026-12-27', 'time': '00:25:00', 'utc': 1}}],
                    'statistics': [
                        {
                            'timestamp': {'date': '2026-12-27', 'time': '00:10:00', 'utc': 1, 'interval': 600},
                            'cpu-load': [{'cpu': 'all', 'user': 70.0, 'system': 25.0, 'iowait': 12.0, 'idle': 5.0}],
                            'io': {'tps': 500.0, 'io-reads': {'bread': 1000.0}, 'io-writes': {'bwrtn': 2000.0}},
                        },
                        {
                            'timestamp': {'date': '2026-12-27', 'time': '00:20:00', 'utc': 1, 'interval': 600},
                            'cpu-load': [{'cpu': 'all', 'user': 20.0, 'system': 10.0, 'iowait': 2.0, 'idle': 70.0}],
                            'io': {'tps': 100.0, 'io-reads': {'bread': 200.0}, 'io-writes': {'bwrtn': 300.0}},
                        },
                        {
                            'timestamp': {'date': '2026-12-27', 'time': '00:30:00', 'utc': 1, 'interval': 600},
                            'cpu-load': [{'cpu': 'all', 'user': 10.0, 'system': 5.0, 'iowait': 1.0, 'idle': 84.0}],
                            'io': {'tps': 50.0, 'io-reads': {'bread': 100.0}, 'io-writes': {'bwrtn': 150.0}},
                        },
                    ],
                }],
            },
        }
        fake_sadf.write_text(f'#!{sys.executable}\nimport json\nprint(json.dumps({sample_json!r}))\n')
        fake_sadf.chmod(0o755)

        t0 = _epoch('2026-12-27T01:00:00Z')
        db = ledger.database(self.ledger_dir)
        self.addCleanup(db.close)
        r1 = ledger_collect.collect_sysstat(db, 'host-a', sa_dir, t0, sadf=str(fake_sadf))
        self.assertEqual(r1, {'ingested': 3, 'files': 1, 'error': None})
        # Re-run skips already-ingested timestamps.
        r2 = ledger_collect.collect_sysstat(db, 'host-a', sa_dir, t0 + 60, sadf=str(fake_sadf))
        self.assertEqual(r2['ingested'], 0)

        blob = db.execute('SELECT stats FROM hour WHERE source=?', ('sysstat',)).fetchone()[0]
        stats = json.loads(zlib.decompress(blob))
        self.assertEqual(stats['cpuPctHighS'], 600)
        self.assertEqual(stats['ioWaitPctHighS'], 600)
        self.assertEqual(
            db.execute('SELECT reason FROM gaps WHERE source=?', ('sysstat',)).fetchall(),
            [('reset',)],
        )

    def test_missing_host_expected_register_disk_full_and_gardener_check(self):
        t0 = _epoch('2026-12-27T18:00:00Z')
        ob_dir = Path(self.tmp) / 'ob' / '.measurements'
        ob_dir.mkdir(parents=True, mode=0o700)
        os.chmod(ob_dir, 0o700)

        # Dry-run on non-existent ledger creates nothing.
        check_path = os.path.join(KIT, 'checks', 'measurement-ledger')
        ctx = {
            'version': 1,
            'project': {'name': 'p', 'repo': '', 'root': self.tmp},
            'check': 'measurement-ledger',
            'options': {
                'ledgerDir': str(self.ledger_dir),
                'host': 'host-a',
                'hosts': [
                    {'host': 'host-a', 'outboxes': [{'dir': str(ob_dir), 'sources': ['runs']}]},
                    {'host': 'host-b', 'missing': True, 'outboxes': [{'dir': str(ob_dir), 'sources': ['runs']}]},
                ],
                'minFreeMb': 0,
            },
            'fix': False,
            'today': '2026-12-27',
            'gh': 'gh',
            'dryRun': True,
        }
        proc = subprocess.run([sys.executable, '-I', '-B', check_path], input=json.dumps(ctx),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(self.ledger_dir.exists())

        # Live check run drains live empty outbox (zero_confirmed=1) and flags missing host-b.
        ctx['dryRun'] = False
        proc = subprocess.run([sys.executable, '-I', '-B', check_path], input=json.dumps(ctx),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        findings = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        ids = {f['id'] for f in findings}
        self.assertIn('measurement-ledger.summary', ids)
        self.assertIn('measurement-ledger.gap.host-missing', ids)
        self.assertEqual(stat.S_IMODE((self.ledger_dir / 'ledger.sqlite').stat().st_mode), 0o600)

        # Dropping host-a from config still keeps it in `expected` and flags `unconfigured`.
        db = ledger.database(self.ledger_dir)
        ledger_collect.collect_outboxes(db, [], t0 + 100)
        self.assertIn(
            ('host-a', 'runs', 'unconfigured'),
            db.execute('SELECT host, source, reason FROM gaps').fetchall(),
        )
        db.close()

        # Disk-full floor halts writes and emits error finding without unlinking pending segments.
        gen = '2' * 32
        seg = ob_dir / f'runs.0.{gen}.1.1.ready'
        seg.write_text(json.dumps({'v': 1, 'gen': gen, 'seq': 1, 'first': 1, 'time': t0, 'data': {'at': t0, 'kind': 't'}}) + '\n')
        findings_full, rep_full = ledger_collect.run_pass(
            self.ledger_dir,
            host='host-a',
            hosts_cfg=[{'host': 'host-a', 'outboxes': [{'dir': str(ob_dir), 'sources': ['runs']}]}],
            now=t0 + 200,
            min_free_mb=1 << 20,  # 1 TiB floor triggers disk-full guard cleanly on test host
        )
        self.assertTrue(rep_full.get('diskFull'))
        self.assertEqual(findings_full[0]['id'], 'measurement-ledger.disk-full')
        self.assertEqual(findings_full[0]['severity'], 'error')
        self.assertTrue(seg.exists())


class RescuedImporterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='ledger-rescued-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.rescued = Path(self.tmp) / 'rescued'
        self.rescued.mkdir()
        self.ledger_dir = Path(self.tmp) / 'ledger'

        # Exact four rescued files + the excluded overlapping offsite-186563b0-measured.jsonl file.
        dup_line = '{"at":"2026-12-20T01:00:00Z","code":0,"end":"exited","kind":"test","needMb":100,"peakMb":120,"seconds":1.0,"usedMb":95,"v":1}\n'
        (self.rescued / 'offsite-186563b0-measured.jsonl.1').write_text(dup_line + dup_line, encoding='utf-8')
        # Overlapping file must be ignored by default and refused if explicitly requested.
        (self.rescued / 'offsite-186563b0-measured.jsonl').write_text(
            '{"at":"2026-12-21T03:01:46Z","code":0,"end":"exited","kind":"gradle","needMb":999,"peakMb":999,"seconds":9.9,"usedMb":999,"v":1}\n',
            encoding='utf-8',
        )
        (self.rescued / 'measured-from-20261221.jsonl').write_text(
            '{"at":"2026-12-21T03:01:46Z","code":0,"end":"exited","kind":"gradle","needMb":1212,"peakMb":1527,"seconds":31.4,"usedMb":1144,"v":1}\n',
            encoding='utf-8',
        )
        (self.rescued / 'measured.jsonl.1').write_text(
            '{"at":"2026-12-23T11:16:42Z","code":1,"end":"exited","kind":"test","needMb":77,"peakMb":97,"seconds":145.2,"usedMb":75,"v":1}\n',
            encoding='utf-8',
        )
        (self.rescued / 'measured.jsonl').write_text(
            '{"at":"2026-12-26T08:58:49Z","code":0,"end":"exited","kind":"test","needMb":47,"peakMb":49,"seconds":2.2,"usedMb":45,"v":1}\n',
            encoding='utf-8',
        )

    def test_dry_run_reads_exact_four_files_preserves_multiplicity_and_tags_legacy(self):
        res = ledger_collect.import_rescued_measured(self.rescued, host='host-a', ledger_dir=self.ledger_dir, dry_run=True)
        self.assertTrue(res['dryRun'])
        self.assertFalse(self.ledger_dir.exists())  # dry-run writes nothing to disk
        self.assertEqual([f['file'] for f in res['files']], list(ledger_collect.RESCUED_MEASURED_FILES))
        self.assertEqual(res['rowsAdded'], 5)  # 2 identical + 1 + 1 + 1; excluded overlapping file not read
        self.assertEqual(res['duplicateLinesPreserved'], 1)
        self.assertEqual(res['summary']['rows'], 5)

        # Explicitly passing overlapping file is refused.
        with self.assertRaises(ValueError):
            ledger_collect.import_rescued_measured(
                self.rescued, files=['offsite-186563b0-measured.jsonl'], dry_run=True,
            )

    def test_resumable_import_survives_crash_and_cli_works(self):
        # Crash before committing the 3rd file: first 2 committed, 3rd rolled back.
        def crash_third(stage):
            if stage == 'before:measured.jsonl.1':
                raise RuntimeError('mid-import crash')

        with self.assertRaises(RuntimeError):
            ledger_collect.import_rescued_measured(
                self.rescued, host='host-a', ledger_dir=self.ledger_dir, dry_run=False, hook=crash_third,
            )
        db = ledger.database(self.ledger_dir, read_only=True)
        self.assertEqual(ledger.summarize(db)['rows'], 3)  # 2 + 1 from first two files
        db.close()

        # Resume completes remaining 2 files without double-counting the first 2.
        res = ledger_collect.import_rescued_measured(
            self.rescued, host='host-a', ledger_dir=self.ledger_dir, dry_run=False,
        )
        self.assertEqual(res['rowsAdded'], 2)
        self.assertEqual(res['summary']['rows'], 5)

        # Verify legacy uncertainty tags on disk.
        db = ledger.database(self.ledger_dir, read_only=True)
        blob = db.execute(
            'SELECT stats FROM hour WHERE host=? AND source=? AND kind=? ORDER BY hour LIMIT 1',
            ('host-a', 'runs', 'test'),
        ).fetchone()[0]
        stats = json.loads(zlib.decompress(blob))
        self.assertEqual(stats['rows'], 2)
        self.assertEqual(stats['legacy.yes'], 2)
        self.assertEqual(stats['unknown.call'], 2)
        self.assertEqual(
            db.execute('SELECT reason FROM gaps WHERE host=? AND source=?', ('host-a', 'runs')).fetchall(),
            [('legacy-no-producer-counter',)],
        )
        db.close()

        # CLI dry-run and status commands work without a machine config file.
        with mock.patch('sys.stdout'):
            rc1 = cli.main(['ledger', 'import-rescued', '--dir', str(self.rescued), '--json'])
            rc2 = cli.main(['ledger', 'status', '--ledger', str(self.ledger_dir), '--json'])
        self.assertEqual((rc1, rc2), (0, 0))


class AdapterIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='ledger-adapters-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_heavy_history_and_facts_call_id_end_to_end(self):
        sys.path.insert(0, HEAVY_LIB)
        import heavy_facts  # noqa: E402
        import heavy_history  # noqa: E402

        state = Path(self.tmp) / 'heavy-state'
        state.mkdir(mode=0o700)
        ob = state / '.measurements'
        ob.mkdir(mode=0o700)
        os.chmod(ob, 0o700)

        call_id = '0123456789abcdef'
        # Verify measurement_fields parses env safely and record_decision mirrors callId/attempt into outbox.
        with mock.patch.dict(os.environ, {'HEAVY_MEASUREMENT_CALL': f'{call_id}:2'}):
            self.assertEqual(heavy_facts.measurement_fields(), {'callId': call_id, 'attempt': 2})
        with mock.patch.dict(os.environ, {'HEAVY_MEASUREMENT_CALL': 'bad-value'}):
            self.assertEqual(heavy_facts.measurement_fields(), {})

        with mock.patch.object(heavy_facts, 'measurement_call', (call_id, 2)), \
             mock.patch.object(heavy_facts, 'writable_state_home', return_value=True):
            heavy_facts.record_decision(str(state), 'build', {
                'level': 'ok',
                'free': True,
                'memory': {'costMb': 1024, 'owedMb': 2048},
                'growth': {'on': False, 'otherAdmit': True, 'otherOwedMb': 1500},
            })
        heavy_history.append(str(state / 'waits.log'), {
            'at': '2026-12-27T19:00:00Z', 'id': call_id, 'attempt': 2, 'kind': 'build',
            'mb': 1024, 'waitedS': 0.5, 'outcome': 'admitted',
        })
        heavy_history.append(str(state / 'measured.jsonl'), {
            'at': '2026-12-27T19:01:00Z', 'id': call_id, 'attempt': 2, 'kind': 'build',
            'peakMb': 900, 'needMb': 850, 'usedMb': 800, 'seconds': 40.0, 'code': 0, 'end': 'exited',
        })

        db = ledger.database(Path(self.tmp) / 'ledger')
        self.addCleanup(db.close)
        res = ledger_collect.collect_outboxes(
            db,
            [{'host': 'host-a', 'outboxes': [{'dir': str(ob), 'sources': ['waits', 'runs', 'decisions']}]}],
            _epoch('2026-12-27T19:05:00Z'),
        )
        self.assertEqual(res['ingested'], 3)
        self.assertEqual(res['gaps'], 0)
        job = db.execute('SELECT reserved, peak, outcome FROM jobs WHERE job=? AND attempt=?', (call_id, 2)).fetchone()
        self.assertEqual(job, (1024, 900, 'admitted'))


if __name__ == '__main__':
    unittest.main()
