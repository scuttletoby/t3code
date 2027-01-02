"""How much disk a migration may write: one rule for check, rehearse, rollout and switch, on a disk with reflinks.

There a copy shares its blocks with the database, so what takes space is what the target WRITES (a page changed in
place takes a new block too: file growth alone would miss it). The rehearsal measures that on its clone, with the
kernel's count of what its processes wrote: the database, its WAL and temporary files, rewrites included, so never
less than what they took. The switch reserves that figure with a margin (measured). Before a rehearsal nobody knows
it: it starts with a small reserve (start) and Watch stops it before the free space reaches the machine's reserve.

Room for the way back W1 is judged here too, before T3 stops: a switch and a rollout keep it free besides the machine's
reserve (short). W1 itself asks only for what it writes (way_back): a rollback is what that reserve is for.
"""
import collections, math, os, subprocess, time

from golive import coldcopy, journal, keptruntime

MB = 1024 * 1024
START = 1024 * MB  # the least kept for migration writes (the whole database where that is smaller)
MARGIN = 1.5       # x what the rehearsal wrote
GROWN = 1.25       # a live database this much larger than the rehearsed one: the figure is not used
POLL = 0.25
ROLLBACK_MARGIN = 1024 * MB  # what a rollback writes besides the files counted: records, grown settings, small files
# The margin goes down in two equal steps once a switch has begun, so that what the kit writes meanwhile never makes W1
# refuse: W1 while T3 still runs, then restore() with T3 down. Each step holds all small writes of its part: the file
# ends of one runtime (under 4 KiB a file), the clones' metadata (reflink_overhead: 64 MB at most), records and logs.
RUNNING_MARGIN = ROLLBACK_MARGIN * 3 // 4
STOPPED_MARGIN = ROLLBACK_MARGIN // 2
SETTLE = 60        # seconds until a write shows in the free space (the kernel's writeback, then btrfs's commit)


class Low(Exception):
    """Watch stopped the rehearsal: the disk's reserve would have been next."""


def start(db_bytes):
    """(bytes, why) before any rehearsal of this target has measured it: the whole database where the kernel counts
    no writes, as nothing could stop a rehearsal in time there."""
    if written() is None:
        return db_bytes, f'migration writes {db_bytes // MB} MB (the full database size: not measurable here)'
    need = min(START, db_bytes)
    return need, f'migration writes {need // MB} MB (starting reserve; the rehearsal measures the real figure)'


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
        need = max(start(db_bytes)[0], math.ceil(wrote * MARGIN * max(1, db_bytes / then)))
        return need, f'migration writes {need // MB} MB (measured: the rehearsal wrote {wrote // MB} MB)'
    return db_bytes, f'migration writes {db_bytes // MB} MB (the full database size: {why})'


def for_check(cfg, from_version, target_sha, db_bytes):
    """What `check` reserves: the switch's figure once a rehearsal of this target passed, else the rehearsal's."""
    from golive import switch  # it uses this module
    try:
        record = switch.passed_rehearsal(cfg, from_version, target_sha)
    except (journal.Refused, journal.Damaged):
        return start(db_bytes)
    return measured(record, db_bytes) if record['migrations'] else (0, 'no migrations')


def tree_bytes(path):
    return sum(os.lstat(os.path.join(d, n)).st_size for d, _, names in os.walk(path) for n in names)


def old_runtime(cfg, version):
    """The size of the runtime W1 puts back once an update pruned it: the home's, or the kit's kept one."""
    return (tree_bytes(keptruntime.runtime_dir(cfg.home, version))
            or tree_bytes(os.path.join(keptruntime.kept_dir(cfg, version), 'runtime')))


def rollback_bytes(copy_bytes, home_bytes):
    """All a restore can write as plain copies: the copy's files, a kept copy of each file they replace, the margin."""
    return copy_bytes + home_bytes + ROLLBACK_MARGIN


def same_disk(a, b):
    return coldcopy._device(coldcopy._existing(a)) == coldcopy._device(coldcopy._existing(b))


def final_pass(cfg, copy_bytes, reflink):
    """[(folder, bytes, label)] for short(), before a switch: what its final pass over the pre-copy can take after the
    last look where a write in place takes new blocks (reflinks, or any btrfs). It writes each 4 MiB block again in
    which T3 changed a page, and one checkpoint can change a page in every block: only the copy's size bounds it. A
    copy on another disk takes nothing from W1's."""
    data = os.path.join(cfg.home, 'userdata')
    takes = (reflink or isinstance(coldcopy._device(data), tuple)) and same_disk(data, cfg.backup_dir)
    return [(data, copy_bytes * takes, f'final pass {copy_bytes // MB} MB')]


def rollback(cfg, copy_bytes, runtime_bytes, growth=0, margin=ROLLBACK_MARGIN):
    """What W1 can write at most, [(folder, bytes, label)] for short(): the restore (growth: what a migration may add
    to the home's files first) and the old runtime, with the margin on each disk. Only looks at file sizes."""
    data, runtime = os.path.join(cfg.home, 'userdata'), os.path.join(cfg.home, 'runtime')
    home = sum(coldcopy._size(os.path.join(data, n)) for n in coldcopy._replaced(data, coldcopy.DEFAULT_RESTORE))
    need = copy_bytes + home + growth + margin
    own = margin * (runtime_bytes > 0 and not same_disk(data, runtime))
    old = runtime_bytes + own
    return [(data, need, f'way back {need // MB} MB with margin {margin // MB} MB'),
            (runtime, old, f'old runtime {old // MB} MB' + f' with margin {margin // MB} MB' * bool(own))]


