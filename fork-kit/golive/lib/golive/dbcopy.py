"""`t3-golive copy-database NEW_FILE`: a copy of the live T3 database to look at, made while T3 runs (#3459).

A plain `cp` may clone the file in one call, and btrfs before Linux 6.10 keeps every read and write of it waiting
until the call ends: minutes for a database in millions of pieces. And a database copied while it is written is torn.
So the copy is taken inside a read transaction on the live database: SQLite then keeps every WAL frame that
transaction can need, and a checkpoint writes only pages that are in the WAL too. The database file is copied first
(cloned in small ranges, coldcopy._clone_live_fd), its WAL after it; opened together they are one moment of the
database. They are folded into one file, which gets its name last: NEW_FILE is complete or is not there. SQLite's own
online backup would read and write the whole database, and start over when T3 writes between two of its steps.

T3 reads and writes all the time. What waits is the WAL's reset: it grows by what T3 writes until the copy is done.
"""
import fcntl, os, shutil, sqlite3, sys, time, urllib.parse

from golive import coldcopy, journal, live

MB = coldcopy.MB
PART = '.partial'        # NEW_FILE.partial/: the copy while it is made; a killed run's is removed by the next
NAMES = ('copy.sqlite', 'copy.sqlite-wal', 'copy.sqlite-shm', 'copy.sqlite-journal')


def _room(cfg, folder, need, what):
    floor, why = coldcopy.floor_bytes(cfg, folder)
    free = coldcopy._free_bytes(folder)
    if free < need + floor:
        raise journal.Refused(f'{folder}: {free // MB} MB free, needs {(need + floor) // MB} MB ({what} '
                              f'{need // MB} MB, {why}); nothing was copied')


def _copy(cfg, fin, dst):
    """One live file (open: fin) into the new file dst, cloned in ranges; what cannot be cloned is copied in chunks,
    once there is room for it. Returns (bytes cloned, bytes copied, longest clone call)."""
    with open(dst, 'xb', buffering=0) as fout:
        os.fchmod(fout.fileno(), 0o600)  # it holds what the live database holds
        cloned, longest = coldcopy._clone_live_fd(fin.fileno(), fout.fileno())
        left = os.fstat(fin.fileno()).st_size - cloned
        if left > 0:
            _room(cfg, os.path.dirname(dst), left, 'a full copy, as this disk cannot clone the file,')
        fin.seek(cloned)
        fout.seek(cloned)
        copied = 0
        while chunk := fin.read(coldcopy.CHUNK):
            view = memoryview(chunk)
            while view:
                view = view[fout.write(view):]
            copied += len(chunk)
    return cloned, copied, longest


def _copy_wal(cfg, wal, dst):
    """_copy of the WAL. Once all of it is in the database, T3 may write it again from its first frame, also during the
    copy, which then holds old frames that would be put over newer pages. Its header (new salts) tells, and it is
    copied again. Our transaction keeps the new one out of the database, so it cannot start over a second time."""
    for _ in range(2):
        head = os.pread(wal.fileno(), coldcopy.WAL_HEADER, 0)
        done = _copy(cfg, wal, dst)
        if os.pread(wal.fileno(), coldcopy.WAL_HEADER, 0) == head:
            return done
        os.unlink(dst)
    raise RuntimeError('the WAL started over twice while it was copied; nothing was copied')


