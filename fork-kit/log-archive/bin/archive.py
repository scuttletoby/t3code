#!/usr/bin/env python3
"""Local receipt consumer. No paths or payloads on stdout or stderr."""
import argparse
import datetime as dt
import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import time
import zlib
from contextlib import closing
from pathlib import Path

DAY = 86400000
HEARTBEAT_TOLERANCE = 180000
RESERVE = 8 * 2**30
# Logs rotate at about 10 MiB. A tail this long means the writer no longer seals or rotates it.
STUCK = 256 * 2**20
BATCH = 256
KINDS = ('provider', 'trace')
WAITING = 'waiting-for-first-writer'
FIELDS = 'seq,stream,generation,kind,pin,lo,hi,reason,at,mtime'
PRODUCER_SCHEMA = (
    'CREATE TABLE IF NOT EXISTS pins(id TEXT PRIMARY KEY, stream TEXT, pos INTEGER DEFAULT 0, reason TEXT)',
    """CREATE TABLE IF NOT EXISTS receipts(
         seq INTEGER PRIMARY KEY, stream TEXT, generation INTEGER, kind TEXT, pin TEXT,
         lo INTEGER, hi INTEGER, reason TEXT, at INTEGER, mtime INTEGER, ack INTEGER DEFAULT 0, published TEXT,
         UNIQUE(stream,generation))""",
    'CREATE INDEX IF NOT EXISTS waiting ON receipts(pin) WHERE ack=0',
    'CREATE TABLE IF NOT EXISTS days(kind TEXT, day TEXT, first INTEGER, last INTEGER, writes INTEGER, PRIMARY KEY(kind,day))',
    'CREATE TABLE IF NOT EXISTS beats(kind TEXT PRIMARY KEY, at INTEGER, running INTEGER)',
    'CREATE TABLE IF NOT EXISTS gaps(kind TEXT, since INTEGER, until INTEGER, reason TEXT)',
    'PRAGMA user_version=1',
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory(
 seq INTEGER PRIMARY KEY, stream TEXT, generation INTEGER, kind TEXT, pin TEXT,
 lo INTEGER, hi INTEGER, reason TEXT, at INTEGER, mtime INTEGER,
 digest TEXT, compressed INTEGER, expired INTEGER DEFAULT 0, UNIQUE(stream,generation));
CREATE TABLE IF NOT EXISTS history(day TEXT PRIMARY KEY, state TEXT);
PRAGMA user_version=1;
"""


def date(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date().isoformat()


def private(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_private(folder)


def check_private(folder):
    s = folder.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_mode & 0o077 or s.st_uid != os.getuid():
        raise ValueError('unsafe directory')


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def regular(file):
    s = file.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid():
        raise ValueError('unsafe file')
    return s


def producer(queue):
    check_private(queue)
    source = queue / 'producer.sqlite'
    try:
        source.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        pass
    info = regular(source)
    if info.st_nlink != 1:
        raise ValueError('unsafe producer link')
    if stat.S_IMODE(info.st_mode) != 0o600:
        source.chmod(0o600)
    db = sqlite3.connect(source.as_uri() + '?mode=rw', uri=True, timeout=1)
    try:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 0:
            if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
                raise ValueError('producer requires WAL')
            with db:
                db.execute('BEGIN IMMEDIATE')
                # Another provisioner or an older writer may have won the lock.
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if version == 0:
                    for statement in PRODUCER_SCHEMA:
                        db.execute(statement)
                    version = db.execute('PRAGMA user_version').fetchone()[0]
        if version != 1:
            raise ValueError('unknown source schema')
        return db
    except BaseException:
        db.close()
        raise


def check(file):
    h = hashlib.sha256()
    with gzip.open(file, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def pin_path(queue, row):
    if not re.fullmatch(r'[0-9]+-[0-9]+-[0-9]+', row['pin']):
        raise ValueError('invalid pin')
    return queue / (row['pin'] + '.pin')


def publish(queue, row, out, expected):
    """Read exactly one sealed range through one fd. Never replace a final name."""
    h = hashlib.sha256()
    part = out.with_suffix('.part')
    part.unlink(missing_ok=True)
    try:
        with os.fdopen(os.open(pin_path(queue, row), os.O_RDONLY | os.O_NOFOLLOW), 'rb') as src:
            s = os.fstat(src.fileno())
            if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid()
                    or not row['pin'].startswith(f'{s.st_dev}-{s.st_ino}-')
                    or not 0 <= row['lo'] < row['hi'] <= s.st_size):
                raise ValueError('invalid range')
            src.seek(row['lo'])
            left = row['hi'] - row['lo']
            with part.open('xb') as f:
                with gzip.GzipFile('', 'wb', compresslevel=3, fileobj=f, mtime=0) as z:
                    while left:
                        block = src.read(min(left, 1024 * 1024))
                        if not block:
                            raise EOFError
                        h.update(block)
                        z.write(block)
                        left -= len(block)
                f.flush()
                os.fsync(f.fileno())
        digest = h.hexdigest()
        if (expected and digest != expected) or check(part) != digest:
            raise ValueError('failed round trip')
        try:
            os.link(part, out)
        except FileExistsError:
            regular(out)
            if check(out) != digest:
                raise ValueError('conflicting object')
        sync(out.parent)
        return digest, regular(out).st_size
    finally:
        part.unlink(missing_ok=True)


def writer_problem(db, queue, kind, now):
    if (queue / (kind + '.outage')).exists():
        return 'outage'
    beat = db.execute('SELECT at,running FROM beats WHERE kind=?', (kind,)).fetchone()
    if beat is None:
        return WAITING
    if not beat[1] or not 0 <= now - beat[0] <= HEARTBEAT_TOLERANCE:
        return 'outage'
    return None


def health(queue, root):
    # A failed open cannot update SQLite. Never let a cached idle report
    # mask an outage between collector runs.
    now = int(time.time() * 1000)
    check_private(queue)
    source = queue / 'producer.sqlite'
    regular(source)
    db = sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=1)
    try:
        if db.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('unknown source schema')
        down = [kind for kind in KINDS if writer_problem(db, queue, kind, now) == 'outage']
    finally:
        db.close()
    dst = sqlite3.connect((root / 'inventory.sqlite').as_uri() + '?mode=ro', uri=True)
    try:
        row = dst.execute('SELECT state FROM history ORDER BY day DESC LIMIT 1').fetchone()
        result = json.loads(row[0])
    finally:
        dst.close()
    if not 0 <= now - result['at'] < 600000:
        result.update(ok=False, stale=True)
    if down:
        result.update(ok=False, outage=True)
        result['streams'].update(dict.fromkeys(down, 'outage'))
        result['incomplete'] = sorted(set(result['incomplete']) | {date(now)})
    return result


def report(db, queue, now):
    today = date(now)
    dates = {date(now - i * DAY) for i in range(30)}
    gaps = set()
    states = {}
    for kind in KINDS:
        days = {
            r['day']: r
            for r in db.execute('SELECT * FROM days WHERE kind=? AND day>=?', (kind, min(dates)))
        }
        for start, end in db.execute(
            'SELECT since,until FROM gaps WHERE kind=? AND until>=?', (kind, now - 30 * DAY)
        ):
            gaps.update(d for d in dates if date(start) <= d <= date(end))
        for d in dates:
            r = days.get(d)
            # The first heartbeat after midnight creates today's row. Check it below.
            if d == today and r is None:
                continue
            if (
                not r
                or r['first'] % DAY > HEARTBEAT_TOLERANCE
                or (d != today and r['last'] % DAY < DAY - HEARTBEAT_TOLERANCE)
            ):
                gaps.add(d)
        state = writer_problem(db, queue, kind, now)
        if state or (today not in days and now % DAY > HEARTBEAT_TOLERANCE):
            states[kind] = state or 'outage'
            gaps.add(today)
        elif db.execute("SELECT 1 FROM receipts WHERE kind=? AND reason='rotate' AND at>=? LIMIT 1",
                        (kind, now - now % DAY)).fetchone():
            states[kind] = 'rotating'
        elif today in days and days[today]['writes']:
            states[kind] = 'no-rotations'
        else:
            states[kind] = 'no-workload'
    for row in db.execute("""SELECT p.day FROM days p LEFT JOIN days t ON p.day=t.day AND t.kind='trace'
                           WHERE p.kind='provider' AND p.writes>0 AND coalesce(t.writes,0)=0
                           AND p.day>=?""", (min(dates),)):
        gaps.add(row['day'])
    return states, gaps


def legacy(home):
    # Old index keys contain only hashes. Count presence, never assert completeness.
    root = home / '.local/share/t3-log-archive'
    index = home / '.local/state/t3-log-archive/archived.sha256'
    keys = set(index.read_text().split()) if index.exists() else set()
    found = set()
    for kind in KINDS:
        for folder in (root / kind).glob('*'):
            if folder.is_symlink() or not folder.is_dir():
                continue
            with os.scandir(folder) as files:
                for f in files:
                    if f.name.endswith('.zst') and f.is_file(follow_symlinks=False):
                        found.add(f.name.split('.')[-2])
    return {'legacyIndexed': len(keys), 'legacyMissing': sum(k[:12] not in found for k in keys)}


def run_legacy(command):
    try:
        status = subprocess.run(command, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return status.returncode == 0
    except OSError:
        return False


def run(home, queue, root, audit=False, fallback=None):
    private(root)
    with (root / 'collector.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with closing(producer(queue)) as db, closing(sqlite3.connect(root / 'inventory.sqlite')) as dst:
                return collect(home, queue, root, audit, db, dst, fallback)
        except sqlite3.OperationalError as error:
            # Extended result codes keep the primary SQLite code in the low byte.
            code = getattr(error, 'sqlite_errorcode', None)
            if code is None:  # Python before 3.11
                if str(error) not in ('database is locked', 'database table is locked'):
                    raise
            elif (code & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            # Keep the last complete report. A scheduled pass can resume at
            # either commit boundary, but a partial audit cannot certify health.
            return {'ok': False, 'busy': True}


def collect(home, queue, root, audit, db, dst, fallback):
    now = int(time.time() * 1000)
    db.row_factory = dst.row_factory = sqlite3.Row
    version = dst.execute('PRAGMA user_version').fetchone()[0]
    if version not in (0, 1):
        raise ValueError('unknown inventory schema')
    if not version:
        dst.executescript(SCHEMA)
    for kind in KINDS:
        private(root / kind)
    sync(root)
    states, gaps = report(db, queue, now)
    pressure = any(shutil.disk_usage(d).free < RESERVE for d in (root, queue))
    errors = pending = copied = 0
    # Reconcile the independent index with actual directory entries every run.
    # Skip per-object stat and decompression for healthy old generations until audit.
    db.execute('ATTACH DATABASE ? AS saved', (str(root / 'inventory.sqlite'),))
    db.execute('CREATE TEMP TABLE work(seq INTEGER PRIMARY KEY)')
    changes = ' OR '.join(f'r.{f} IS NOT i.{f}' for f in FIELDS.split(','))
    if db.execute(f"""SELECT 1 FROM receipts r JOIN saved.inventory i ON i.seq=r.seq
                       WHERE {changes} OR (r.ack AND r.published IS NOT i.digest) LIMIT 1""").fetchone():
        raise ValueError('conflicting receipt')
    count, highest = db.execute('SELECT count(*),coalesce(max(seq),0) FROM receipts').fetchone()
    if count != highest or db.execute('SELECT 1 FROM saved.inventory WHERE seq>? LIMIT 1',
                                      (highest,)).fetchone():
        raise ValueError('receipt hole')
    with db:
        db.execute("""INSERT INTO work SELECT r.seq FROM receipts r LEFT JOIN saved.inventory i
                      ON i.seq=r.seq WHERE NOT r.ack OR i.seq IS NULL OR
                      (i.kind='trace' AND NOT i.expired AND i.at<?)""", (now - 30 * DAY,))
        for kind in KINDS:
            with os.scandir(root / kind) as files:
                names = {f.name for f in files if f.is_file(follow_symlinks=False)}
            rows = dst.execute('SELECT seq,expired FROM inventory WHERE kind=? AND hi>lo', (kind,))
            db.executemany('INSERT OR IGNORE INTO work VALUES(?)',
                           ((seq,) for seq, expired in rows
                            if (audit and not expired) or (f'{seq}.gz' in names) == bool(expired)))
    held = set()
    # Read in pages. Never hold a producer transaction across compression.
    last = 0
    while True:
        batch = db.execute("""SELECT r.* FROM work w JOIN receipts r ON w.seq=r.seq
                            WHERE w.seq>? ORDER BY w.seq LIMIT 512""", (last,)).fetchall()
        if not batch:
            break
        for row in batch:
            seq = last = row['seq']
            if row['kind'] not in KINDS:
                raise ValueError('invalid kind')
            facts = tuple(row[k] for k in FIELDS.split(','))
            known = dst.execute('SELECT * FROM inventory WHERE seq=?', (seq,)).fetchone()
            digest = known['digest'] if known else row['published']
            out = root / row['kind'] / (str(seq) + '.gz')
            try:
                if not known and row['ack'] and row['hi'] > row['lo']:
                    # Rebuild a lost inventory only from a producer-confirmed hash.
                    if row['kind'] == 'trace' and row['at'] < now - 30 * DAY:
                        size = 0
                    else:
                        size = regular(out).st_size
                        if check(out) != digest:
                            raise ValueError('digest mismatch')
                    with dst:
                        dst.execute('INSERT INTO inventory VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0)',
                                    (*facts, digest, size))
                    known = dst.execute('SELECT * FROM inventory WHERE seq=?', (seq,)).fetchone()
                if known and row['kind'] == 'trace' and (known['expired'] or
                                                         row['at'] < now - 30 * DAY):
                    if not known['expired']:
                        with dst:
                            dst.execute('UPDATE inventory SET expired=1 WHERE seq=?', (seq,))
                    out.unlink(missing_ok=True)
                elif row['hi'] != row['lo']:
                    if not known or not out.exists():
                        if pressure or copied >= BATCH:
                            held.add(row['pin'])
                            pending += 1
                            gaps.add(date(row['mtime']))
                            continue
                        if shutil.disk_usage(root).free < RESERVE + row['hi'] - row['lo']:
                            pressure = True
                            gaps.add(date(row['mtime']))
                            held.add(row['pin'])
                            pending += 1
                            continue
                        copied += 1
                        digest, size = publish(queue, row, out, digest)
                    else:
                        s = regular(out)
                        if s.st_size != known['compressed'] or (
                                (audit or not row['ack']) and check(out) != known['digest']):
                            raise ValueError('damaged object')
                else:
                    digest, size = None, 0
                if not known:
                    with dst:
                        dst.execute('INSERT INTO inventory VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0)',
                                    (*facts, digest, size))
                if not row['ack']:
                    with db:
                        db.execute('UPDATE receipts SET ack=1,published=? WHERE seq=?', (digest, seq))
            except (OSError, EOFError, ValueError, zlib.error):
                errors += 1
                held.add(row['pin'])
                gaps.add(date(row['mtime']))
    if db.execute('SELECT count(*) FROM (SELECT stream FROM receipts GROUP BY stream '
                  'HAVING min(generation)<>1 OR count(*)<>max(generation))').fetchone()[0]:
        errors += 1
    # Wait until the writer has actually unlinked its last ring name. An open
    # or unacknowledged range must survive a crash between any of these steps.
    for row in db.execute("""SELECT id AS pin,pos,reason FROM pins
            WHERE NOT EXISTS (SELECT 1 FROM receipts WHERE pin=pins.id AND ack=0)""").fetchall():
        if row['pin'] in held:
            continue
        pin = pin_path(queue, row)
        try:
            s = regular(pin)
        except FileNotFoundError:
            # Replay a crash after a fully acknowledged retirement unlinked the pin.
            if row['reason'] != 'evict':
                errors += 1
                continue
        else:
            if s.st_nlink > 1:
                continue
            if (row['reason'] != 'evict' or s.st_size != row['pos']
                    or not row['pin'].startswith(f'{s.st_dev}-{s.st_ino}-')):
                errors += 1
                continue
            pin.unlink()
            sync(queue)
        with db:
            db.execute('DELETE FROM pins WHERE id=?', (row['pin'],))
    # A log that was never sealed has a pin but no row, and its stream still looks alive.
    sealed = dict(db.execute('SELECT id,pos FROM pins').fetchall())
    stuck = 0
    for pin in queue.glob('*.pin'):
        try:
            info = pin.lstat()
            stuck += info.st_size - sealed.get(pin.stem, 0) > STUCK
            # No log name and no row: only the writer's next seal can still save these bytes.
            errors += info.st_nlink == 1 and info.st_size > 0 and pin.stem not in sealed
        except FileNotFoundError:
            pass
    count, total = dst.execute('SELECT count(*),coalesce(sum(hi-lo),0) FROM inventory').fetchone()
    old = legacy(home)
    recent = db.execute("SELECT 1 FROM gaps WHERE since>? AND reason!='outage' LIMIT 1",
                        (now - 600000,)).fetchone()
    # One pass copies a limited number of objects. A backlog that shrinks is catching up, not
    # broken. One that does not shrink fails, and an audit needs all of it.
    previous = dst.execute('SELECT state FROM history ORDER BY day DESC LIMIT 1').fetchone()
    before = json.loads(previous[0]) if previous else {}
    draining = bool(copied and not audit and pending
                    and (not before.get('pending') or pending < before['pending']))
    ok = not (errors or (pending and not draining) or pressure or recent or stuck
              or old['legacyMissing'] or 'outage' in states.values())
    result = dict(ok=ok, at=now, streams=states, incomplete=sorted(gaps), receipts=count,
                  bytes=total, errors=errors, pending=pending, draining=draining, stuck=stuck,
                  pressure=pressure, **old)
    if fallback:
        # Overlap the first healthy pass. An interrupted or failed handoff retries
        # both collectors, including after a downgrade and subsequent upgrade.
        ready = ok and not pending and WAITING not in states.values()
        if not ready or not before.get('handoff'):
            result['legacyOk'] = run_legacy(fallback)
            result['ok'] = ok and result['legacyOk']
        result['handoff'] = ready and result['ok']
    with dst:
        dst.execute('INSERT OR REPLACE INTO history VALUES(?,?)', (date(now), json.dumps(result)))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['inventory', 'provision', 'collect', 'audit', 'health'])
    parser.add_argument('--logs', type=Path, default=Path.home() / '.t3/userdata/logs')
    parser.add_argument('--legacy', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    os.umask(0o077)
    home = Path.home()
    queue = args.logs.absolute() / '.archive-v1'
    root = home / '.local/share/t3-log-archive/v2'
    fallback = args.legacy if args.action == 'collect' else None
    try:
        if args.action == 'inventory':
            result = dict(enabled=queue.is_dir(), writer=(queue / 'producer.sqlite').is_file(),
                          collector=(root / 'inventory.sqlite').is_file(),
                          logs=args.logs.is_dir(), **legacy(home))
        elif args.action == 'provision':
            queue.mkdir(mode=0o700, exist_ok=True)
            producer(queue).close()
            result = {'ok': True}
        elif args.action == 'health':
            result = health(queue, root)
        else:
            result = run(home, queue, root, args.action == 'audit', fallback)
    except (OSError, ValueError, sqlite3.Error, TypeError, KeyError) as e:
        result = {'ok': False, 'outage': True, 'error': type(e).__name__}
    if fallback and (result.get('busy') or result.get('error')):
        result['legacyOk'] = run_legacy(fallback)
    print(json.dumps(result, sort_keys=True))
    if args.action == 'collect' and result.get('busy') and result.get('legacyOk', True):
        return 0
    return 0 if result.get('ok', True) else 1


if __name__ == '__main__':
    raise SystemExit(main())