def way_back(cfg, copy_dir, copy_bytes, runtime_bytes, stopped=False, again=''):
    """Why a disk has no room for a W1 (rollback) from copy_dir, found whole, or None. Never the machine's reserve, also
    when a T3 still runs: a failed switch leaves one that may not answer. stopped: restore() asks for its own files.
    again: the command that runs this W1 again, for a refusal that stopping T3 by hand gets past."""
    back = rollback(cfg, copy_bytes, runtime_bytes, margin=STOPPED_MARGIN if stopped else RUNNING_MARGIN)[stopped:]
    floors = {coldcopy._device(coldcopy._existing(b[0])): (0, 'no reserve') for b in back}
    return short(cfg, [], back, False, floors, copy_dir,
                 None if stopped else lambda *at: _once_stopped(cfg, copy_dir, copy_bytes, runtime_bytes, again, *at))


def _once_stopped(cfg, copy_dir, copy_bytes, runtime_bytes, again, dev, free, need):
    """For way_back's refusal while T3 runs: what the same W1 asks for at most on the short disk `dev` once T3 is
    stopped, when that is less than `need`; with the step only where `free` holds it."""
    back = rollback(cfg, copy_bytes, runtime_bytes, margin=STOPPED_MARGIN)
    data, plain, _ = back[0]
    if coldcopy.restores_by_reflink(data, os.path.dirname(os.path.normpath(copy_dir)), copy_dir):
        home = plain - STOPPED_MARGIN - copy_bytes
        back[0] = (data, sum(map(coldcopy.reflink_overhead, (copy_bytes, home))) + STOPPED_MARGIN, '')
    less = sum(size for folder, size, _ in back if coldcopy._device(coldcopy._existing(folder)) == dev)
    if less >= need:
        return ''
    step = (f', and that is free: stop T3 (`systemctl --user stop t3code.service`), then at once run {again}'
            if again and free >= less else '')
    return f'; once T3 is stopped the same way back needs {less // MB} MB there{step}'


def short(cfg, work, back, reflink, floors, copy_dir=None, once_stopped=None):
    """Why a disk has no room for `work`, then for the rollback `back` (each [(folder, bytes, label)], back[0] the
    data), or None. What must be free on a disk once the work is done: the floor and all of the rollback's bytes; on
    the data's disk, when its files can be reflinks, the larger of the floor with their overhead and those bytes.
    Only looks at free space; floors ({} at first) keeps each disk's floor, so a later look reads no config. Where the
    home's files hold the room, names what restores left there (copy_dir: the copy this way back restores).
    once_stopped(disk, free, needed): a note for the refusal (_once_stopped)."""
    disks = {}
    for items, at in ((work, 1), (back, 2)):
        for folder, size, label in items:
            path = coldcopy._existing(folder)
            dev = coldcopy._device(path)
            if dev not in floors:
                floors[dev] = coldcopy.floor_bytes(cfg, path)
            disk = disks.setdefault(dev, [path, 0, 0, []])
            disk[at] += size
            disk[3] += [label] if size else []
    data = coldcopy._device(coldcopy._existing(back[0][0]))
    for dev, (path, planned, rollback_, what) in disks.items():
        floor, why = floors[dev]
        if reflink and dev == data:
            need = planned + max(floor + 2 * coldcopy.reflink_overhead(back[0][1]), rollback_)
        else:
            need = planned + floor + rollback_
        free = coldcopy._free_bytes(path)
        if free < need:
            try:  # a record that cannot be read: which kept files must stay is not known
                note = coldcopy.held_note(cfg.home, coldcopy.stopped_restore(cfg.home, copy_dir))
            except (RuntimeError, OSError) as e:
                note = f'; {e}'
            note *= same_disk(path, os.path.join(cfg.home, 'userdata'))  # on another disk they hold no room
            note = (once_stopped(dev, free, need) if once_stopped else '') + note
            return f'{path}: {free // MB} MB free, needs {need // MB} MB ({", ".join([*what, why])}){note}'
    return None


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

    def __init__(self, path, keep=None, keep_why=''):
        self.path, self.keep, self.keep_why, self.children = path, keep, keep_why, []
        self.began, self.free, self.past = written(), coldcopy._free_bytes(path), collections.deque([(0.0, 0)])

    def total(self):
        """Bytes written since the start, or None where the kernel does not say."""
        now = written()
        if now is None or self.began is None:
            return None
        return now - self.began + sum(written(c.pid) or 0 for c in self.children if c.poll() is None)

    def look(self):
        if self.keep is None:
            return
        wrote, now = self.total(), time.monotonic()
        if wrote is not None:
            self.past.append((now, wrote))
            while len(self.past) > 1 and self.past[1][0] <= now - SETTLE:
                self.past.popleft()
            free = min(self.free - wrote, coldcopy._free_bytes(self.path) - (wrote - self.past[0][1]))
            if free >= self.keep:
                return
        for child in self.children:
            child.kill()
        raise Low(f'{self.path}: stopped, ' + (
            'the kernel no longer says how much was written' if wrote is None else
            f'{wrote // MB} MB written so far and {max(0, free) // MB} MB would be left free, needs '
            f'{self.keep // MB} MB ({self.keep_why})'))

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