def _part_folder(path):
    """The folder the copy is made in, locked (its fd), fresh: a killed run's is emptied of what this makes."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if strange := set(os.listdir(path)) - set(NAMES):
            raise journal.Refused(f'{path} holds {sorted(strange)[0]}, which is not from a stopped copy; '
                                  'choose another name')
        for name in os.listdir(path):
            os.unlink(os.path.join(path, name))
    except BlockingIOError:
        os.close(fd)
        raise journal.Refused(f'another copy to this name is running ({path})') from None
    except BaseException:
        os.close(fd)
        raise
    return fd


def copy_database(cfg, target):
    """Copy the home's live database to the new file target. Returns what was done; journal.Refused when it may not."""
    userdata = os.path.realpath(os.path.join(cfg.home, 'userdata'))
    src = os.path.realpath(os.path.join(userdata, live.DATABASE))
    target = os.path.abspath(target)
    folder = os.path.realpath(os.path.dirname(target))
    target = os.path.join(folder, os.path.basename(target))
    if not os.path.isdir(folder):
        raise journal.Refused(f'{folder} is not a folder')
    if os.path.commonpath([folder, os.path.realpath(cfg.home)]) == os.path.realpath(cfg.home):
        raise journal.Refused(f'{target} is inside the T3 home; choose a folder outside it')
    for name in (target, target + '-wal', target + '-journal'):
        if os.path.lexists(name):
            raise journal.Refused(f'{name} already exists; a copy never goes over another file')
    if not os.path.isfile(src):
        raise journal.Refused(f'there is no database at {src}')
    began = time.monotonic()
    # The live files are closed only after db: closing any descriptor of a file drops all this process's locks on it,
    # and without db's lock a T3 that stops folds the WAL into the database and deletes it, whoever still reads it.
    database, wal = open(src, 'rb', buffering=0), None
    db = sqlite3.connect(f'file:{urllib.parse.quote(src)}?mode=ro', uri=True, timeout=5, isolation_level=None)
    try:
        if db.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
            raise journal.Refused(f'{src} is not in WAL mode: reading it for this long would hold up every write')
        sizes = [os.path.getsize(p) if os.path.exists(p) else 0 for p in (src, src + '-wal')]
        # the clone's own records, and the WAL's pages written once more when it is folded in
        _room(cfg, folder, coldcopy.reflink_overhead(sum(sizes)) + sizes[1], 'the clone and the WAL')
        part = target + PART
        lock = _part_folder(part)
        try:
            copy = os.path.join(part, NAMES[0])
            db.execute('BEGIN')
            db.execute('SELECT count(*) FROM sqlite_master').fetchone()  # the read transaction starts here
            wal = open(src + '-wal', 'rb', buffering=0)  # there as long as the transaction is; an error when it is not
            cloned, copied, longest = _copy(cfg, database, copy)
            more = _copy_wal(cfg, wal, copy + '-wal')
            cloned, copied, longest = cloned + more[0], copied + more[1], max(longest, more[2])
            db.execute('COMMIT')
            held = time.monotonic() - began
            out = sqlite3.connect(copy, isolation_level=None)
            try:
                out.execute('PRAGMA synchronous=OFF')
                if out.execute('PRAGMA journal_mode=DELETE').fetchone()[0] != 'delete':  # folds the WAL in
                    raise RuntimeError(f'the WAL could not be folded into {copy}')
                out.execute('SELECT count(*) FROM sqlite_master').fetchone()
            finally:
                out.close()
            os.link(copy, target)  # never over a file that came meanwhile
            size = os.path.getsize(target)
        finally:
            shutil.rmtree(part, ignore_errors=True)
            os.close(lock)
    finally:
        db.close()
        for f in (database, wal):
            if f is not None:
                f.close()
    return {'path': target, 'bytes': size, 'cloned': cloned, 'copied': copied, 'readSeconds': round(held, 2),
            'seconds': round(time.monotonic() - began, 2), 'longestCallSeconds': round(longest, 3)}


def main(cfg, target, out=sys.stdout, err=sys.stderr):
    try:
        got = copy_database(cfg, target)
    except (journal.Refused, OSError, sqlite3.Error, RuntimeError) as e:
        print(f't3-golive: copy-database: {e}', file=err)
        return 1
    print(f'{got["path"]}: {got["bytes"] // MB} MB, one moment of the live database, in {got["seconds"]} s '
          f'({got["cloned"] // MB} MB cloned, {got["copied"] // MB} MB copied, longest clone call '
          f'{got["longestCallSeconds"]} s). It holds what the live one holds, so delete it when you are done.', file=out)
    return 0
