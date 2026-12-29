"""Append-only receipts and mergeable UTC hours. Cursors and facts always commit together."""

import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import zlib
from pathlib import Path

UTC = dt.timezone.utc
SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS expected(
 host,source,since,last_seen,last_checked,zero_confirmed,
 PRIMARY KEY(host,source)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cursor(
 host,source,gen,seq,first,offset,stamp,
 PRIMARY KEY(host,source,gen)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hour(
 host,source,hour,kind,rows,stats,
 PRIMARY KEY(host,source,hour,kind)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS jobs(
 host,job,attempt,kind,started,finished,reserved,peak,waited,seconds,outcome,code,project,revision,
 PRIMARY KEY(host,job,attempt)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS agents(
 host,event,stamp,task,request,child,target,tier,model,effort,project,revision,
 PRIMARY KEY(host,event)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS gaps(
 host,source,reason,start,end,
 PRIMARY KEY(host,source,reason,start)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS previous(
 host,source,stamp,data,
 PRIMARY KEY(host,source)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS imports(
 source_id,path_hash,offset,rows,completed,stamp,
 PRIMARY KEY(source_id,path_hash)
) WITHOUT ROWID;
"""
FIELDS = set(('mb waitedS seconds peakMb needMb usedMb cpuS endMb peakAtS containersMb code availableMb agents '
              'waiting agentsMb tagged untagged chargeMb costMb owedMb otherOwedMb heldMb reserveOwedMb '
              'realOwedMb freeMb marginMb growthMb growing delayMaxMs utilization cpuUserMs cpuSystemMs '
              'majorPageFaults minorPageFaults involuntaryContextSwitches rssMb cpuPct ioWaitPct tps '
              'readBlocksPerS writeBlocksPerS diskFreeBytes dbBytes walBytes memoryBytes anonBytes oom '
              'oomKill readBytes writeBytes cpuUsec psiSomePct psiFullPct').split())
REASONS = 'memory pressure cpu cores queue class count hold command lock error unknown'.split()
FIELDS.update('refused_' + k for k in REASONS)
WORDS = 'outcome end level mode event origin lastRefusal from to signal group today rule reason provider'.split()
FLAGS = 'admit otherAdmit on reserveAdmit realAdmit gaveWay trialOnly legacy'.split()
INTERVALS = {'growth': 60, 'snapshot': 450, 'sysstat': 1200}
MAX_LINE = 16384


def _check_private_dir(root):
    st = root.lstat()
    if root.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError('ledger requires a private folder')


def database(root, read_only=False):
    """Open the private versioned SQLite ledger in WAL mode. read_only never creates or writes."""
    if str(root) == ':memory:':
        db = sqlite3.connect(':memory:', timeout=5)
        db.executescript('BEGIN IMMEDIATE;' + SCHEMA + f'PRAGMA user_version={SCHEMA_VERSION}; COMMIT;')
        return db
    root = Path(root)
    db_path = root / 'ledger.sqlite'
    if read_only:
        _check_private_dir(root)
        if not db_path.is_file() or db_path.is_symlink():
            raise FileNotFoundError(str(db_path))
        db = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=5)
        db.execute('PRAGMA busy_timeout=5000')
        ver = db.execute('PRAGMA user_version').fetchone()[0]
        if ver != SCHEMA_VERSION:
            db.close()
            raise ValueError(f'unknown ledger schema version {ver}')
        return db
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_private_dir(root)
    if db_path.is_symlink():
        raise ValueError('ledger database cannot be a symlink')
    if not db_path.exists():
        fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    else:
        st = db_path.lstat()
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError('ledger database must be private (0600)')
    db = sqlite3.connect(db_path, timeout=5)
    db.execute('PRAGMA busy_timeout=5000')
    ver = db.execute('PRAGMA user_version').fetchone()[0]
    if ver not in (0, SCHEMA_VERSION):
        db.close()
        raise ValueError(f'unknown ledger schema version {ver}')
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.executescript('BEGIN IMMEDIATE;' + SCHEMA + f'PRAGMA user_version={SCHEMA_VERSION}; COMMIT;')
    return db


def stamp(data):
    value = data.get('at', data.get('atS'))
    if value is None and 'atMs' in data:
        value = data['atMs'] / 1000
    if isinstance(value, str):
        date = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        if date.tzinfo is None:
            raise ValueError('local timestamp')
        value = date.timestamp()
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value < 32503680000:
        raise ValueError('bad timestamp')
    return int(value)


def label(x):
    return x if isinstance(x, str) and re.fullmatch('[a-zA-Z0-9._-]{1,80}', x) else 'unknown'


def join(x):
    return x if isinstance(x, str) and re.fullmatch('[a-f0-9]{16}|[a-f0-9]{24}|[a-f0-9]{40}|[a-f0-9]{64}', x) else None


def token(x):
    return hashlib.sha256(x.encode()).hexdigest()[:24] if isinstance(x, str) and x else None


def add(stats, name, value=1):
    stats[name] = stats.get(name, 0) + value


def metric(stats, name, value):
    # [observations, sum, min, max, signed log2 bins (8 per octave)]. Merge by adding bin counts.
    m = stats.setdefault(name, [0, 0, value, value, {}])
    m[0] += 1
    m[1] += value
    m[2], m[3] = min(m[2], value), max(m[3], value)
    add(m[4], str(int(math.copysign(math.ceil(8 * math.log2(1 + abs(value))), value))))


def percentile(entry, q):
    """Estimate quantile q in [0, 1] from a metric entry [count, sum, min, max, bins]."""
    count, _total, lo, hi, bins = entry
    if count <= 0:
        return None
    if count == 1 or not bins:
        return lo if q <= 0 else hi
    target = max(1, math.ceil(q * count))
    seen = 0
    for key, n in sorted(((int(k), v) for k, v in bins.items()), key=lambda pair: pair[0]):
        seen += n
        if seen >= target:
            if key == 0:
                val = 0.0
            else:
                mag = (2.0 ** (abs(key) / 8.0)) - 1.0
                val = mag if key > 0 else -mag
            return max(lo, min(hi, val))
    return hi


def register_expected(db, host, source, now):
    """Persist an expected (host, source) pair even if later dropped from config."""
    db.execute(
        'INSERT OR IGNORE INTO expected(host,source,since,last_seen,last_checked,zero_confirmed) VALUES(?,?,?,NULL,NULL,0)',
        (host, source, int(now)),
    )


def record_heartbeat(db, host, source, now, zero_confirmed=False):
    """Mark a source as live-checked at `now`. Zero requires a live heartbeat with zero new events."""
    register_expected(db, host, source, now)
    db.execute(
        'UPDATE expected SET last_checked=max(coalesce(last_checked,0),?), '
        'zero_confirmed=? WHERE host=? AND source=?',
        (int(now), 1 if zero_confirmed else 0, host, source),
    )


def record_gap(db, host, source, reason, start, end):
    db.execute(
        'INSERT INTO gaps VALUES(?,?,?,?,?) ON CONFLICT DO UPDATE SET end=max(end,excluded.end)',
        (host, source, reason, int(start), int(max(start, end))),
    )


class Batch:
    def __init__(self, db, host, source):
        self.db, self.host, self.source = db, host, source
        self.key = host, source
        self.hours = {}
        self.previous = db.execute('SELECT stamp,data FROM previous WHERE host=? AND source=?', self.key).fetchone()

    def gap(self, reason, start, end):
        record_gap(self.db, self.host, self.source, reason, start, end)

    def bucket(self, at, kind):
        key = *self.key, at // 3600 * 3600, kind
        if key not in self.hours:
            old = self.db.execute('SELECT stats FROM hour WHERE host=? AND source=? AND hour=? AND kind=?', key).fetchone()
            self.hours[key] = json.loads(zlib.decompress(old[0])) if old else {}
        return self.hours[key]

    def interval(self, at, data, stats):
        if self.previous:
            then, raw = self.previous
            old = json.loads(raw)
            if at < then:
                self.gap('out-of-order', at, then)
                return
            reset = bool(data.get('reset')) or (
                'boot' in data and 'boot' in old and data.get('boot') != old.get('boot')
            )
            for k in ('cpuUsec', 'oom', 'oomKill', 'readBytes', 'writeBytes'):
                if k in data and k in old and data[k] < old[k]:
                    reset = True
            if reset or at - then > INTERVALS[self.source]:
                self.gap('reset' if reset else 'unsampled', then, at)
            else:
                for k in ('cpuUsec', 'oom', 'oomKill', 'readBytes', 'writeBytes'):
                    if k in data and k in old:
                        metric(stats, k + 'Delta', data[k] - old[k])
                while then < at:
                    stop = min(at, (then // 3600 + 1) * 3600)
                    bucket = self.bucket(then, 'all')
                    add(bucket, 'coveredS', stop - then)
                    if 'level' in old:
                        add(bucket, label(old['level']) + 'S', stop - then)
                    for k, limit in (('psiSomePct', 10), ('psiFullPct', 1), ('cpuPct', 90), ('ioWaitPct', 10)):
                        if k in old and old[k] >= limit:
                            add(bucket, k + 'HighS', stop - then)
                    then = stop
        self.previous = at, json.dumps({k: v for k, v in data.items() if k in FIELDS or k in ('level', 'boot')})

    def event(self, data):
        at = stamp(data)
        source = self.source
        kind = 'all' if source in INTERVALS or source in ('links', 'stalls', 'pressure') else label(data.get('kind'))
        stats = self.bucket(at, kind)
        if source in ('starts', 'expiry'):
            ids = [join(data.get(k)) for k in ('taskId', 'requestId', 'childThreadId', 'machine')]
            event = ids[1] or ids[0] or join(data.get('id'))
            tier, model, effort = (label(data.get(k)) for k in ('jobKind', 'model', 'effort'))
            if event:
                identity = source + ':' + event + (':' + str(at) if source == 'expiry' else '')
                if not self.db.execute('INSERT OR IGNORE INTO agents VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                                       (self.host, identity, at, *ids, tier, model, effort, join(data.get('project')),
                                        join(data.get('commit')))).rowcount:
                    return
            for k, val in zip(('task', 'request', 'child', 'target'), ids):
                if not val:
                    add(stats, 'unknown.' + k)
            for k, val in (('tier', tier), ('model', model), ('effort', effort)):
                add(stats, k + '.' + val)
        if source in ('waits', 'runs', 'shadow', 'decisions'):
            call = join(data.get('call'))
            if not call:
                add(stats, 'unknown.call')
            elif source in ('waits', 'runs'):
                wait = source == 'waits'
                raw_attempt = data.get('attempt')
                attempt = raw_attempt if type(raw_attempt) is int and raw_attempt >= 0 else 0
                key = self.host, call, attempt
                self.db.execute('INSERT OR IGNORE INTO jobs(host,job,attempt,kind) VALUES(?,?,?,?)', (*key, kind))
                if wait:
                    self.db.execute(
                        'UPDATE jobs SET kind=coalesce(kind,?),started=?,reserved=?,waited=?,outcome=? '
                        'WHERE host=? AND job=? AND attempt=?',
                        (kind, at, data.get('mb'), data.get('waitedS'), label(data.get('outcome')), *key),
                    )
                else:
                    self.db.execute(
                        'UPDATE jobs SET kind=coalesce(kind,?),finished=?,peak=?,seconds=?,code=?,project=?,revision=? '
                        'WHERE host=? AND job=? AND attempt=?',
                        (kind, at, data.get('peakMb'), data.get('seconds'), data.get('code'),
                         join(data.get('project')), join(data.get('commit')), *key),
                    )
        add(stats, 'rows')
        for k in WORDS:
            if k in data:
                add(stats, k + '.' + label(data[k]))
        for k in FLAGS:
            if isinstance(data.get(k), bool):
                add(stats, k + ('.yes' if data[k] else '.no'))
        for a, b in (('admit', 'otherAdmit'), ('reserveAdmit', 'realAdmit'), ('today', 'rule')):
            if a in data and b in data and data[a] != data[b]:
                add(stats, 'disagree')
        for k, v in data.items():
            if k in FIELDS and type(v) in (int, float) and math.isfinite(v) and -1e20 < v < 1e20:
                metric(stats, k, v)
        if source == 'links':
            for target, (ms, failed) in data['ms'].items():
                key = join(target) or 'unknown'
                metric(stats, 'link.' + key, ms)
                if failed:
                    add(stats, 'failed.' + key)
        if source in INTERVALS:
            self.interval(at, data, stats)
        if source == 'growth' and 'growthMb' not in data:
            add(stats, 'unknown.growth')
        if source == 'stalls' and data['delayMaxMs'] >= 5000:
            add(stats, 'noticeableMs', data['delayMaxMs'])

    def flush(self):
        for key, stats in self.hours.items():
            # Scorecard rule: a partial re-read can never replace a fuller saved hour/day.
            count = stats.get('rows', 0)
            changed = self.db.execute(
                'INSERT INTO hour VALUES(?,?,?,?,?,?) ON CONFLICT DO UPDATE SET '
                'rows=excluded.rows,stats=excluded.stats WHERE excluded.rows>=hour.rows',
                (*key, count, zlib.compress(json.dumps(stats, separators=(',', ':')).encode(), 1)),
            )
            if not changed.rowcount:
                raise ValueError('coverage shrank')
        if self.previous:
            self.db.execute('INSERT OR REPLACE INTO previous VALUES(?,?,?,?)', (*self.key, *self.previous))


def replace_hour(db, host, source, hour_epoch, kind, stats, now):
    """Scorecard rule for a replacement/rebuilt bucket: never replace fuller coverage with less.
    Returns True if stored, False if refused (and records a coverage-shrank gap)."""
    count = stats.get('rows', 0) if isinstance(stats, dict) else 0
    blob = zlib.compress(json.dumps(stats, separators=(',', ':')).encode(), 1)
    changed = db.execute(
        'INSERT INTO hour VALUES(?,?,?,?,?,?) ON CONFLICT DO UPDATE SET '
        'rows=excluded.rows,stats=excluded.stats WHERE excluded.rows>=hour.rows',
        (host, source, int(hour_epoch), kind, count, blob),
    )
    if not changed.rowcount:
        record_gap(db, host, source, 'coverage-shrank', int(hour_epoch), int(now))
        return False
    return True


def header(row):
    if not isinstance(row, dict) or row.get('v') != 1 or not re.fullmatch('[a-f0-9]{32}', str(row.get('gen'))):
        raise ValueError('unknown schema')
    if not all(type(row.get(k)) is int and 0 < row[k] < 2**63 for k in ('seq', 'first', 'time')):
        raise ValueError('bad sequence')
    return row['gen'], row['first'], row['time']


def read_row(f):
    line = f.readline(MAX_LINE + 1)
    if len(line) > MAX_LINE or not line.endswith(b'\n'):
        raise ValueError('torn')
    return json.loads(line)


def validate(source, data):
    if not isinstance(data, dict):
        raise ValueError('unknown record')
    stamp(data)
    for k in FIELDS | {'attempt'}:
        if k in data and data[k] is not None and not (
            type(data[k]) in (int, float) and math.isfinite(data[k]) and -1e18 <= data[k] <= 1e18
        ):
            raise ValueError('not numeric')
    if source == 'links':
        if not isinstance(data.get('ms'), dict) or not all(
            isinstance(v, list) and len(v) == 2 and type(v[0]) in (int, float) and math.isfinite(v[0])
            and 0 <= v[0] <= 1e12 and isinstance(v[1], bool)
            for v in data['ms'].values()
        ):
            raise ValueError('bad links')
    if source == 'stalls' and (
        type(data.get('delayMaxMs')) not in (float, int) or not math.isfinite(data['delayMaxMs'])
    ):
        raise ValueError('bad stall')
    return data


def _order_pieces(pieces):
    """Order generations oldest first, and within each generation strictly by (first, .ready before .open)."""
    earliest = {}
    for when, first, gen, path, st in pieces:
        if gen not in earliest or (when, first) < earliest[gen]:
            earliest[gen] = (when, first)
    return sorted(pieces, key=lambda p: (earliest[p[2]], p[2], p[1], 0 if p[3].suffix == '.ready' else 1, p[0]))


def drain(db, host, source, paths, now, hook=lambda stage: None):
    """Drain a bounded set oldest first, possibly spanning UTC days. Never skip past a hole in a generation.
    Returns dict(ingested, files_acknowledged, gaps_seen)."""
    sealed, pieces = [], []
    ingested = 0
    gaps_seen = 0
    with db:
        db.execute('BEGIN IMMEDIATE')
        register_expected(db, host, source, now)
        batch = Batch(db, host, source)
        for path in paths:
            path = Path(path)
            try:
                with path.open('rb') as f:
                    st = os.fstat(f.fileno())
                    gen, first, when = header(read_row(f))
                pieces.append((when, first, gen, path, st))
            except FileNotFoundError:
                continue
            except (ValueError, TypeError, KeyError, RecursionError, OSError):
                mtime = int(path.stat().st_mtime) if path.exists() else int(now)
                batch.gap('empty-or-invalid', mtime, now)
                gaps_seen += 1
        for when, first, gen, path, st in _order_pieces(pieces):
            key = host, source, gen
            saved = db.execute('SELECT seq,first,offset FROM cursor WHERE host=? AND source=? AND gen=?', key).fetchone()
            seq, segment, offset = saved or (0, 0, 0)
            if seq + 1 < first:
                batch.gap('sequence-hole', when, now)
                gaps_seen += 1
                continue
            try:
                with path.open('rb') as f:
                    if not os.path.samestat(st, os.fstat(f.fileno())):
                        continue
                    if segment == first:
                        if offset > st.st_size:
                            batch.gap('shrunk', when, now)
                            gaps_seen += 1
                            continue
                        f.seek(offset)
                    last = seq if f.tell() else first - 1
                    while f.tell() < st.st_size:
                        row = read_row(f)
                        g, start, t = header(row)
                        if (g, start, row['seq']) != (gen, first, last + 1):
                            raise ValueError('nonconsecutive')
                        last += 1
                        if last > seq:
                            # Validate before mutating batch so a malformed event never leaves half a job.
                            data = validate(source, row['data'])
                            batch.event(data)
                            ingested += 1
                            seq, offset, segment, when = last, f.tell(), first, t
                    if path.suffix == '.ready' and f.tell() == st.st_size:
                        sealed.append((path, st))
            except FileNotFoundError:
                continue
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError, OSError):
                batch.gap('torn-or-invalid', when, now)
                gaps_seen += 1
            if seq > (saved or (0,))[0]:
                db.execute('INSERT OR REPLACE INTO cursor VALUES(?,?,?,?,?,?,?)', (*key, seq, segment, offset, when))
                db.execute('UPDATE expected SET last_seen=max(coalesce(last_seen,0),?) WHERE host=? AND source=?',
                           (when, host, source))
        record_heartbeat(db, host, source, now, zero_confirmed=(ingested == 0 and gaps_seen == 0))
        batch.flush()
        hook('before')
    hook('after')
    acked = 0
    for path, st in sealed:
        with contextlib.suppress(FileNotFoundError):
            current = path.lstat()
            if os.path.samestat(current, st) and current.st_size == st.st_size:
                path.unlink()
                acked += 1
    return {'ingested': ingested, 'acked': acked, 'gaps': gaps_seen}


def ingest_samples(db, host, source, gen, samples, now, hook=lambda stage: None):
    """Transactionally ingest ordered sampler rows (sysstat, snapshot) using cursor(stamp) for idempotency.
    Rows with timestamp <= cursor.stamp are skipped so re-runs never double-count."""
    ingested = 0
    with db:
        db.execute('BEGIN IMMEDIATE')
        register_expected(db, host, source, now)
        key = host, source, gen
        saved = db.execute('SELECT seq,stamp FROM cursor WHERE host=? AND source=? AND gen=?', key).fetchone()
        seq, last_stamp = saved or (0, 0)
        batch = Batch(db, host, source)
        for item in sorted(samples, key=lambda d: stamp(d)):
            data = validate(source, item)
            at = stamp(data)
            if at <= last_stamp:
                continue
            batch.event(data)
            seq += 1
            last_stamp = at
            ingested += 1
        if ingested:
            db.execute('INSERT OR REPLACE INTO cursor VALUES(?,?,?,?,?,?,?)', (*key, seq, 1, 0, last_stamp))
            db.execute('UPDATE expected SET last_seen=max(coalesce(last_seen,0),?) WHERE host=? AND source=?',
                       (last_stamp, host, source))
        record_heartbeat(db, host, source, now, zero_confirmed=(ingested == 0))
        batch.flush()
        hook('before')
    hook('after')
    return {'ingested': ingested, 'last_stamp': last_stamp}


def summarize(db):
    """Compact summary of what the ledger currently holds (for reports, checks and benchmarks)."""
    hours = db.execute('SELECT count(*), coalesce(sum(rows), 0) FROM hour').fetchone()
    jobs = db.execute('SELECT count(*), count(started), count(finished) FROM jobs').fetchone()
    agents = db.execute('SELECT count(*), count(child), count(request) FROM agents').fetchone()
    gaps = db.execute('SELECT count(*) FROM gaps').fetchone()[0]
    expected = db.execute('SELECT count(*) FROM expected').fetchone()[0]
    by_source = {
        src: {'hours': h, 'rows': r}
        for src, h, r in db.execute('SELECT source, count(*), coalesce(sum(rows), 0) FROM hour GROUP BY source')
    }
    return {
        'expected': expected,
        'hours': hours[0],
        'rows': hours[1],
        'jobs': {'total': jobs[0], 'withWait': jobs[1], 'withRun': jobs[2]},
        'agents': {'total': agents[0], 'withChild': agents[1], 'withRequest': agents[2]},
        'gaps': gaps,
        'bySource': by_source,
    }
