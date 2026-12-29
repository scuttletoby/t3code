"""Collectors, bounded system samplers (sysstat + cgroup/disk/DB/WAL snapshots), health checks, and rescued importer."""

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import time
from pathlib import Path

from gardener import ledger

DEFAULT_LEDGER_DIR = '~/.local/state/measurement-history'
OUTBOX_SOURCES = (
    'runs', 'waits', 'growth', 'decisions', 'shadow', 'tiny', 'pressure',
    'starts', 'expiry', 'links', 'slots', 'stalls',
)
# Exact four rescued measured files specified in the 2026-12-26 inventory (excludes offsite-186563b0-measured.jsonl).
RESCUED_MEASURED_FILES = (
    'offsite-186563b0-measured.jsonl.1',
    'measured-from-20261221.jsonl',
    'measured.jsonl.1',
    'measured.jsonl',
)
SA_FILE_RE = re.compile(r'^sa(\d{2}|\d{8})$')


def disk_free_bytes(path):
    """Available bytes for this user (statvfs f_bavail * f_frsize), or None on error."""
    try:
        vfs = os.statvfs(os.path.expanduser(str(path)))
        return vfs.f_bavail * vfs.f_frsize
    except OSError:
        return None


def _read_text(path, limit=65536):
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            return f.read(limit)
    except OSError:
        return None


def _parse_psi(text):
    """Parse /proc/pressure/* -> (some avg10, full avg10) or (None, None)."""
    if not text:
        return None, None
    some = full = None
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        kind = parts[0]
        for tok in parts[1:]:
            if tok.startswith('avg10='):
                try:
                    val = float(tok.split('=', 1)[1])
                except ValueError:
                    continue
                if kind == 'some':
                    some = val
                elif kind == 'full':
                    full = val
    return some, full


def _parse_kv_ints(text):
    out = {}
    if not text:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            try:
                out[parts[0]] = int(parts[1])
            except ValueError:
                pass
    return out


def _parse_io_stat(text):
    rbytes = wbytes = 0
    seen = False
    if not text:
        return None, None
    for line in text.splitlines():
        for tok in line.split()[1:]:
            if tok.startswith('rbytes='):
                try:
                    rbytes += int(tok.split('=', 1)[1])
                    seen = True
                except ValueError:
                    pass
            elif tok.startswith('wbytes='):
                try:
                    wbytes += int(tok.split('=', 1)[1])
                    seen = True
                except ValueError:
                    pass
    return (rbytes, wbytes) if seen else (None, None)


def _db_wal_bytes(paths):
    """Sum (dbBytes, walBytes) across existing SQLite DB paths (plus their -wal sidecars)."""
    db_total = wal_total = 0
    seen_db = seen_wal = False
    for raw in paths or ():
        p = Path(os.path.expanduser(str(raw)))
        try:
            st = p.lstat()
            if not p.is_symlink():
                db_total += st.st_size
                seen_db = True
        except OSError:
            pass
        wal = Path(str(p) + '-wal')
        try:
            st = wal.lstat()
            if not wal.is_symlink():
                wal_total += st.st_size
                seen_wal = True
        except OSError:
            pass
    return (db_total if seen_db else None), (wal_total if seen_wal else None)


