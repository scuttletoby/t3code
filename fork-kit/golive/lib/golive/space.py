"""How much disk a migration may write: one rule for check, rehearse, rollout and switch, on a disk with reflinks.

There a copy shares its blocks with the database, so what takes space is what the target WRITES (a page changed in
place takes a new block too: file growth alone would miss it). The rehearsal measures that on its clone, with the
kernel's count of what its processes wrote: the database, its WAL and temporary files, rewrites included, so never
less than what they took. The switch reserves that figure with a margin (measured). Before a rehearsal nobody knows
it: it starts with a small reserve (start) and Watch stops it before the free space reaches the machine's reserve.
"""
import collections, math, subprocess, time

from golive import coldcopy, journal

MB = 1024 * 1024
START = 1024 * MB  # the least kept for migration writes (the whole database where that is smaller)
MARGIN = 1.5       # x what the rehearsal wrote
GROWN = 1.25       # a live database this much larger than the rehearsed one: the figure is not used
POLL = 0.25
SETTLE = 60        # seconds until a write shows in the free space (the kernel's writeback, then btrfs's commit)


class Low(Exception):
    """Watch stopped the rehearsal: the disk's reserve would have been next."""


def start(db_bytes):
    """(bytes, why, can watch) before a rehearsal. Without a write counter the watch cannot stop it early."""
    if written() is None:
        return db_bytes, f'migration writes {db_bytes // MB} MB (the full database size: not measurable here)', False
    need = min(START, db_bytes)
    return need, f'migration writes {need // MB} MB (starting reserve; the rehearsal measures the real figure)', True


def measured(record, db_bytes):
    """(bytes, why) for the live switch, from the passed rehearsal's record (switch.passed_rehearsal: this target,
    this live build). The database's full size when the record has no figure (an older kit's) or was measured on a
    much smaller database."""
    wrote, then = (record or {}).get('bytesWritten'), (record or {}).get('databaseBytes')
    if not all(type(n) is int and n > 0 for n in (wrote, then)):
        why = 'the rehearsal record has no measured figure'
    elif db_bytes > then * GROWN:
        why = f'the database grew from {then // MB} MB since the rehearsed copy'
    else:
        need = max(min(START, db_bytes), math.ceil(wrote * MARGIN * max(1, db_bytes / then)))
        return need, f'migration writes {need // MB} MB (measured: the rehearsal wrote {wrote // MB} MB)'
    return db_bytes, f'migration writes {db_bytes // MB} MB (the full database size: {why})'


def for_check(cfg, from_version, target_sha, db_bytes):
    """What `check` reserves: the switch's figure once a rehearsal of this target passed, else the rehearsal's."""
    from golive import switch  # it uses this module
    try:
        record = switch.passed_rehearsal(cfg, from_version, target_sha)
    except (journal.Refused, journal.Damaged):
        return start(db_bytes)[:2]
    return measured(record, db_bytes) if record['migrations'] else (0, 'no migrations')


def written(pid='self'):
    """Bytes this process (its ended children included) or `pid` wrote towards any disk; None: not readable here."""
    try:
        with open(f'/proc/{pid}/io', encoding='ascii') as f:
            return next(int(line.split()[1]) for line in f if line.startswith('write_bytes:'))
    except (OSError, ValueError, StopIteration):
        return None


class Watch:
    """Counts what the processes of a rehearsal write from now on and, with keep (bytes that must stay free on
    path's disk), kills them and raises Low before that is reached. A write counts as soon as it is made, long before
    the free space shows it, so both are looked at: the free space at the start less all written, and the free space
    now (other programs write too) less what was written in the last SETTLE seconds."""

    def __init__(self, path, keep=None, keep_why='', restore=None):
        self.restore = restore
        self.path, self.keep, self.keep_why, self.children = path, keep, keep_why, []
        self.began, self.free, self.past = written(), coldcopy._free_bytes(path), collections.deque([(0.0, 0)])

    def total(self):
        """Bytes written since the start, or None where the kernel does not say."""
        now = written()
        if now is None or self.began is None:
            return None
        return now - self.began + sum(written(c.pid) or 0 for c in self.children if c.poll() is None)

    def look(self):
        keep = (self.keep or 0) + (self.restore() if self.restore else 0)
        if self.keep is None:  # no counter required: still protect R5 as the clone grows
            free = coldcopy._free_bytes(self.path)
            if free >= keep:
                return
            wrote = self.total() or 0
        elif (wrote := self.total()) is not None:
            now = time.monotonic()
            self.past.append((now, wrote))
            while len(self.past) > 1 and self.past[1][0] <= now - SETTLE:
                self.past.popleft()
            free = min(self.free - wrote, coldcopy._free_bytes(self.path) - (wrote - self.past[0][1]))
            if free >= keep:
                return
        for child in self.children:
            child.kill()
        raise Low(f'{self.path}: stopped, ' + (
            'the kernel no longer says how much was written' if wrote is None else
            f'{wrote // MB} MB written so far and {max(0, free) // MB} MB would be left free, needs '
            f'{keep // MB} MB ({self.keep_why})'))

    def run(self, argv, *, timeout, capture_output=True, **kw):
        """subprocess.run with its output captured, looked at every POLL seconds."""
        end = time.monotonic() + timeout
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw) as p:
            self.children.append(p)
            try:
                while True:
                    try:
                        out, err = p.communicate(timeout=min(POLL, max(0, end - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= end:
                            raise subprocess.TimeoutExpired(argv, timeout) from None
                    self.look()
            except BaseException:
                p.kill()
                raise
            finally:
                self.children.remove(p)
        self.look()
        return subprocess.CompletedProcess(argv, p.returncode, out, err)
