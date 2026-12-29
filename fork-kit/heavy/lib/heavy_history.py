"""heavy_history: how heavy's log files are written, kept by age and read, and the names a row carries (#2850).

One row is one line of JSON, appended with one write to a file opened with O_APPEND, so two heavies that end in the
same moment keep both rows without a lock. No row is ever rewritten. Past its piece size a file gets a new name:

  <name>                      the piece rows go to now
  <name>.1                    the piece before it (what readers of older kits know)
  <name>.<UTC time>Z          every full piece under the time of its last row; the newest one is also <name>.1 (one
                              file, two names)

A piece goes once its last row is older than its log's days (KEEP), looked at only when a file gets a new name, so a
row stays at least that long and a start pays nothing for old ones. The size in KEEP is a guard for the disk, far
above normal use: when it drops a piece early, one row in history-dropped.jsonl says so first (`heavy waits` shows
it); a drop that cannot be written down does not happen.

Runs again: a piece that has its dated name already keeps it; a size is checked again under the lock. Stops half-way:
between any two steps every row still has a name, and the next call goes on from there (a drop noted twice is one drop:
same file). Missing or empty file: the first row makes it. A row cut off half-way costs only itself. A writer that
still has the old piece open adds its row there. Plain Python 3 standard library.
"""
import datetime, errno, fcntl, json, os, re, stat, time

_outbox = None
MB = 1 << 20
MAX_LINE = 64 << 10             # one row at most; the usual one is under 1 KB
READ_TRIES = 5                  # a read that meets a new name half-way starts again, at most this many times
DROPPED = 'history-dropped.jsonl'
# log: (days a row stays at least, bytes of one piece, bytes of all old pieces: the disk guard)
KEEP = {
    'measured.jsonl': (60, 256 << 10, 256 * MB),
    'waits.log': (60, 768 << 10, 256 * MB),         # under the 1 MiB at which an older heavy still cuts this file
    'agent-growth.jsonl': (30, 2 * MB, 256 * MB),
    'pressure.jsonl': (14, 256 << 10, 4 * MB),
    'capacity-shadow.jsonl': (14, 8 * MB, 512 * MB),
}
KEEP_OTHER = (14, 2 * MB, 512 * MB)                 # growth-decisions.jsonl and the trial logs
STAMP_RE = re.compile(r'^\.[0-9]{8}T[0-9]{6}Z(?:-[0-9]{3})?\Z')


def keep_of(path):
    return KEEP.get(os.path.basename(path), KEEP_OTHER)


def _iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# ---------- writing ----------

def append(path, record, max_line=MAX_LINE):
    """Add one row (its folder must be there). Returns None, or a note when the row was written but the file could not
    get its new name; raises when the row was not written."""
    line = json.dumps(record, sort_keys=True, separators=(',', ':')).encode() + b'\n'
    if len(line) > max_line:
        raise ValueError('record too long')
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, f'{path} is not a plain file')
        if st.st_size and os.pread(fd, 1, st.st_size - 1) not in (b'\n', b''):
            line = b'\n' + line             # a writer was cut off half-way: the cut row costs only itself
        if os.write(fd, line) != len(line):
            raise OSError(errno.EIO, f'short write to {path}')
        size = st.st_size + len(line)
    finally:
        os.close(fd)
    if os.path.lexists(os.path.join(os.path.dirname(path), '.measurements')):
        try:
            import kit_load
            global _outbox
            if _outbox is None:
                _outbox = kit_load.load('measurement', 'common/measurement.py', __file__)
            _outbox.record(path, record)
        except Exception as e:
            return f'recorded, measurement unavailable ({type(e).__name__})'
    if size > keep_of(path)[1]:
        try:
            rotate(path)
        except OSError as e:
            return f'recorded, but {path} could not be rotated ({e.strerror or e})'
    return None