def read_snapshot(now, disk_paths=(), db_paths=(), cgroup_path=None, proc_root='/proc', sys_root='/sys'):
    """Take one bounded system snapshot: disk free, cgroup memory/IO/OOM/CPU, PSI, boot ID, DB/WAL bytes."""
    row = {'at': int(now)}
    proc = Path(proc_root)
    boot = _read_text(proc / 'sys' / 'kernel' / 'random' / 'boot_id', 128)
    if boot and boot.strip():
        row['boot'] = boot.strip()[:64]

    # Disk free: take minimum across configured paths (worst-case headroom on host).
    frees = [b for b in (disk_free_bytes(p) for p in (disk_paths or ())) if b is not None]
    if frees:
        row['diskFreeBytes'] = min(frees)

    db_bytes, wal_bytes = _db_wal_bytes(db_paths)
    if db_bytes is not None:
        row['dbBytes'] = db_bytes
    if wal_bytes is not None:
        row['walBytes'] = wal_bytes

    # PSI: take maximum some/full avg10 across memory, cpu, io.
    psi_some = []
    psi_full = []
    for name in ('memory', 'cpu', 'io'):
        s, f = _parse_psi(_read_text(proc / 'pressure' / name, 4096))
        if s is not None:
            psi_some.append(s)
        if f is not None:
            psi_full.append(f)
    if psi_some:
        row['psiSomePct'] = round(max(psi_some), 2)
    if psi_full:
        row['psiFullPct'] = round(max(psi_full), 2)

    # Cgroup v2 memory, anon, OOM, IO, CPU counters.
    cg = None
    if cgroup_path:
        cg = Path(cgroup_path)
    else:
        self_cg = _read_text(proc / 'self' / 'cgroup', 4096) or ''
        for line in self_cg.splitlines():
            if line.startswith('0::'):
                rel = line[3:].strip().lstrip('/')
                cg = Path(sys_root) / 'fs' / 'cgroup' / rel if rel else Path(sys_root) / 'fs' / 'cgroup'
                break
    if cg is not None and cg.is_dir():
        cur = _read_text(cg / 'memory.current', 64)
        if cur and cur.strip().isdigit():
            row['memoryBytes'] = int(cur.strip())
        mstat = _parse_kv_ints(_read_text(cg / 'memory.stat', 16384))
        if 'anon' in mstat:
            row['anonBytes'] = mstat['anon']
        mevents = _parse_kv_ints(_read_text(cg / 'memory.events', 4096))
        if 'oom' in mevents:
            row['oom'] = mevents['oom']
        if 'oom_kill' in mevents:
            row['oomKill'] = mevents['oom_kill']
        rbytes, wbytes = _parse_io_stat(_read_text(cg / 'io.stat', 16384))
        if rbytes is not None:
            row['readBytes'] = rbytes
        if wbytes is not None:
            row['writeBytes'] = wbytes
        cstat = _parse_kv_ints(_read_text(cg / 'cpu.stat', 4096))
        if 'usage_usec' in cstat:
            row['cpuUsec'] = cstat['usage_usec']
    return row


def parse_sadf_json(raw_text):
    """Parse `sadf -j <safile> -- -u -b` output into ordered sample dicts (UTC timestamps + restart flags)."""
    doc = json.loads(raw_text)
    hosts = (doc.get('sysstat') or {}).get('hosts')
    if not isinstance(hosts, list):
        raise ValueError('unexpected sadf JSON')
    out = []
    for h in hosts:
        if not isinstance(h, dict):
            continue
        restarts = set()
        for r in h.get('restarts') or ():
            ts = r.get('boot') if isinstance(r, dict) else None
            if isinstance(ts, dict) and ts.get('date') and ts.get('time'):
                try:
                    t = dt.datetime.fromisoformat(f"{ts['date']}T{ts['time']}+00:00")
                    restarts.add(int(t.timestamp()))
                except ValueError:
                    pass
        prev_at = 0
        for st in h.get('statistics') or ():
            if not isinstance(st, dict):
                continue
            ts = st.get('timestamp') or {}
            if not (isinstance(ts, dict) and ts.get('date') and ts.get('time')):
                continue
            if ts.get('utc') != 1:
                # Only trust explicit UTC timestamps so DST/local offsets never skew UTC day buckets.
                continue
            try:
                at = int(dt.datetime.fromisoformat(f"{ts['date']}T{ts['time']}+00:00").timestamp())
            except ValueError:
                continue
            row = {'at': at}
            if any(prev_at < r <= at for r in restarts):
                row['reset'] = True
            prev_at = max(prev_at, at)
            for cpu in st.get('cpu-load') or ():
                if isinstance(cpu, dict) and cpu.get('cpu') == 'all':
                    idle = cpu.get('idle')
                    iowait = cpu.get('iowait')
                    if isinstance(idle, (int, float)):
                        row['cpuPct'] = round(max(0.0, min(100.0, 100.0 - float(idle))), 2)
                    if isinstance(iowait, (int, float)):
                        row['ioWaitPct'] = round(max(0.0, min(100.0, float(iowait))), 2)
                    break
            io = st.get('io')
            if isinstance(io, dict):
                if isinstance(io.get('tps'), (int, float)):
                    row['tps'] = float(io['tps'])
                reads = io.get('io-reads')
                if isinstance(reads, dict) and isinstance(reads.get('bread'), (int, float)):
                    row['readBlocksPerS'] = float(reads['bread'])
                writes = io.get('io-writes')
                if isinstance(writes, dict) and isinstance(writes.get('bwrtn'), (int, float)):
                    row['writeBlocksPerS'] = float(writes['bwrtn'])
            if len(row) > 1:
                out.append(row)
    return sorted(out, key=lambda r: r['at'])


