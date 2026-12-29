"""Move finished ledger lines to numbered, dated archives without replacing an appender's inode."""
import datetime, fcntl, hashlib, os, re, signal, tempfile

START = 192 << 10
MAX = 4 << 20             # bound even the repair of a ledger already over the guard's limit
DONE = re.compile(r'^\s*-\s+\[x\][ \t]+\S')


def split(raw):
    kept, done = [], []
    for n, line in enumerate(raw.decode('utf-8', 'surrogateescape').splitlines(keepends=True), 1):
        if DONE.match(line):
            done.append(f'{n}: {line}')
            line = '- [x]' + line[len(line.splitlines()[0]):]
        kept.append(line)
    return ''.join(kept).encode('utf-8', 'surrogateescape'), ''.join(done).encode('utf-8', 'surrogateescape')


def publish(path, data):
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        fd = os.open(directory, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def compact(path):
    """Return a diagnostic on failure. Only a real Stop repairs or archives, never status or a dry run."""
    directory = path + '.archive'
    pending = os.path.join(directory, 'pending')
    try:
        size = os.path.getsize(path)
    except FileNotFoundError:
        return
    except OSError as e:
        return f'could not stat {path}: {e}'
    try:
        if size < START and not os.path.exists(pending):
            return
        with open(path, 'r+b', buffering=0) as ledger:
            # flock alone cannot exclude shell >>. A Linux write lease refuses an existing opener and
            # holds a new open until close. SIGIO (a request to release it) would otherwise kill the hook.
            old = signal.signal(signal.SIGIO, signal.SIG_IGN)
            try:
                fcntl.fcntl(ledger, fcntl.F_SETLEASE, fcntl.F_WRLCK)
                rewrite(ledger, directory, pending)
            finally:
                ledger.close()
                signal.signal(signal.SIGIO, old)
    except OSError as e:
        return f'could not archive {path}: {e}'


def rewrite(ledger, directory, pending):
    raw = ledger.read(MAX + 1)
    if len(raw) > MAX:
        return
    if os.path.exists(pending):
        with open(pending, 'rb') as f:
            size = int.from_bytes(f.read(4), 'big')
            before, target = f.read(min(size, MAX)), f.read(MAX + 1)
        if not target or not len(target) < len(before) == size:
            raise OSError(f'invalid archive recovery file {pending}')
        # A stopped pwrite left a prefix of target over before. A stopped truncate left
        # either the old suffix or none. Preserve everything appended since either step.
        prefix = len(os.path.commonprefix([raw, target]))
        if len(raw) >= size and raw[prefix:size] == before[prefix:]:
            after = target + raw[size:]
        elif raw.startswith(target):
            os.unlink(pending)
            return
        else:
            raise OSError(f'ledger edited during interrupted archive, reconcile with {pending}')
    else:
        after, done = split(raw)
        if not done:
            return
        os.makedirs(directory, mode=0o700, exist_ok=True)
        date = datetime.datetime.now(datetime.timezone.utc).date()
        name = f'{date}-{hashlib.sha256(raw).hexdigest()[:16]}.md'
        publish(os.path.join(directory, name), done)
    # Journal both images before writing, including on a retry with new appends.
    publish(pending, len(raw).to_bytes(4, 'big') + raw + after)
    if fcntl.fcntl(ledger, fcntl.F_GETLEASE) != fcntl.F_WRLCK:
        raise OSError('ledger busy, will retry')
    if os.pwrite(ledger.fileno(), after, 0) != len(after):
        raise OSError(f'short ledger write, original kept in {pending}')
    if os.fstat(ledger.fileno()).st_size != len(raw):
        raise OSError('ledger changed during compaction, will retry')
    os.ftruncate(ledger.fileno(), len(after))
    os.fsync(ledger.fileno())
    os.unlink(pending)


def mentions(path, wait_id):
    """A closed line still acknowledges a silent wait after moving out of the ledger."""
    try:
        with os.scandir(path + '.archive') as entries:
            for entry in entries:
                if entry.name.endswith('.md'):
                    with open(entry.path, encoding='utf-8', errors='replace') as f:
                        if any(wait_id in line.partition(': ')[2] for line in f):
                            return True
    except OSError:
        pass
    return False