def rotate(path, now=None):
    """Give a full current piece its dated name and drop the pieces that are too old. One at a time, under a lock
    nobody waits for (whoever has it does the work). A lock that cannot be opened does not stop it: two at once can at
    worst give one small piece a name early."""
    try:
        lock = os.open(os.path.splitext(path)[0] + '.lock',
                       os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        lock = None
    try:
        if lock is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return
        if not stat.S_ISREG(st.st_mode) or st.st_size <= keep_of(path)[1]:
            return                              # someone else just did it
        old = path + '.1'
        _name(path, old)                        # an older kit's .1 has no dated name yet: its rows stay too
        os.replace(path, old)
        _name(path, old)
        trim(path, time.time() if now is None else now)
    finally:
        if lock is not None:
            os.close(lock)


def _name(path, old):
    """The second, dated name of the piece `old`; it keeps the one it has."""
    try:
        st = os.lstat(old)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(st.st_mode):
        return
    stamp = datetime.datetime.fromtimestamp(st.st_mtime, datetime.timezone.utc).strftime('.%Y%m%dT%H%M%SZ')
    found = dated(path)
    if any(os.path.samestat(st, other) for _, other in found):
        return
    # one more in the same second: -001 and on, so names sort by age. On from the highest one there: a lower number the
    # disk guard freed would make this newest piece look like the oldest, the next one to drop
    same = [p[len(path + stamp) + 1:] for p, _ in found if p.startswith(path + stamp)]
    for n in range(max(int(n or 0) for n in same) + 1 if same else 0, 1000):
        try:
            os.link(old, path + stamp + (f'-{n:03}' if n else ''), follow_symlinks=False)
            return
        except FileExistsError:
            continue
    raise OSError(errno.EEXIST, f'no free name for {old}')


def dated(path):
    """[(path, its stat)] of the pieces with a dated name, oldest first."""
    folder, name = os.path.split(path)
    out = []
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return out
    for n in sorted(names):
        if n.startswith(name) and STAMP_RE.match(n[len(name):]):
            try:
                st = os.lstat(os.path.join(folder, n))
            except FileNotFoundError:
                continue
            if stat.S_ISREG(st.st_mode):
                out.append((os.path.join(folder, n), st))
    return out


def trim(path, now):
    days, _piece, most = keep_of(path)
    found = dated(path)
    fresh = []
    for piece, st in found:
        if st.st_mtime < now - days * 86400:
            _unlink(piece)
        else:
            fresh.append((piece, st))
    total = sum(st.st_size for _, st in fresh)
    for piece, st in fresh[:-1]:                # never the newest one
        if total <= most:
            break
        append(os.path.join(os.path.dirname(path), DROPPED),
               {'at': _iso(now), 'file': os.path.basename(piece), 'lastRow': _iso(st.st_mtime), 'bytes': st.st_size,
                'keepDays': days, 'limitBytes': most})
        _unlink(piece)
        total -= st.st_size


def _unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


# ---------- reading ----------

def open_ro(path):
    """A read-only fd of a plain file, None when it is not there. Raises OSError when it is there but cannot be read
    (a folder, a link, no permission)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, f'{path} is not a plain file')
    return fd


def pieces(path, enough=None, since=None):
    """Open fds of the pieces, oldest first, as one view: each file once, none missing. enough(fd) -> True: this piece
    and the newer ones hold all the reader wants (asked from the newest on). since: leave out pieces whose last row is
    older. The current name must still be the file opened first, else a new name came in between and it starts again;
    None after READ_TRIES. The caller closes them."""
    for _ in range(READ_TRIES):
        fds, seen, whole = [], [], False
        try:
            cur = open_ro(path)
            first = None if cur is None else os.fstat(cur)
            if cur is not None:
                fds.append(cur)
                seen.append(first)
            if cur is None or enough is None or not enough(cur):
                names = [path + '.1']
                for name in names:                          # it grows: the dated ones only when .1 is not enough
                    fd = open_ro(name)
                    if fd is not None:
                        st = os.fstat(fd)
                        old = since is not None and st.st_mtime < since
                        if old or any(os.path.samestat(st, s) for s in seen):
                            os.close(fd)
                        else:
                            fds.append(fd)
                            seen.append(st)
                            if enough is not None and enough(fd):
                                break
                    if len(names) == 1:
                        names += [p for p, st in reversed(dated(path)) if since is None or st.st_mtime >= since]
            try:
                now = os.lstat(path)
            except FileNotFoundError:
                now = None
            whole = now is None and first is None or None not in (now, first) and os.path.samestat(now, first)
            if whole:
                return fds[::-1]
        finally:
            if not whole:
                for fd in fds:
                    os.close(fd)
    return None


def rows(path, since=None):
    """The JSON objects of a log, oldest first, over all its pieces; a line that is none is left out."""
    fds = pieces(path, since=since) or []
    try:
        for fd in fds:
            with open(fd, encoding='utf-8', errors='replace', closefd=False) as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield row
    finally:
        for fd in fds:
            os.close(fd)


def report(folder):
    """What `heavy waits` shows: {'logs': {log: {'keepDays', 'bytes', 'since'}}, 'dropped': [...]}; since: the last row of its
    oldest piece, so rows go back at least that far; dropped: the pieces the disk guard took before their time."""
    logs = {}
    for name in ('measured.jsonl', 'waits.log', 'agent-growth.jsonl', 'growth-decisions.jsonl',
                 'capacity-shadow.jsonl', 'pressure.jsonl'):
        found, path = {}, os.path.join(folder, name)
        for p in [q for q, _ in dated(path)] + [path + '.1', path]:
            try:
                st = os.lstat(p)
                found[(st.st_dev, st.st_ino)] = st
            except OSError:
                continue
        if found:
            logs[name] = {'keepDays': keep_of(path)[0], 'bytes': sum(st.st_size for st in found.values()),
                          'since': _iso(min(st.st_mtime for st in found.values()))}
    dropped = {row['file']: row for row in rows(os.path.join(folder, DROPPED)) if isinstance(row.get('file'), str)}
    return {'logs': logs, 'dropped': list(dropped.values())}


# ---------- the names in a row: never a path, a command line or an environment value ----------

NAME_RE = re.compile(r'^(?=.*[A-Za-z0-9])[A-Za-z0-9_.-]{1,100}\Z')
COMMIT_RE = re.compile(r'^(?:[0-9a-f]{40}|[0-9a-f]{64})\Z')
REF_RE = re.compile(r'^refs/[^\0\n]{1,500}\Z')


def job_id():
    """One heavy call's id: in its waits.log rows and its measured.jsonl rows."""
    return os.urandom(8).hex()


def _text(path, most=1 << 20):
    try:
        fd = open_ro(path)
    except OSError:
        return ''
    if fd is None:
        return ''
    try:
        return os.read(fd, most).decode('utf-8', 'replace')
    except OSError:
        return ''
    finally:
        os.close(fd)


def _git_dir(folder):
    at = os.path.realpath(folder)
    while True:
        dot = os.path.join(at, '.git')
        if os.path.isdir(dot):
            return dot
        if os.path.isfile(dot):
            to = _text(dot).partition('gitdir:')[2].strip()
            return os.path.normpath(os.path.join(at, to)) if to else None
        if os.path.dirname(at) == at:
            return None
        at = os.path.dirname(at)


def repository(folder):
    """(name, commit) of the git checkout around `folder`, each None when not known. The name is the last word of the
    origin remote's address, else the main checkout's folder name. Reads git's files and runs nothing, so it costs a
    start well under a millisecond. The commit is HEAD: changes not committed yet do not show in it."""
    try:
        git = _git_dir(folder)
        if git is None:
            return None, None
        up = _text(os.path.join(git, 'commondir')).strip()
        common = os.path.normpath(os.path.join(git, up)) if up else git
        name, section = None, ''
        for line in _text(os.path.join(common, 'config')).splitlines():
            line = line.strip()
            if line.startswith('['):
                section = line
            elif section == '[remote "origin"]' and re.match(r'url\s*=', line):
                name = re.split(r'[/:]', line.partition('=')[2].strip().rstrip('/'))[-1]
        if name is None and os.path.basename(common) == '.git':
            name = os.path.basename(os.path.dirname(common))
        name = (name or '').removesuffix('.git')
        head = _text(os.path.join(git, 'HEAD')).strip()
        if head.startswith('ref:'):
            ref = head[4:].strip()
            head = ''
            if REF_RE.match(ref) and '..' not in ref.split('/'):
                head = _text(os.path.join(common, ref)).strip()
                if not head:
                    found = re.search(rf'^([0-9a-f]+) {re.escape(ref)}$',
                                      _text(os.path.join(common, 'packed-refs'), 16 * MB), re.M)
                    head = found.group(1) if found else ''
        return name if NAME_RE.match(name) else None, head if COMMIT_RE.match(head) else None
    except (OSError, ValueError):
        return None, None


def program(argv):
    """The job's name in a row: its program's own name, without its folder."""
    return re.sub(r'[^A-Za-z0-9_.-]', '_', os.path.basename(argv[0]))[:40].lstrip('._-') or 'cmd'


def script_step(argv):
    """The step of a job whose caller named none: the script file it runs and that file's repository
    (`file:<repository>:<script>`), whatever its other arguments, so two runs of one script share one history. None
    for inline code (`sh -c ...`), a command without a script, and a script outside every repository (a scratch
    run.sh says nothing about the next one): such a job has its kind's history only."""
    for i, word in enumerate(argv):
        if i and re.match(r'^(?:-[A-Za-z]*[ce]|--eval|--command)\Z', word):
            return None
        if word.startswith('-') or not i and not re.search(r'\.[A-Za-z]{1,6}\Z', word):
            continue                            # an option; a program that is no script (node, bash, docker)
        name = os.path.basename(word)
        if re.search('[A-Za-z]', name) and os.path.isfile(word):
            repo = repository(os.path.dirname(os.path.realpath(word)))[0]
            if repo is None:
                return None
            return f'file:{repo[:24]}:' + re.sub(r'[^A-Za-z0-9_.-]', '_', name)[-50:]
    return None