def collect_sysstat(db, host, sysstat_dir, now, sadf='sadf', max_files=7, timeout_s=15, max_rows=5000):
    """Bounded, resumable pass over /var/log/sysstat/sa* files oldest first."""
    folder = Path(os.path.expanduser(str(sysstat_dir)))
    if not folder.is_dir():
        with db:
            db.execute('BEGIN IMMEDIATE')
            ledger.register_expected(db, host, 'sysstat', now)
            ledger.record_gap(db, host, 'sysstat', 'sysstat-missing', now, now)
        return {'ingested': 0, 'files': 0, 'error': 'sysstat directory missing'}
    if shutil.which(sadf) is None and not os.path.isfile(sadf):
        with db:
            db.execute('BEGIN IMMEDIATE')
            ledger.register_expected(db, host, 'sysstat', now)
            ledger.record_gap(db, host, 'sysstat', 'sysstat-unavailable', now, now)
        return {'ingested': 0, 'files': 0, 'error': f'{sadf} not found'}

    saved = db.execute(
        'SELECT stamp FROM cursor WHERE host=? AND source=? AND gen=?',
        (host, 'sysstat', 'sysstat'),
    ).fetchone()
    last_stamp = saved[0] if saved else 0

    candidates = []
    for entry in folder.iterdir():
        if entry.is_file() and not entry.is_symlink() and SA_FILE_RE.match(entry.name):
            try:
                mtime = int(entry.stat().st_mtime)
            except OSError:
                continue
            if mtime >= last_stamp - 3600:
                candidates.append((mtime, entry))
    candidates.sort(key=lambda pair: (pair[0], pair[1].name))
    candidates = candidates[:max_files]

    samples = []
    errors = []
    files_read = 0
    for _mtime, path in candidates:
        try:
            proc = subprocess.run(
                [sadf, '-j', str(path), '--', '-u', '-b'],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            errors.append(f'timeout:{path.name}')
            break
        except OSError as e:
            errors.append(f'oserror:{path.name}:{e.strerror}')
            break
        if proc.returncode != 0:
            errors.append(f'rc={proc.returncode}:{path.name}')
            continue
        try:
            parsed = parse_sadf_json(proc.stdout)
        except (ValueError, KeyError, TypeError):
            errors.append(f'parse:{path.name}')
            continue
        files_read += 1
        for row in parsed:
            if row['at'] > last_stamp:
                samples.append(row)
                if len(samples) >= max_rows:
                    break
        if len(samples) >= max_rows:
            break

    res = ledger.ingest_samples(db, host, 'sysstat', 'sysstat', samples, now)
    if errors:
        with db:
            db.execute('BEGIN IMMEDIATE')
            ledger.record_gap(db, host, 'sysstat', 'sysstat-error', now, now)
    return {'ingested': res['ingested'], 'files': files_read, 'error': '; '.join(errors) if errors else None}


def discover_outbox_files(outbox_dir, source, max_files=500):
    """Find `<source>.*.ready` and `<source>.*.open` files in `outbox_dir`, oldest first, bounded."""
    folder = Path(outbox_dir)
    prefix = f'{source}.'
    found = []
    for entry in folder.iterdir():
        name = entry.name
        if not name.startswith(prefix):
            continue
        if not (name.endswith('.ready') or name.endswith('.open')):
            continue
        if entry.is_symlink():
            continue
        try:
            st = entry.lstat()
        except OSError:
            continue
        found.append((st.st_mtime_ns, 0 if name.endswith('.ready') else 1, name, entry))
    found.sort()
    return [item[3] for item in found[:max_files]]


def collect_outboxes(db, hosts_cfg, now, max_files=500):
    """Drain all configured hosts/outboxes and record gaps for missing hosts/outboxes or dropped configs."""
    totals = {'ingested': 0, 'acked': 0, 'gaps': 0, 'hosts': 0}
    seen_pairs = set()
    for h in hosts_cfg or ():
        host = h.get('host') or socket.gethostname()
        totals['hosts'] += 1
        missing_host = bool(h.get('missing'))
        for ob in h.get('outboxes') or ():
            ob_dir = Path(os.path.expanduser(str(ob['dir'])))
            sources = ob.get('sources') or ()
            for source in sources:
                seen_pairs.add((host, source))
                if missing_host:
                    with db:
                        db.execute('BEGIN IMMEDIATE')
                        ledger.register_expected(db, host, source, now)
                        ledger.record_gap(db, host, source, 'host-missing', now, now)
                    totals['gaps'] += 1
                    continue
                if not ob_dir.is_dir() or ob_dir.is_symlink():
                    with db:
                        db.execute('BEGIN IMMEDIATE')
                        ledger.register_expected(db, host, source, now)
                        ledger.record_gap(db, host, source, 'outbox-missing', now, now)
                    totals['gaps'] += 1
                    continue
                files = discover_outbox_files(ob_dir, source, max_files=max_files)
                res = ledger.drain(db, host, source, files, now)
                totals['ingested'] += res['ingested']
                totals['acked'] += res['acked']
                totals['gaps'] += res['gaps']

    # Check expected-source register for sources that vanished from config.
    expected_rows = db.execute('SELECT host, source FROM expected').fetchall()
    vanished = [(h, s) for h, s in expected_rows if (h, s) not in seen_pairs and s not in ('snapshot', 'sysstat')]
    if vanished:
        with db:
            db.execute('BEGIN IMMEDIATE')
            for h, s in vanished:
                ledger.record_gap(db, h, s, 'unconfigured', now, now)
        totals['gaps'] += len(vanished)
    return totals


def _legacy_measured_event(raw):
    """Project a legacy measured.jsonl row into a ledger `runs` event, tagging legacy uncertainty."""
    out = {'legacy': True}
    at = raw.get('at')
    if isinstance(at, str) or type(at) in (int, float):
        out['at'] = at
    if isinstance(raw.get('kind'), str):
        out['kind'] = raw['kind']
    for k in ('seconds', 'peakMb', 'needMb', 'usedMb', 'cpuS', 'endMb', 'peakAtS', 'containersMb', 'code', 'attempt'):
        v = raw.get(k)
        if type(v) in (int, float):
            out[k] = v
    for k in ('end',):
        if isinstance(raw.get(k), str):
            out[k] = raw[k]
    if isinstance(raw.get('gaveWay'), bool):
        out['gaveWay'] = raw['gaveWay']
    call = raw.get('id')
    if isinstance(call, str) and re.fullmatch('[a-f0-9]{16}', call):
        out['call'] = call
    proj = ledger.token(raw.get('project') or raw.get('repo'))
    if proj:
        out['project'] = proj
    commit = raw.get('commit') or raw.get('head')
    if isinstance(commit, str) and re.fullmatch(r'[a-f0-9]{40}(?:[a-f0-9]{24})?', commit):
        out['commit'] = commit
    return out


def import_rescued_measured(source_dir, host='rescued', ledger_dir=None, dry_run=True, files=None,
                            now=None, hook=lambda stage: None):
    """Resumable importer for the rescued heavy measured.jsonl files.
    Uses .1 plus the three originals only (RESCUED_MEASURED_FILES), preserves exact line multiplicity,
    tags legacy uncertainty (legacy.yes, unknown.call, legacy-no-producer-counter gap).
    When dry_run=True (default), writes to an in-memory SQLite ledger and never touches live state."""
    t0 = time.process_time()
    now = int(time.time() if now is None else now)
    base = Path(os.path.expanduser(str(source_dir)))
    if files is None:
        selected = [base / name for name in RESCUED_MEASURED_FILES]
    else:
        selected = [Path(f) if Path(f).is_absolute() else base / f for f in files]

    missing = [str(p.name) for p in selected if not p.is_file() or p.is_symlink()]
    if missing:
        raise FileNotFoundError(f'missing rescued file(s): {", ".join(missing)}')

    # Guard against accidentally including the overlapping offsite-186563b0-measured.jsonl file.
    names = [p.name for p in selected]
    if 'offsite-186563b0-measured.jsonl' in names:
        raise ValueError('refusing overlapping offsite-186563b0-measured.jsonl; use .1 plus the three originals only')

    db = ledger.database(':memory:' if dry_run else ledger_dir)
    source_id = f'{host}:rescued-measured'
    total_rows = 0
    invalid_rows = 0
    duplicate_lines = 0
    seen_lines = {}
    first_at = None
    last_at = None
    per_file = []

    try:
        for path in selected:
            raw_bytes = path.read_bytes()
            path_hash = hashlib.sha256(path.name.encode() + b'\0' + raw_bytes[:4096]).hexdigest()[:32]
            saved = db.execute(
                'SELECT offset, rows, completed FROM imports WHERE source_id=? AND path_hash=?',
                (source_id, path_hash),
            ).fetchone()
            start_offset, prev_rows, completed = saved or (0, 0, 0)
            if completed:
                per_file.append({'file': path.name, 'rows': prev_rows, 'resumed': True, 'skipped': True})
                continue

            file_rows = 0
            offset = start_offset
            with db:
                db.execute('BEGIN IMMEDIATE')
                ledger.register_expected(db, host, 'runs', now)
                batch = ledger.Batch(db, host, 'runs')
                with path.open('rb') as f:
                    f.seek(start_offset)
                    while True:
                        line = f.readline(ledger.MAX_LINE + 1)
                        if not line:
                            break
                        offset = f.tell()
                        if len(line) > ledger.MAX_LINE or not line.endswith(b'\n'):
                            invalid_rows += 1
                            batch.gap('torn-or-invalid', now, now)
                            continue
                        if line in seen_lines:
                            duplicate_lines += 1
                        seen_lines[line] = seen_lines.get(line, 0) + 1
                        try:
                            parsed = json.loads(line)
                            ev = ledger.validate('runs', _legacy_measured_event(parsed))
                            at = ledger.stamp(ev)
                            first_at = at if first_at is None else min(first_at, at)
                            last_at = at if last_at is None else max(last_at, at)
                            batch.event(ev)
                            file_rows += 1
                            total_rows += 1
                        except (ValueError, TypeError, KeyError):
                            invalid_rows += 1
                            batch.gap('torn-or-invalid', now, now)
                if first_at is not None and last_at is not None:
                    prev_gap = db.execute(
                        'SELECT min(start), max(end) FROM gaps WHERE host=? AND source=? AND reason=?',
                        (host, 'runs', 'legacy-no-producer-counter'),
                    ).fetchone()
                    g_start = min(first_at, prev_gap[0]) if prev_gap and prev_gap[0] is not None else first_at
                    g_end = max(last_at, prev_gap[1]) if prev_gap and prev_gap[1] is not None else last_at
                    if prev_gap and prev_gap[0] is not None and g_start < prev_gap[0]:
                        db.execute(
                            'DELETE FROM gaps WHERE host=? AND source=? AND reason=?',
                            (host, 'runs', 'legacy-no-producer-counter'),
                        )
                    batch.gap('legacy-no-producer-counter', g_start, g_end)
                db.execute(
                    'INSERT OR REPLACE INTO imports VALUES(?,?,?,?,?,?)',
                    (source_id, path_hash, offset, prev_rows + file_rows, 1, now),
                )
                if last_at is not None:
                    db.execute(
                        'UPDATE expected SET last_seen=max(coalesce(last_seen,0),?) WHERE host=? AND source=?',
                        (last_at, host, 'runs'),
                    )
                batch.flush()
                hook(f'before:{path.name}')
            hook(f'after:{path.name}')
            per_file.append({'file': path.name, 'rows': prev_rows + file_rows, 'added': file_rows, 'resumed': start_offset > 0})

        summary = ledger.summarize(db)
        page_count = db.execute('PRAGMA page_count').fetchone()[0]
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        est_bytes = page_count * page_size
    finally:
        db.close()

    return {
        'dryRun': bool(dry_run),
        'files': per_file,
        'rowsAdded': total_rows,
        'invalidRows': invalid_rows,
        'duplicateLinesPreserved': duplicate_lines,
        'firstAt': first_at,
        'lastAt': last_at,
        'estimatedDbBytes': est_bytes,
        'cpuSeconds': round(time.process_time() - t0, 4),
        'summary': summary,
    }


def evaluate_health(db, ledger_dir, now, min_free_mb=256, warn_free_mb=1024, stale_hours=26, gap_window_s=86400 * 7):
    """Return a list of Gardener finding dicts (id, severity, where, text, fix)."""
    findings = []
    free = disk_free_bytes(ledger_dir)
    if free is not None:
        free_mb = free // (1 << 20)
        if min_free_mb and free_mb < min_free_mb:
            findings.append({
                'id': 'measurement-ledger.disk-full',
                'severity': 'error',
                'where': str(ledger_dir),
                'text': f'ledger filesystem has only {free_mb} MiB free (floor {min_free_mb} MiB); writes halted to avoid corruption',
                'fix': 'free space on the state filesystem before the next collection pass',
            })
        elif warn_free_mb and free_mb < warn_free_mb:
            findings.append({
                'id': 'measurement-ledger.disk-low',
                'severity': 'warn',
                'where': str(ledger_dir),
                'text': f'ledger filesystem has {free_mb} MiB free (warn under {warn_free_mb} MiB)',
                'fix': 'free space on the state filesystem',
            })

    stale_cutoff = int(now) - int(stale_hours * 3600)
    for host, source, since, last_seen, last_checked, zero_confirmed in db.execute(
        'SELECT host, source, since, last_seen, last_checked, zero_confirmed FROM expected ORDER BY host, source'
    ):
        where = f'{host}:{source}'
        if last_checked is None or last_checked < stale_cutoff:
            findings.append({
                'id': 'measurement-ledger.stale',
                'severity': 'warn',
                'where': where,
                'text': f'no live heartbeat for {where} within {stale_hours} h (last_checked={last_checked}, last_seen={last_seen})',
                'fix': 'verify the host collector timer and outbox path',
            })
        elif last_seen is None and not zero_confirmed and int(now) - since >= stale_hours * 3600:
            findings.append({
                'id': 'measurement-ledger.no-data',
                'severity': 'warn',
                'where': where,
                'text': f'{where} has never produced data and has no confirmed zero heartbeat',
                'fix': 'check the producer outbox opt-in folder and permissions',
            })

    cutoff = int(now) - int(gap_window_s)
    for host, source, reason, start, end in db.execute(
        'SELECT host, source, reason, start, end FROM gaps WHERE end >= ? ORDER BY host, source, reason, start',
        (cutoff,),
    ):
        if reason == 'legacy-no-producer-counter':
            continue
        sev = 'error' if reason in ('sequence-hole', 'coverage-shrank', 'shrunk') else 'warn'
        findings.append({
            'id': f'measurement-ledger.gap.{reason}',
            'severity': sev,
            'where': f'{host}:{source}',
            'text': f'{host}:{source} recorded gap {reason} ({start}..{end})',
            'fix': 'inspect the source outbox or host timer; preserved segments stay until fixed',
        })
    return findings


def run_pass(ledger_dir, host=None, hosts_cfg=None, sysstat_dir=None, sadf='sadf', snapshot_cfg=None,
             now=None, dry_run=False, min_free_mb=256, warn_free_mb=1024, stale_hours=26,
             max_files=500, sysstat_max_files=7, sysstat_timeout_s=15):
    """Run one bounded collector + sampler + health pass. Returns (findings, report_dict)."""
    t0 = time.process_time()
    now = int(time.time() if now is None else now)
    host = host or socket.gethostname()
    root = Path(os.path.expanduser(str(ledger_dir)))
    findings = []

    if dry_run:
        if not (root / 'ledger.sqlite').is_file():
            findings.append({
                'id': 'measurement-ledger.summary',
                'severity': 'info',
                'where': str(root),
                'text': 'dry-run: ledger does not exist yet; nothing written',
                'fix': '',
            })
            return findings, {'dryRun': True, 'exists': False, 'cpuSeconds': round(time.process_time() - t0, 4)}
        db = ledger.database(root, read_only=True)
        try:
            findings.extend(evaluate_health(db, root, now, min_free_mb, warn_free_mb, stale_hours))
            summary = ledger.summarize(db)
        finally:
            db.close()
        findings.append({
            'id': 'measurement-ledger.summary',
            'severity': 'info',
            'where': str(root),
            'text': (f"dry-run: {summary['expected']} expected sources, {summary['hours']} hour buckets, "
                     f"{summary['rows']} rows, {summary['gaps']} gaps"),
            'fix': '',
        })
        return findings, {'dryRun': True, 'summary': summary, 'cpuSeconds': round(time.process_time() - t0, 4)}

    # Check disk floor before opening/writing SQLite so disk-full never silently claims success or corrupts.
    free = disk_free_bytes(root if root.exists() else root.parent)
    if free is not None and min_free_mb and free < min_free_mb * (1 << 20):
        findings.append({
            'id': 'measurement-ledger.disk-full',
            'severity': 'error',
            'where': str(root),
            'text': f'refusing write: only {free // (1 << 20)} MiB free (floor {min_free_mb} MiB)',
            'fix': 'free space on the state filesystem; unacknowledged outbox segments stay intact',
        })
        return findings, {'diskFull': True, 'freeBytes': free, 'cpuSeconds': round(time.process_time() - t0, 4)}

    try:
        db = ledger.database(root, read_only=False)
    except (sqlite3.Error, OSError, ValueError) as e:
        findings.append({
            'id': 'measurement-ledger.write-failed',
            'severity': 'error',
            'where': str(root),
            'text': f'cannot open ledger ({type(e).__name__}: {e})',
            'fix': 'check permissions (0700 dir, 0600 db), schema version and free disk space',
        })
        return findings, {'error': str(e), 'cpuSeconds': round(time.process_time() - t0, 4)}

    try:
        outbox_res = collect_outboxes(db, hosts_cfg or (), now, max_files=max_files) if hosts_cfg else {
            'ingested': 0, 'acked': 0, 'gaps': 0, 'hosts': 0
        }
        snap_res = {'ingested': 0}
        if snapshot_cfg is not None:
            snap = read_snapshot(
                now,
                disk_paths=snapshot_cfg.get('diskPaths') or (),
                db_paths=snapshot_cfg.get('dbPaths') or (),
                cgroup_path=snapshot_cfg.get('cgroupPath'),
                proc_root=snapshot_cfg.get('procRoot', '/proc'),
                sys_root=snapshot_cfg.get('sysRoot', '/sys'),
            )
            snap_res = ledger.ingest_samples(db, host, 'snapshot', 'snapshot', [snap], now)
        sysstat_res = {'ingested': 0, 'files': 0, 'error': None}
        if sysstat_dir:
            sysstat_res = collect_sysstat(
                db, host, sysstat_dir, now, sadf=sadf, max_files=sysstat_max_files, timeout_s=sysstat_timeout_s,
            )
        findings.extend(evaluate_health(db, root, now, min_free_mb, warn_free_mb, stale_hours))
        summary = ledger.summarize(db)
    except (sqlite3.Error, OSError, ValueError) as e:
        findings.append({
            'id': 'measurement-ledger.write-failed',
            'severity': 'error',
            'where': str(root),
            'text': f'collection failed ({type(e).__name__}: {e}); unacknowledged segments kept',
            'fix': 'check disk space and ledger health',
        })
        return findings, {'error': str(e), 'cpuSeconds': round(time.process_time() - t0, 4)}
    finally:
        db.close()

    db_bytes, wal_bytes = _db_wal_bytes([root / 'ledger.sqlite'])
    cpu_s = round(time.process_time() - t0, 4)
    total_ingested = outbox_res['ingested'] + snap_res['ingested'] + sysstat_res['ingested']
    findings.append({
        'id': 'measurement-ledger.summary',
        'severity': 'info',
        'where': str(root),
        'text': (f"drained {total_ingested} rows (outbox={outbox_res['ingested']}, snap={snap_res['ingested']}, "
                 f"sysstat={sysstat_res['ingested']}), acked {outbox_res['acked']} segments, "
                 f"{summary['hours']} hour buckets, {summary['rows']} total rows, "
                 f"db={(db_bytes or 0) + (wal_bytes or 0)} B in {cpu_s:.3f}s CPU"),
        'fix': '',
    })
    return findings, {
        'outbox': outbox_res,
        'snapshot': snap_res,
        'sysstat': sysstat_res,
        'summary': summary,
        'dbBytes': db_bytes or 0,
        'walBytes': wal_bytes or 0,
        'cpuSeconds': cpu_s,
    }
