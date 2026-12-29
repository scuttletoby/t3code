"""Private outbox beside an existing log. No database or waiting for the collector on a job's path."""

import fcntl
import hashlib
import json
import math
import os
import re
import stat
import sys
import time

SOURCES = {
    'measured.jsonl': 'runs', 'waits.log': 'waits', 'agent-growth.jsonl': 'growth',
    'growth-decisions.jsonl': 'decisions', 'capacity-shadow.jsonl': 'shadow',
    'tiny-passes.jsonl': 'tiny', 'pressure.jsonl': 'pressure',
    'tier-runs.jsonl': 'starts', 'link-latency.jsonl': 'links',
}
LIMIT = 256 << 10
LINE = 16384
WORDS = 'kind jobKind provider model effort level outcome end event mode origin lastRefusal from to signal group'.split()
NUMBERS = ('atS atMs attempt mb waitedS seconds peakMb needMb usedMb cpuS endMb peakAtS containersMb code '
           'availableMb agents waiting agentsMb tagged untagged chargeMb costMb owedMb otherOwedMb heldMb '
           'reserveOwedMb realOwedMb freeMb marginMb').split()
FLAGS = 'admit otherAdmit on reserveAdmit realAdmit gaveWay trialOnly'.split()


def number(v):
    return type(v) in (float, int) and -1e18 <= v <= 1e18 and math.isfinite(v)


def word(v):
    return v if isinstance(v, str) and re.fullmatch(r'[a-zA-Z0-9._-]{1,80}', v) else None


def token(v):
    # The same pseudonym for the same join in other adapters. Never store a supplied request or item verbatim.
    return hashlib.sha256(v.encode()).hexdigest()[:24] if isinstance(v, str) and v else None


def project(source, row):
    out = {k: row[k] for k in NUMBERS if number(row.get(k))}
    out.update({k: row[k] for k in FLAGS if isinstance(row.get(k), bool)})
    out.update({k: row[k] for k in WORDS if word(row.get(k))})
    at = row.get('at')
    if number(at) or isinstance(at, str) and re.fullmatch(r'[0-9T.:+Z-]{10,40}', at):
        out['at'] = at
    if source in ('runs', 'waits', 'shadow', 'decisions'):
        call = row.get('id' if source in ('runs', 'waits') else 'callId')
        if isinstance(call, str) and re.fullmatch('[a-f0-9]{16}', call):
            out['call'] = call
    if source in ('runs', 'starts', 'expiry'):
        proj = token(row.get('project') or row.get('repo'))
        if proj:
            out['project'] = proj
        commit = row.get('commit') or row.get('head')
        if isinstance(commit, str) and re.fullmatch(r'[a-f0-9]{40}(?:[a-f0-9]{24})?', commit):
            out['commit'] = commit
    if source == 'waits' and isinstance(row.get('refused'), dict):
        for k, v in row['refused'].items():
            if k in ('memory', 'pressure', 'cpu', 'cores', 'queue', 'class', 'count', 'hold', 'command',
                     'lock', 'error', 'unknown') and isinstance(v, dict) and number(v.get('s')):
                out['refused_' + k] = v['s']
    if source == 'growth':
        grow = row.get('growMb')
        other = row.get('otherGrowMb', [])
        if isinstance(grow, list) and isinstance(other, list):
            values = grow + other
            if all(map(number, values)):
                out.update(growthMb=sum(values), growing=len(values))
    if source in ('starts', 'expiry'):
        for k in ('taskId', 'requestId', 'childThreadId', 'machine', 'id'):
            tok = token(row.get(k))
            if tok:
                out[k] = tok
    if source == 'links' and isinstance(row.get('ms'), dict):
        failed = set(row['failed']) if isinstance(row.get('failed'), list) else set()
        out['ms'] = {token(k): [v, k in failed] for k, v in row['ms'].items() if token(k) and number(v)}
    return out


def append(folder, source, data):
    """Each lane has its own sequence. A busy writer gets another lane, never waits for a lock.
    A full segment gets its immutable name BEFORE the next takes its place. Crash between them leaves
    two names for one prefix. Repeating the link is safe. A torn last row stays for diagnosis."""
    for lane in range(8):
        name = f'{source}.{lane}'
        with open(os.open(name + '.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=folder), 'wb') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            active = name + '.open'
            flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            with open(os.open(active, flags, 0o600, dir_fd=folder), 'r+b', buffering=0) as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError('bad outbox')
                size = st.st_size
                gen, seq, first = None, 0, 1
                if size:
                    tail = os.pread(f.fileno(), LINE, max(0, size - LINE))
                    try:
                        prev = json.loads(tail.splitlines()[-1])
                        if tail.endswith(b'\n'):
                            gen, seq, first = prev['gen'], prev['seq'], prev['first']
                    except (ValueError, KeyError, TypeError):
                        pass
                rotate = size and (size >= LIMIT or st.st_nlink > 1 or not gen)
                if rotate:
                    # Inode plus generation (or a damaged tail's fingerprint) is stable through a retry.
                    key = gen or hashlib.sha256(tail).hexdigest()[:32]
                    sealed = f'{name}.{key}.{st.st_ino}.{seq}.ready'
                    try:
                        os.link(active, sealed, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
                    except FileExistsError:
                        if not os.path.samestat(st, os.stat(sealed, dir_fd=folder, follow_symlinks=False)):
                            raise
                    first = seq + 1
                row = dict(v=1, gen=gen or os.urandom(16).hex(), seq=seq + 1, first=first,
                           time=int(time.time()), data=data)
                line = json.dumps(row, separators=(',', ':'), allow_nan=False).encode() + b'\n'
                if len(line) > LINE:
                    raise ValueError('oversize')
                if rotate:
                    # The next writer retries a torn first write with a fresh generation.
                    os.unlink(active, dir_fd=folder)
                    with open(os.open(active, flags | os.O_EXCL, 0o600, dir_fd=folder), 'wb', buffering=0) as new:
                        written = new.write(line)
                else:
                    written = f.write(line)
                if written != len(line):
                    raise OSError('short append')
                return
    raise OSError('all lanes busy')


def record(path, row, source=None):
    """Opt in by creating the private folder. No secrets, argv, labels, free text or workload paths."""
    source = source or SOURCES.get(os.path.basename(path))
    if not source or source == 'starts' and row.get('type') != 'run':
        return
    try:
        try:
            fd = os.open(os.path.join(os.path.dirname(path), '.measurements'),
                         os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return
        try:
            st = os.fstat(fd)
            if st.st_uid != os.geteuid() or st.st_mode & 0o077:
                raise ValueError('private directory required')
            append(fd, source, project(source, row))
        finally:
            os.close(fd)
    except Exception as e:
        print(f'measurement missed ({source}, {type(e).__name__})', file=sys.stderr)
