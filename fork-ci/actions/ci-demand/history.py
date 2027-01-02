#!/usr/bin/env python3
"""Run the pinned CI readers with durable receipts in Gardener's private measurement ledger."""
import argparse
import collections
import contextlib
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import time
import zlib
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ci_demand as demand  # noqa: E402
import scorecard  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS ci_page(
 repo, key, saved, body, PRIMARY KEY(repo,key)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ci_day(
 repo, day, status, missing, holes, incomplete, PRIMARY KEY(repo,day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ci_transition(
 repo, day, at, status, missing, holes, incomplete
);
CREATE TABLE IF NOT EXISTS ci_gap(
 repo, item, reason, PRIMARY KEY(repo,item)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ci_cursor(
 repo, kind, position, PRIMARY KEY(repo,kind)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ci_retry(
 repo, run, day, attempt, PRIMARY KEY(repo,run)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ci_delivery(
 repo, run, change, merged, released, verified, PRIMARY KEY(repo,run,change)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ci_fleet(
 host, receipt, day, metric, n, PRIMARY KEY(host,receipt)
) WITHOUT ROWID;
"""
RUN = 'id node_id head_sha path run_attempt created_at run_started_at updated_at status conclusion'.split()
JOB = 'id run_attempt head_sha status conclusion labels created_at started_at completed_at'.split()
DAY = dt.timedelta(days=1)


def pack(data):
    return zlib.compress(json.dumps(data, separators=(',', ':')).encode(), 1)


def unpack(blob):
    return json.loads(zlib.decompress(blob))


def project(body):
    """Only fields needed for joins, REST fallback and counting. Never keep logs, names or step data."""
    if 'jobs' in body:
        rows = []
        for j in body['jobs']:
            row = {k: j[k] for k in JOB if k in j}
            if 'runner_name' in j:
                row['runner_name'] = bool(j['runner_name'])
            rows.append(row)
        return {'total_count': body['total_count'], 'jobs': rows}
    if 'workflow_runs' in body:
        return {'total_count': body['total_count'], 'workflow_runs': [project(r) for r in body['workflow_runs']]}
    return {k: body[k] for k in RUN if k in body}


class History:
    def __init__(self, ledger, db):
        self.ledger, self.db = ledger, db
        db.executescript(SCHEMA)

    def begin(self, repo, since=None, until=None):
        self.repo = repo
        self.prefix = f'repos/{repo}/actions/runs'
        self.gaps = self.read_gaps()
        with self.db:
            while since and since <= until:
                self.db.execute("INSERT OR IGNORE INTO ci_day VALUES(?,?,'pending',0,0,0)", (repo, str(since)))
                since += DAY

    def first_day(self, default):
        first, = self.db.execute('SELECT min(day) FROM ci_day WHERE repo=?', (self.repo,)).fetchone()
        return min(default, dt.date.fromisoformat(first)) if first else default

    def read_gaps(self):
        # ISO dates identify run lists, integer run IDs identify jobs. A previous full receipt
        # must not certify a failed refresh, even after the reader or scorecard restarts.
        return dict(self.db.execute('SELECT item,reason FROM ci_gap WHERE repo=?', (self.repo,)))

    def gap(self, item, reason):
        if self.gaps.get(item) == reason:
            return
        with self.db:
            if reason:
                self.db.execute('INSERT OR REPLACE INTO ci_gap VALUES(?,?,?)', (self.repo, item, reason))
                self.gaps[item] = reason
            else:
                self.db.execute('DELETE FROM ci_gap WHERE repo=? AND item=?', (self.repo, item))
                self.gaps.pop(item, None)

    def cursor(self, kind):
        row = self.db.execute('SELECT position FROM ci_cursor WHERE repo=? AND kind=?', (self.repo, kind)).fetchone()
        return row[0] if row else ''

    def advance(self, kind, position):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO ci_cursor VALUES(?,?,?)', (self.repo, kind, position))

    def repairs(self, since):
        return [dt.date.fromisoformat(day) for day, in self.db.execute(
            "SELECT day FROM ci_day WHERE repo=? AND day<? AND status IN ('open','pending') "
            "ORDER BY day<=?, day LIMIT 3", (self.repo, str(since), self.cursor('repair')))]

    def enrich(self, args):
        """One REST job read per batch-only run. Never re-list a day or repeat GraphQL."""
        repo = scorecard.read_config(args.config)['repo']
        self.begin(repo)
        api = demand.Api(args.cache, args.max_requests, None, max_wait=args.max_wait, share_file=args.share_file)
        api.history = self
        keys = [row for row in self.db.execute(
            "SELECT key,saved FROM ci_page WHERE repo=? AND key LIKE '%/jobs?via=graphql#attempt=1' "
            "ORDER BY key<=?, key", (repo, self.cursor('enrich')))]
        done, incomplete = 0, False
        try:
            for key, saved in keys:
                rid = int(key.split('/')[-2])
                over = dt.datetime.fromtimestamp(saved, dt.timezone.utc)   # its run was completed by then
                run = dict(id=rid, run_attempt=1, status='completed', updated_at=demand.iso(over))
                try:
                    demand.run_jobs(api, repo, run)
                except demand.Gap as e:
                    incomplete = True
                    print(f'INCOMPLETE: {e}', file=sys.stderr)
                    self.advance('enrich', key)
                    api.check()
                    continue
                done += 1
        except demand.Budget as e:
            print(f'INCOMPLETE: {e}; {done} runs checked', file=sys.stderr)
            return 3
        except demand.ApiError as e:
            print(f'ci history: {e}', file=sys.stderr)
            return 2
        print(f'{done} runs checked, {api.requests} requests')
        return 3 if incomplete else 0

    def stale(self, runs):
        return [rid for rid, attempt in self.db.execute(
            'SELECT run,attempt FROM ci_retry WHERE repo=?', (self.repo,))
            if rid in runs and (runs[rid].get('run_attempt') or 1) < attempt]

    def charge(self, metric, n=1):
        today = int(time.time()) // 86400 * 86400
        key = self.repo, 'ci', today, 'api'
        with self.db:
            old = self.db.execute('SELECT stats FROM hour WHERE host=? AND source=? AND hour=? AND kind=?', key).fetchone()
            stats = unpack(old[0]) if old else {}
            self.ledger.add(stats, metric, n)
            stats['rows'] = stats.get('requests', 0)
            self.ledger.replace_hour(self.db, *key, stats, time.time())

    def cached(self, key, kind, max_age, now):
        row = self.db.execute('SELECT saved,body FROM ci_page WHERE repo=? AND key=?', (self.repo, key)).fetchone()
        if row and (max_age is None or now - row[0] <= max_age):
            body = unpack(row[1])
            if demand.page_ok(body, kind) and demand.saved_ok(body, kind) and demand.full_page(key, body, kind):
                return body
        return None

    def keep(self, key, body, saved, commit=True):
        if not re.fullmatch(re.escape(self.prefix) + (
            r'(?:\?created=[0-9TZ:.-]+&per_page=100&page=[1-9][0-9]*|'
            r'/[0-9]+(?:/jobs\?(?:via=graphql|filter=all&per_page=100&page=[1-9][0-9]*))?#attempt=[1-9][0-9]*)'), key):
            raise ValueError('invalid CI receipt key')
        if any(not demand.is_count(j.get('id')) for j in body.get('jobs', [])):
            raise ValueError('job without an id')
        old = self.db.execute('SELECT saved,body FROM ci_page WHERE repo=? AND key=?', (self.repo, key)).fetchone()
        if old and old[0] > saved:
            return
        small = project(body)
        if old and old[0] == saved and unpack(old[1]) == small:
            return
        if old:
            before = unpack(old[1])
            if 'workflow_runs' in before:
                # A refresh can move a row to a different page or replace its attempt. Keep the older evidence.
                current = {(r['id'], r.get('run_attempt')) for r in small['workflow_runs']}
                for r in before['workflow_runs']:
                    if (r['id'], r.get('run_attempt')) not in current:
                        self.keep(f'{self.prefix}/{r["id"]}#attempt={r.get("run_attempt") or 1}', r, old[0], False)
                if before['total_count'] > small['total_count']:
                    small['expected'] = before['total_count']
                if 'expected' in before:
                    small['expected'] = max(before['expected'], small.get('expected', 0))
            elif 'jobs' in before:
                if not {j.get('id') for j in before['jobs']} <= {j.get('id') for j in small['jobs']}:
                    return
            elif before.get('conclusion') and not small.get('conclusion'):
                return
        self.db.execute('INSERT OR REPLACE INTO ci_page VALUES(?,?,?,?)', (self.repo, key, saved, pack(small)))
        if commit:
            self.db.commit()   # before cache replacement, never hold the ledger lock across a network call

    def seed(self, cache):
        bad = 0
        for i, path in enumerate(Path(cache).glob('*.json')):
            try:
                doc = json.loads(path.read_bytes())
                key, body, saved = doc['key'], doc['body'], doc['saved']
                if not key.startswith((self.prefix + '?created=', self.prefix + '/')):
                    continue
                kind = 'workflow_runs' if '?created=' in key else 'checkruns' if '?via=graphql' in key else (
                    'jobs' if '/jobs?' in key else 'run')
                if doc['v'] != demand.FORMAT or not 0 < saved <= time.time() + 60 or not demand.page_ok(body, kind):
                    raise ValueError
                if kind == 'checkruns' and any(map(demand.maybe_queued, body['jobs'])):
                    continue   # an old batch page, not a damaged one: its run is open until `demand` reads it by REST
                if not demand.saved_ok(body, kind):
                    raise ValueError
                self.keep(key, body, saved, False)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                bad += 1
            if i % 200 == 0:
                self.db.commit()
        self.db.commit()
        return bad

    def pages(self):
        for key, blob in self.db.execute('SELECT key,body FROM ci_page WHERE repo=?', (self.repo,)):
            yield key, {'v': demand.FORMAT, 'key': key, 'body': unpack(blob)}

    def transition(self, day, status, missing, holes, incomplete):
        before = self.db.execute('SELECT status,missing,holes,incomplete FROM ci_day WHERE repo=? AND day=?',
                                 (self.repo, day)).fetchone()
        if before and before[0] == 'lost' and status == 'open':
            status = 'lost'
        after = status, missing, holes, incomplete
        if before != after:
            self.db.execute('INSERT OR REPLACE INTO ci_day VALUES(?,?,?,?,?,?)', (self.repo, day, *after))
            self.db.execute('INSERT INTO ci_transition VALUES(?,?,?,?,?,?,?)', (self.repo, day, time.time(), *after))

    def publish(self, intervals, runs, rows, bad):
        ledger, now = self.ledger, int(time.time())
        by_day = collections.defaultdict(list)
        for run, changes in runs:
            by_day[str(run['at'].date())].append((run, changes))
        milestones = {row['change']: row['milestones'] for row in rows}
        for day, window in sorted(intervals.items()):
            start = int(scorecard.day_start(dt.date.fromisoformat(day)).timestamp())
            stats = dict(window, rows=0, incomplete=0, bad=bad)
            with self.db:
                self.db.execute('DELETE FROM ci_retry WHERE repo=? AND day=?', (self.repo, day))
                for run, changes in by_day[day]:
                    rid = int(run['id'])
                    ledger.add(stats, 'runs')
                    ledger.add(stats, 'rows')
                    ledger.add(stats, 'retries', run['attempts'] - 1)
                    ledger.add(stats, 'incomplete', int(run['no_jobs']))
                    ledger.add(stats, 'unknownResult', run['unknown'])
                    if run['refresh']:
                        self.db.execute('INSERT OR REPLACE INTO ci_retry VALUES(?,?,?,?)',
                                        (self.repo, rid, day, max(run['attempts'], run['observed_attempt'])))
                    # Jobs whose run time is not known yet are rows too: the ledger keeps a fuller bucket, which would
                    # be the one that counted their waiting as run time.
                    for metric in ('rows', 'jobs', 'cancelled', 'unknownRunTime') if run['maybe_queued'] else ():
                        ledger.add(stats, metric, run['maybe_queued'])
                    for job in run['jobs'].values():
                        ledger.add(stats, 'rows')
                        ledger.add(stats, 'jobs')
                        if job['result'] == 'cancelled':
                            ledger.add(stats, 'cancelled')
                        if job['pool'] is None:
                            ledger.add(stats, 'unknownPool')
                        if not job['ran']:
                            if job['result'] != 'skipped':
                                ledger.add(stats, 'neverStarted')
                        elif job['start']:
                            ledger.metric(stats, 'seconds', max(0, (job['done'] - job['start']).total_seconds()))
                            if job['made']:
                                ledger.metric(stats, 'waitedS', max(0, (job['start'] - job['made']).total_seconds()))
                            else:
                                ledger.add(stats, 'unknownQueue')
                    for change in changes:
                        m = milestones[change]
                        self.db.execute(
                            'INSERT INTO ci_delivery VALUES(?,?,?,?,?,?) ON CONFLICT DO UPDATE SET '
                            'merged=coalesce(excluded.merged,merged),released=coalesce(excluded.released,released),'
                            'verified=coalesce(excluded.verified,verified)',
                            (self.repo, rid, change, m['merged'], m['released'], m['verified']))
                stored = ledger.replace_hour(self.db, self.repo, 'ci', start, 'day', stats, now)
                missing, holes = stats['missing'], stats['holes'] + int(not stored) + bad
                status = 'open' if missing or holes or stats['incomplete'] else 'complete'
                self.transition(day, status, missing, holes, stats['incomplete'])
                if status == 'open':
                    ledger.record_gap(self.db, self.repo, 'ci', 'ci-incomplete', start, start + 86399)
                else:
                    self.db.execute("DELETE FROM gaps WHERE host=? AND source='ci' AND reason='ci-incomplete' AND start=?",
                                    (self.repo, start))
        with self.db:
            latest, = self.db.execute('SELECT max(saved) FROM ci_page WHERE repo=?', (self.repo,)).fetchone()
            ledger.register_expected(self.db, self.repo, 'ci', now)
            if latest:
                ledger.record_heartbeat(self.db, self.repo, 'ci', int(latest), not runs and bool(intervals)
                                        and all(not w['holes'] and not w['missing'] for w in intervals.values()))
                if runs:
                    self.db.execute("UPDATE expected SET last_seen=? WHERE host=? AND source='ci'",
                                    (int(latest), self.repo))

    def fleet(self, stream, host):
        """Read journalctl -t fork-github -o json. The journal cursor identifies a receipt across overlapping exports."""
        days, bad = set(), 0
        with self.db:
            for line in stream:
                try:
                    record = json.loads(line)
                    data = json.loads(record['MESSAGE'])
                    if data.get('u') not in ('fleet', 'schedule-kick'):
                        continue
                    receipt = self.ledger.token(record['__CURSOR'])
                    day = int(data['t']) // 86400 * 86400
                    if not receipt or not 0 < day <= time.time():
                        raise ValueError
                    if data['k'] == 'rest-304-summary':
                        metric, n = 'free', data['total']
                    elif data['k'] == 'dispatch-error':
                        metric, n = 'dispatchErrors', 1
                    elif data['k'] == 'rest':
                        status = data['status']
                        metric, n = ('free' if status == 304 else 'httpErrors' if status >= 400 else
                                     'heartbeats' if data.get('route') == 'heartbeat' else 'calls'), 1
                    else:
                        continue
                    if not demand.is_count(n) or n > 2**31:
                        raise ValueError
                    if self.db.execute('INSERT OR IGNORE INTO ci_fleet VALUES(?,?,?,?,?)',
                                       (host, receipt, day, metric, n)).rowcount:
                        days.add(day)
                except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
                    bad += 1
            for day in days:
                stats = dict(self.db.execute('SELECT metric,sum(n) FROM ci_fleet WHERE host=? AND day=? GROUP BY metric',
                                             (host, day)))
                stats['rows'] = sum(stats.values())
                stats['counted'] = sum(stats.get(k, 0) for k in ('calls', 'heartbeats', 'httpErrors'))
                self.ledger.replace_hour(self.db, host, 'fleet', day, 'day', stats, time.time())
        return bad


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lib', required=True, help="trusted Gardener installation's lib directory")
    parser.add_argument('--ledger', required=True)
    modes = parser.add_subparsers(dest='mode', required=True)
    for name in ('demand', 'scorecard'):
        modes.add_parser(name, add_help=False)
    enrich = modes.add_parser('enrich')
    enrich.add_argument('--config', required=True)
    enrich.add_argument('--cache', required=True)
    enrich.add_argument('--share-file', required=True)
    enrich.add_argument('--max-requests', type=int, default=2000)
    enrich.add_argument('--max-wait', type=int, default=demand.MAX_WAIT)
    seed = modes.add_parser('seed')
    seed.add_argument('--cache', required=True)
    seed.add_argument('--config', required=True)
    lost = modes.add_parser('lost', help='mark a confirmed irrecoverable day, keeping the open gap')
    lost.add_argument('--config', required=True)
    lost.add_argument('--day', required=True, type=dt.date.fromisoformat)
    modes.add_parser('fleet').add_argument('--host', required=True)
    args, rest = parser.parse_known_args(argv)
    if rest and args.mode not in ('demand', 'scorecard'):
        parser.error('unexpected arguments')
    sys.path.insert(0, os.path.abspath(args.lib))
    from gardener import ledger
    scorecard.state_folder(args.ledger, ())
    with contextlib.closing(ledger.database(args.ledger)) as db:
        history = History(ledger, db)
        if args.mode == 'enrich':
            return history.enrich(args)
        if args.mode == 'demand':
            return demand.main(rest, history)
        if args.mode == 'scorecard':
            return scorecard.main(rest, history)
        if args.mode == 'fleet':
            bad = history.fleet(sys.stdin, args.host)
        else:
            history.begin(scorecard.read_config(args.config)['repo'])
            if args.mode == 'lost':
                with db:
                    row = db.execute("SELECT missing,holes,incomplete FROM ci_day WHERE repo=? AND day=? AND status='open'",
                                     (history.repo, str(args.day))).fetchone()
                    if not row:
                        raise ValueError('only an open gap can be marked lost')
                    history.transition(str(args.day), 'lost', *row)
                return 0
            bad = history.seed(args.cache)
        if bad:
            print(f'INCOMPLETE: {bad} unreadable receipts', file=sys.stderr)
            return 3
        return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, sqlite3.Error, zlib.error, ImportError) as exc:
        print(f'ci history: {scorecard.shown(exc)}', file=sys.stderr)
        sys.exit(2)
