"""`t3-golive copy`: the practice stop. At a quiet point it stops the boot service, copies the T3 home's data
(userdata/: the database with its WAL, settings and the other small files) into a new folder in backupDir, reads
both sides back (SHA256 must match), writes the manifest LAST, starts the same build again and checks it runs.

The copy is made in two passes so T3 is stopped only for what changed (fork: a home of a million small files kept
T3 down for half an hour): the pre-copy (precopy()) copies everything while T3 still runs, without a sync per file,
then syncs the folder once and reads the copy back; after the stop the final pass (finish_copy()) walks the stopped
home again and copies only what is not provably the same as what the pre-copy read (see _same_since). A file the
pre-copy holds is read once more and only its changed BLOCKs are written into it (fork #2198: SQLite checkpoints the
WAL into the database at the stop, so a whole copy of the database would make the stop grow with its size).

A copy folder without a finished manifest is incomplete and is never used (incomplete_copies lists them; the kit
deletes no data). A copy never goes over an old one, and restore() keeps a copy of every file it replaces under a
name with a time in it (kept_files lists them), and records which kept files are the old home until it is done.

Every change is made inside a journalled step (journal.py); the checks and the wait for a quiet point come first.
A guard (a second detached unit, started before T3 stops) waits for the run to end however it ends and starts T3
again if the run left it stopped, so a killed copy cannot leave T3 down.
"""
import contextlib, ctypes, datetime, errno, fcntl, hashlib, json, os, re, select, shutil, signal, sqlite3, stat, \
    subprocess, sys, tempfile, time

from golive import barrier, check as check_mod, handoff, journal, keptruntime, live, osadapter, pause, strays

KIT_BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), 'bin',
                       't3-golive')
MANIFEST, MANIFEST_VERSION = 'manifest.json', 1
OWNER_LOCK = 'server-owner.sqlite'  # upstream's ownership lock (serverOwnership.ts); never copied, never deleted
# Not copied: logs, this server's runtime record and ownership lock, and SQLite's -shm: it is only a shared-memory
# index that SQLite rebuilds from the WAL when the first connection opens the database, so a cold copy never needs it.
# Also never copied: a restore's leftover temp files (.<name>.golive-restore-<time>, from a restore stopped half-way)
# and the old files a restore kept (<name>.golive-aside-<time>): old data, not the home's, and as big as the database,
# and the record of a restore stopped half-way (RESTORE_MARK; a copy refuses while it is there).
RESTORE_TEMP, ASIDE = '.golive-restore-', '.golive-aside-'
RESTORE_MARK = 'golive-restore-unfinished.json'  # in userdata/ from before a restore's first removal until it is done
SKIP = frozenset({'logs', 'server-runtime.json', OWNER_LOCK, OWNER_LOCK + '-journal', RESTORE_MARK})
# Upstream's atomic write (packages/shared/src/atomicWrite.ts) makes a temp folder t3-write-<6 chars> beside the file
# it replaces and removes it after the rename: it never holds the home's data, at any depth, so it is never copied
# (a copy that walked into one while it went away failed: the laptop's first copy of 12-18).
T3_WRITE_TEMP = re.compile(r't3-write-[A-Za-z0-9]{6}')
# live walks (plan(live=True)): what T3 removed (ENOENT) or replaced by another kind (ENOTDIR, EINVAL) meanwhile
LIVE_GONE = (errno.ENOENT, errno.ENOTDIR, errno.EINVAL)
# A pre-copied file counts as unchanged at the stop only if its change time (ctime: set by the kernel on every write,
# truncate, chmod or rename onto it; no program can set it back) is the same as when the pre-copy read it AND is older
# than the pre-copy's start by this much. The kernel stamps ctime from a coarse clock (a tick of a few ms), so a write
# in the same tick as the pre-copy's look could leave ctime as it was; a file changed this close to the start, or
# later, is copied again in the stop window instead (as git's index does with "racily clean" files). This holds while
# the clock is not set back by more than this during a copy.
RACY_NS = 2 * 10**9
QUIET_GAP, STOP_WAIT, START_WAIT, POLL = 60, 120, 180, 1.0  # seconds; tests make them small
GUARD_WAIT = 30  # seconds for the guard to say it waits, before T3 may stop
GUARD_LOG = 'guard.log'
QUIET_WAIT_LOCK = 'quiet-wait.lock'
QUIET_WAIT_ACTIVE = 'quiet-wait.active'
HOOK_TIMEOUT, QUIET_TIMEOUT, CHUNK = 120, 30, 8 << 20
BLOCK = 4 << 20  # the part of a pre-copied file the stop window compares, and writes again when it changed
DEFAULT_RESTORE = (live.DATABASE, 'settings.json')
# Exact top-level files a rollback restores and a rehearsal reads: statev2.sqlite (with -wal/-journal) and
# settings.json. Providers, attachments, render tests, legacy state.sqlite and caches are neither restored by a
# rollback nor needed by startup/migrations.
ROLLBACK_FILES = frozenset(n for name in DEFAULT_RESTORE
                           for n in ([name, f'{name}-wal', f'{name}-journal'] if name.endswith('.sqlite') else [name]))
MB = 1024 * 1024
_FICLONE = 0x40049409  # Linux ioctl(dst_fd, FICLONE, src_fd): copy-on-write extent sharing (btrfs, XFS, etc.)
_BTRFS_IOC_FS_INFO = 0x8400941f  # Linux ioctl(fd, BTRFS_IOC_FS_INFO, buf): 1024-byte struct, fsid UUID at [16:32]
_CLONE_NOFOLLOW = 0x0001  # macOS APFS clonefile(2): do not follow symlinks
_clock = time.monotonic  # the stop limit's clock; tests change it


class Incomplete(Exception):
    """A copy that must not be used: no finished manifest, or files that do not match it."""


class WrongCopy(Exception):
    """A finished copy, but of another home or another T3 version than the caller names."""


def _stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _hash(path, deadline=None, drop_cache=False):
    """SHA256 of a file, read from disk (with drop_cache, the page cache is dropped first where the OS allows)."""
    return _size_and_hash(path, deadline, drop_cache)[1]


def _size_and_hash(path, deadline=None, drop_cache=False):
    with open(path, 'rb') as f:
        if drop_cache and hasattr(os, 'posix_fadvise'):
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        return _hash_stream(f, deadline)


def _hash_blocks(path):
    """(SHA256 of a file, [SHA256 digest of each BLOCK]), read from disk (the page cache dropped first)."""
    h, blocks = hashlib.sha256(), []
    with open(path, 'rb') as f:
        if hasattr(os, 'posix_fadvise'):
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        for block in iter(lambda: f.read(BLOCK), b''):
            h.update(block)
            blocks.append(hashlib.sha256(block).digest())
    return h.hexdigest(), blocks


def _hash_chunk(path, offset, length):
    """SHA256 digest of length bytes at offset in a file, read from disk (the page cache dropped first)."""
    with open(path, 'rb') as f:
        if hasattr(os, 'posix_fadvise'):
            os.posix_fadvise(f.fileno(), offset, length, os.POSIX_FADV_DONTNEED)
        f.seek(offset)
        return hashlib.sha256(f.read(length)).digest()


def _in_time(deadline):
    if deadline is not None and _clock() > deadline:
        raise TimeoutError('stopLimitSeconds passed; T3 is started again and this copy stays incomplete')


def _try_reflink_fd(src_fd, dst_fd):
    """Attempt a Linux FICLONE copy-on-write clone between open fds. Returns True on success, False if unsupported."""
    if not sys.platform.startswith('linux'):
        return False
    try:
        fcntl.ioctl(dst_fd, _FICLONE, src_fd)
        return True
    except OSError:
        return False


def _try_clonefile(src, dst):
    """Attempt a macOS APFS clonefile(2) without following symlinks. Returns True on success, False if unsupported."""
    if sys.platform != 'darwin':
        return False
    try:
        libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        rc = libc.clonefile(os.fsencode(src), os.fsencode(dst), _CLONE_NOFOLLOW)
        return rc == 0
    except OSError:
        return False


def _nocow(fd):
    # Linux FS_IOC_GETFLAGS, FS_NOCOW_FL. Only used after identifying btrfs.
    flags = bytearray(8)
    fcntl.ioctl(fd, 0x80086601 if sys.maxsize > 2**32 else 0x80046601, flags)
    return bool(int.from_bytes(flags[:4], sys.byteorder) & 0x00800000)


def supports_reflink(src_dir, dst_dir):
    """Runtime detection of copy-on-write reflink support between `src_dir` and `dst_dir` (never hard-coded by
    machine, never writes into `src_dir`). Returns True when a tiny file can be reflinked into `dst_dir`."""
    try:
        src_ex, dst_ex = _existing(src_dir), _existing(dst_dir)
        device = _device(src_ex)
        if device != _device(dst_ex):
            return False
    except OSError:
        return False
    if not (sys.platform.startswith('linux') or sys.platform == 'darwin'):
        return False
    # Prefer probing from an existing small regular file in src_ex (proves cross-subvolume compatibility on btrfs
    # with zero writes to src_ex and takes < 1 ms).
    probe_src = None
    try:
        for name in ('settings.json', *sorted(os.listdir(src_ex))[:16]):
            cand = os.path.join(src_ex, name)
            try:
                st = os.lstat(cand)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and 0 < st.st_size <= 65536:
                probe_src = cand
                break
    except OSError:
        pass
    tmp_src, tmp_dst = None, None
    try:
        if probe_src is None:
            fd, tmp_src = tempfile.mkstemp(prefix='.golive-reflink-src-', dir=dst_ex)
            try:
                os.write(fd, b'0' * 4096)
            finally:
                os.close(fd)
            probe_src = tmp_src
        if sys.platform == 'darwin':
            tmp_dst = os.path.join(dst_ex, f'.golive-reflink-dst-{os.getpid()}-{os.urandom(4).hex()}')
            return _try_clonefile(probe_src, tmp_dst)
        fd_out, tmp_dst = tempfile.mkstemp(prefix='.golive-reflink-dst-', dir=dst_ex)
        try:
            # Older databases can have different CoW flags from settings.json or their parent.
            # A successful tiny probe alone would then budget a reflink for a full database copy.
            if isinstance(device, tuple) and device[0] == 'btrfs':
                nocow = _nocow(fd_out)
                for name in ROLLBACK_FILES:
                    try:
                        fd = os.open(os.path.join(src_ex, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    except FileNotFoundError:
                        continue
                    try:
                        if not stat.S_ISREG(os.fstat(fd).st_mode) or _nocow(fd) != nocow:
                            return False
                    finally:
                        os.close(fd)
            fd_in = os.open(probe_src, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                return _try_reflink_fd(fd_in, fd_out)
            finally:
                os.close(fd_in)
        finally:
            os.close(fd_out)
    except OSError:
        return False
    finally:
        for p in (tmp_dst, tmp_src):
            if p is not None:
                try:
                    os.unlink(p)
                except OSError:
                    pass


def _restores_by_reflink(copy_dir, userdata):
    """Whether a restore's files, from the copy and from the home itself, will be reflinks. Tried beside the copy, never
    in the home (a refused restore changes nothing there): its files and the copy's both reflink there, and on btrfs a
    new file in the home gets the same CoW flag as one there (each takes its folder's)."""
    beside = os.path.dirname(os.path.normpath(copy_dir))
    if not (supports_reflink(userdata, beside) and supports_reflink(os.path.join(copy_dir, 'userdata'), beside)):
        return False
    try:
        if not isinstance(_device(userdata), tuple):  # not btrfs
            return True
        flags = []
        for folder in (userdata, beside):
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                flags.append(_nocow(fd))
            finally:
                os.close(fd)
        return flags[0] == flags[1]
    except OSError:
        return False


def reflink_overhead(total_bytes):
    """Conservative metadata/extent overhead for a reflinked copy (proportional to size, capped at 64 MB)."""
    return min(64 * MB, max(0, total_bytes // 100))


def copy_cost(size, reflink):
    return reflink_overhead(size) if reflink else size


def restore_cost(put, kept, reflink):
    # Each set has its own overhead cap. The kept set can include growth and SQLite's shared memory.
    return copy_cost(put, reflink) + copy_cost(kept, reflink)


def _hash_stream(f, deadline=None):
    """SHA256 and byte count of an open binary file from offset 0 (no page-cache drop; read_back uses _hash)."""
    f.seek(0)
    h, size = hashlib.sha256(), 0
    for chunk in iter(lambda: f.read(CHUNK), b''):
        _in_time(deadline)
        h.update(chunk)
        size += len(chunk)
    return size, h.hexdigest()


class _ReflinkRequired(OSError):
    """The space check allowed a clone only."""


class _SizeChanged(RuntimeError):
    """The length used to budget this file no longer holds."""


def _write_chunk(fd, dst, chunk, need, offset=None, allocated=0):
    """Charge only successful bytes, including short writes. statvfs cannot reserve space atomically:
    another writer can still race one bounded write. Keep the end-of-pass checks as well."""
    view = memoryview(chunk)
    while view:
        if need is not None and _free_bytes(os.path.dirname(dst)) < need:
            raise _ReflinkRequired(f'cannot reflink to {dst}: no room reserved for a plain copy')
        n = os.write(fd, view) if offset is None else os.pwrite(fd, view, offset)
        if not n:
            raise OSError(f'write to {dst} made no progress')
        if offset is not None:
            offset += n
        if need is not None:
            need -= max(0, n - allocated)
            allocated = max(0, allocated - n)
        view = view[n:]


def _copy_file(src, dst, deadline, mode, fallback_need=None, expected=None):
    """Copy src to a new file dst (never over one) and return (bytes, sha256 of what was read); fsynced. Uses a
    copy-on-write reflink (FICLONE on Linux, clonefile on macOS) where the filesystem supports it, falling back to a
    plain chunked copy only when the plan has room for it."""
    if expected is not None and os.stat(src).st_size != expected:
        raise _SizeChanged(f'{src} changed size before copying')
    if _try_clonefile(src, dst):
        os.chmod(dst, mode)
        fd = os.open(dst, os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        with open(dst, 'rb') as f:
            return _hash_stream(f, deadline)
    h, size = hashlib.sha256(), 0
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    try:
        with open(src, 'rb') as f:
            if _try_reflink_fd(f.fileno(), fd):
                os.fchmod(fd, mode)
                os.fsync(fd)
                size, digest = _hash_stream(f, deadline)
            elif fallback_need is not None and _free_bytes(os.path.dirname(dst)) < fallback_need:
                raise _ReflinkRequired(f'cannot reflink {src} to {dst}: no room reserved for a plain copy')
            else:
                limit = os.fstat(f.fileno()).st_size
                if expected is not None and limit != expected:
                    raise _SizeChanged(f'{src} changed size before copying ({expected} -> {limit} bytes)')
                for chunk in iter(lambda: f.read(CHUNK), b''):
                    _in_time(deadline)
                    if size + len(chunk) > limit:
                        raise _SizeChanged(f'{src} grew while being copied')
                    _write_chunk(fd, dst, chunk, None if fallback_need is None else fallback_need - size)
                    h.update(chunk)
                    size += len(chunk)
                os.fchmod(fd, mode)
                os.fsync(fd)
                digest = h.hexdigest()
    finally:
        os.close(fd)
    return size, digest


def _patch_file(src, dst, deadline, mode, blocks, copy_sig, reserve, shared, expected):
    """The stop window's copy of a file the pre-copy holds: src is read once, from disk, and each BLOCK whose digest
    is not the one in blocks (the pre-copy's read-back of dst) is written into dst in place; dst is then cut to src's
    length, given mode and fsynced. copy_sig: dst as the pre-copy left it (never another file at that name). Returns
    (bytes, sha256 of what was read, [(offset, length, digest)] of what was written)."""
    h, size, written = hashlib.sha256(), 0, []
    with open(src, 'rb') as f:
        if hasattr(os, 'posix_fadvise'):
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        fd = os.open(dst, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            if _sig(os.fstat(fd))[:2] != copy_sig[:2]:
                raise RuntimeError(f'{dst} is not the file the pre-copy wrote any more')
            if os.fstat(f.fileno()).st_size != expected:
                raise RuntimeError(f'{src} changed size before patching')
            for i, block in enumerate(iter(lambda: f.read(BLOCK), b'')):
                _in_time(deadline)
                h.update(block)
                digest = hashlib.sha256(block).digest()
                if i >= len(blocks) or blocks[i] != digest:
                    # A clone allocates rewritten blocks too. A plain file already has its original bytes.
                    end = size + len(block)
                    if end > expected:
                        raise RuntimeError(f'{src} grew while being patched')
                    extra = len(block) if shared else max(0, end - max(size, copy_sig[2]))
                    later = max(0, expected - max(end, copy_sig[2]))
                    _write_chunk(fd, dst, block, reserve + extra + later, size, len(block) - extra)
                    written.append((size, len(block), digest))
                size += len(block)
            os.ftruncate(fd, size)
            os.fchmod(fd, mode)
            os.fsync(fd)
        finally:
            os.close(fd)
    return size, h.hexdigest(), written


def _raise(error):
    raise error  # os.walk's onerror: an unreadable folder stops the copy instead of being skipped in silence


def _sig(st):
    """What says a file is still the one that was read: same inode, size, mtime, ctime and mode."""
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)


def plan(userdata, skip=frozenset(), live=False, sigs=None, only=ROLLBACK_FILES):
    """What a copy takes from userdata/: [{'path', 'kind', 'bytes', 'mode'[, 'target']}] top-down, and the total
    bytes. By default (`only=ROLLBACK_FILES`) takes only the files a rollback restores and a rehearsal reads
    (`statev2.sqlite`, its `-wal`/`-journal`, and `settings.json`), never descending into providers/, attachments/,
    render tests or caches. Plain files, folders and links; anything else (a socket, a fifo) is left out and named. A
    folder that cannot be read raises OSError (a copy that says complete must hold everything). T3's write temp folders
    (T3_WRITE_TEMP) are never taken. live=True: T3 runs and may change the home while it is walked, so an entry or
    folder below userdata/ that is gone or changed kind when it is looked at (ENOENT; ENOTDIR, a folder now a file;
    EINVAL, a link now something else) is left out: the final pass takes it as it is then; every other error still
    raises. sigs: a dict that gets _sig() of each planned file."""
    def onerror(error):
        if live and error.errno in LIVE_GONE and error.filename != userdata:
            return  # a folder T3 removed or replaced between its parent's listing and its own
        raise error
    entries, total, left_out = [], 0, []
    only_lower = frozenset(k.casefold() for k in only) if only is not None else None
    # fwalk, not walk: it lists each folder through a handle it opened and checked to be the folder lstat saw, so a
    # folder T3 swaps for a link at any moment is never listed through the link (walk lists by path, later)
    for d, dirs, names, dir_fd in os.fwalk(userdata, onerror=onerror, follow_symlinks=False):
        rel_d = os.path.relpath(d, userdata)
        for n in sorted(dirs + names):
            rel = n if rel_d == '.' else f'{rel_d}/{n}'
            if rel_d == '.' and ((only_lower is not None and n.casefold() not in only_lower) or n in SKIP or n in skip
                                 or n.endswith('-shm') or ASIDE in n or (n.startswith('.') and RESTORE_TEMP in n)):
                if n in dirs:
                    dirs.remove(n)
                continue
            try:
                st = os.lstat(n, dir_fd=dir_fd)
                target = os.readlink(n, dir_fd=dir_fd) if stat.S_ISLNK(st.st_mode) else None
            except OSError as e:
                if not ((live and e.errno in LIVE_GONE)
                        or (e.errno == errno.ENOENT and n in dirs and T3_WRITE_TEMP.fullmatch(n))):
                    e.filename = os.path.join(d, n)
                    raise
                st = None  # gone or replaced: T3 changed it (live), or a write temp folder went away
            if st is None or (stat.S_ISDIR(st.st_mode) and T3_WRITE_TEMP.fullmatch(n)):
                if n in dirs:
                    dirs.remove(n)
                continue
            if n in dirs and not stat.S_ISDIR(st.st_mode):
                dirs.remove(n)  # listed as a folder, a link or file now (T3 swapped it): the walk goes only where the
                # plan has a folder, so nothing is ever planned below a link (a copy never writes through one)
            mode = stat.S_IMODE(st.st_mode)
            if stat.S_ISLNK(st.st_mode):
                entries.append({'path': rel, 'kind': 'link', 'target': target})
            elif stat.S_ISDIR(st.st_mode):
                entries.append({'path': rel, 'kind': 'dir', 'mode': mode})
            elif stat.S_ISREG(st.st_mode):
                entries.append({'path': rel, 'kind': 'file', 'bytes': st.st_size, 'mode': mode})
                total += st.st_size
                if sigs is not None:
                    sigs[rel] = _sig(st)
            else:
                left_out.append(rel)
        dirs.sort()
    return entries, total, left_out


LINK_HOPS = 40  # Linux's own limit on links followed in one path


def link_leaves(rel, look):
    """Why following the link at `rel` ('/'-joined, inside a tree) leaves that tree, or None when it, and every link
    it leads through, stays inside. look(path) gives the target of the link at a path of the tree, None for anything
    else (a folder, a file, nothing: a dangling remainder is taken as it reads). Out: an absolute target (in a copy
    it still names its old place), a '..' above the tree, more than LINK_HOPS links (a loop). A '..' after a link
    applies to where that link leads, as in the kernel, so 'up/../x' with up -> '../..' leaves."""
    parts, hops = rel.split('/'), 0
    cur, todo = parts[:-1], parts[-1:]
    while todo:
        name = todo.pop(0)
        if name in ('', '.'):
            continue
        if name == '..':
            if not cur:
                return f'{"/".join(parts)} goes above the tree'
            cur.pop()
            continue
        here = '/'.join(cur + [name])
        target = look(here)
        if target is None:
            cur.append(name)
            continue
        hops += 1
        if hops > LINK_HOPS:
            return f'more than {LINK_HOPS} links (a loop)'
        if target.startswith('/'):
            return f'{here} -> {target} is absolute'
        todo[:0] = target.split('/')
    return None


def links_out(entries):
    """[(path, why)] of the planned links (plan()) that lead out of the copied tree, or through a link that does."""
    links = {e['path']: e['target'] for e in entries if e['kind'] == 'link'}
    found = [(rel, link_leaves(rel, links.get)) for rel in links]
    return [(rel, why) for rel, why in found if why is not None]


def copy_userdata(run, home, dest, deadline, skip=frozenset(), inside=False, reserve=0):
    """The cold copy (in a step): every planned entry into dest/userdata, hashing what is read. dest is new.
    skip: more top-level names to leave out (rehearse's clone leaves out secrets/). inside (rehearse's clone): a link
    that leads out of the copied tree (links_out) is left out and named in left_out, decided on the plan, before
    anything is made, so the copy never holds one, whatever was added since an earlier look."""
    run.require_step('cold copy')
    userdata = os.path.join(home, 'userdata')
    entries, total, left_out = plan(userdata, skip)
    remaining = total + reserve
    if inside:
        out = dict(links_out(entries))
        entries = [e for e in entries if e['path'] not in out]
        left_out += [f'{rel} (a link out of the copied tree: {why})' for rel, why in out.items()]
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    os.mkdir(dest, 0o700)  # FileExistsError: never over an old copy
    os.mkdir(os.path.join(dest, 'userdata'), 0o700)
    for e in entries:
        src, dst = os.path.join(userdata, e['path']), os.path.join(dest, 'userdata', e['path'])
        if e['kind'] == 'dir':
            os.mkdir(dst, 0o700)
        elif e['kind'] == 'link':
            os.symlink(e['target'], dst)
        else:
            size, e['sha256'] = _copy_file(src, dst, deadline, e['mode'], remaining, e['bytes'])
            remaining -= size
            if size != e['bytes']:
                raise RuntimeError(f'{src} changed size while T3 was stopped ({e["bytes"]} -> {size} bytes)')
    for d, dirs, _ in os.walk(os.path.join(dest, 'userdata'), onerror=_raise):
        _fsync_dir(d)
    _fsync_dir(dest)
    _fsync_dir(os.path.dirname(dest))
    return entries, total, left_out


def _syncfs(path):
    """One sync of the filesystem that holds path (keptruntime._syncfs): the pre-copy's files and folders reach the
    disk in one go, not one fsync each."""
    keptruntime._syncfs(path)


def _precopy_file(src, dst, need):
    """Return bytes, digest, signatures before and after the read and whether blocks are shared.
    Return None if the file went away or changed kind. The final pass decides what to keep.
    For a plain copy, need(size) includes the rest of the pass and the work after it."""
    try:
        fd_in = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):  # gone, a link now, or below what is no folder now
            return None
        raise
    try:
        before = os.fstat(fd_in)
        if not stat.S_ISREG(before.st_mode):
            return None
        if _try_clonefile(src, dst):
            os.chmod(dst, stat.S_IMODE(before.st_mode))
            after = os.fstat(fd_in)
            with open(dst, 'rb') as f:
                size, digest = _hash_stream(f)
            return size, digest, _sig(before), _sig(after), True
        h, size = hashlib.sha256(), 0
        reflinked = False
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        try:
            if _try_reflink_fd(fd_in, fd):
                os.fchmod(fd, stat.S_IMODE(before.st_mode))
                reflinked = True
            else:
                # fstat can differ from the walk. Bound the read too: a live WAL can keep growing.
                required = need(before.st_size)
                if _free_bytes(os.path.dirname(dst)) < required:
                    raise journal.Refused(f'cannot reflink {src} to {dst}: no room reserved for a plain copy')
                while size < before.st_size and (chunk := os.read(fd_in, min(CHUNK, before.st_size - size))):
                    try:
                        _write_chunk(fd, dst, chunk, required - size)
                    except _ReflinkRequired as e:
                        raise journal.Refused(str(e)) from None
                    h.update(chunk)
                    size += len(chunk)
                os.fchmod(fd, stat.S_IMODE(before.st_mode))  # the mode of the file read, not the walk's look at the name
        finally:
            os.close(fd)
        after = os.fstat(fd_in)
        if reflinked:
            with open(dst, 'rb') as f:
                size, digest = _hash_stream(f)
            return size, digest, _sig(before), _sig(after), True
        return size, h.hexdigest(), _sig(before), _sig(after), False
    finally:
        os.close(fd_in)


def precopy(run, home, dest, made, rollout_copy=False, reserve=None):
    """The pre-copy (in a step, while T3 runs): every planned entry of the live home into the new folder
    dest/userdata, one sync of the folder at the end, then every copied file read back from disk. Returns what it
    holds, {path: ('dir',) | ('link', target) | ('file', sha256, _sig, settled, copy _sig, blocks, shared)}: settled when
    the file did not change while it was read and its ctime is older than the pre-copy's start by RACY_NS
    (_same_since); copy _sig is the copy's file as this left it (finish_copy checks that nothing changed it since);
    blocks the digest of each BLOCK of the copy's file as read back (finish_copy writes only the others). What T3
    removes or replaces while this runs is left out or taken as it was: finish_copy() puts it right after the stop.
    dest is new (never over an old copy): once this made it, it is appended to made (dropped_if_unused's list), so
    only a folder this run made is ever removed. A pre-copy that fails leaves it for the caller to remove (drop)."""
    run.require_step('pre-copy')
    userdata, out = os.path.join(home, 'userdata'), os.path.join(dest, 'userdata')
    began = time.time_ns()
    entries, total, _ = plan(userdata, live=True)
    remaining = total
    # Rollout can estimate individual writes cheaply. Full pass checks always probe the current target.
    reserve = getattr(reserve, 'for_file', reserve)
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    os.mkdir(dest, 0o700)  # FileExistsError: never over an old copy
    made.append(dest)
    with open(os.path.join(dest, PRE_COPY_MARK), 'x') as f:  # whose pre-copy this is (drop_left_pre_copies)
        f.write(run.id)
    if rollout_copy:
        with open(os.path.join(dest, ROLLOUT_COPY_MARK), 'x') as f:  # scratch rehearsal copy owned by a rollout
            f.write(run.id)
    os.mkdir(out, 0o700)
    held = {}
    for e in entries:
        rel = e['path']
        src, dst = os.path.join(userdata, rel), os.path.join(out, rel)
        if e['kind'] == 'dir':
            os.mkdir(dst, 0o700)
            held[rel] = ('dir',)
        elif e['kind'] == 'link':
            os.symlink(e['target'], dst)
            held[rel] = ('link', e['target'])
        else:
            planned = e['bytes']
            remaining -= planned

            def need(size, later=remaining, other=total - planned):
                return size + later + (reserve(other + size) if reserve else 0)

            got = _precopy_file(src, dst, need)
            if got is not None:
                size, digest, before, after, shared = got
                total += size - planned
                settled = (after == before and size == before[2] and before[4] < began - RACY_NS)
                held[rel] = ('file', digest, before, settled, shared)
    _syncfs(dest)
    for rel, h in held.items():
        if h[0] == 'file':
            got, blocks = _hash_blocks(os.path.join(out, rel))
            if got != h[1]:
                raise RuntimeError(f'pre-copy read-back: {os.path.join(out, rel)} has sha256 {got}, the pre-copy '
                                   f'read {h[1]}')
            held[rel] = h[:4] + (_sig(os.lstat(os.path.join(out, rel))), blocks, h[4])
    return held


def _shared_changes(src, size, blocks):
    """Match _patch_file's whole changed blocks, including the last partial block. Bound reads on a live WAL."""
    changed = 0
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as f:
        for i, offset in enumerate(range(0, size, BLOCK)):
            length = min(BLOCK, size - offset)
            block = f.read(length)
            if len(block) != length:
                raise journal.Refused(f'{src} changed size during the space check; T3 was not stopped')
            if i >= len(blocks) or blocks[i] != hashlib.sha256(block).digest():
                changed += len(block)
        if os.fstat(fd).st_size != size:
            raise journal.Refused(f'{src} changed size during the space check; T3 was not stopped')
    return changed


def check_precopy(cfg, held, reserve):
    """Check the synced copy before stopping. Only compare shared blocks if a full rewrite might not fit."""
    data = os.path.join(cfg.home, 'userdata')
    sigs = {}
    entries, total, _ = plan(data, live=True, sigs=sigs)
    need = reserve(total)
    shared = []
    for e in entries:
        if e['kind'] != 'file':
            continue
        rel, size = e['path'], e['bytes']
        h = held.get(rel)
        if not h or h[0] != 'file':
            need += size
        elif not h[6]:
            need += max(0, size - h[4][2])
        elif not _same_since(h, e, sigs):
            shared.append((os.path.join(data, rel), size, h[5]))
    free = _free_bytes(cfg.backup_dir)
    if need <= free < need + sum(size for _, size, _ in shared):
        need += sum(_shared_changes(src, size, blocks) for src, size, blocks in shared)
        free = _free_bytes(cfg.backup_dir)
    if free < need:
        raise journal.Refused(f'{cfg.backup_dir}: not enough free disk after the pre-copy; T3 was not stopped')


def precopy_problem(cfg, held, reserve):
    """The barrier and hooks may have taken a long time. A refusal here must still run the post hooks."""
    try:
        check_precopy(cfg, held, reserve)
    except (OSError, journal.Refused) as e:
        return str(e)
    return None


def _same_since(held, entry, sigs):
    """True when the pre-copy's entry stands for the stopped home's entry as it is: the same kind; a link to the
    same target; a file whose _sig is what the pre-copy saw, settled (see RACY_NS)."""
    if entry is None or held[0] != entry['kind']:  # gone from the stopped home, or another kind now
        return False
    if held[0] == 'link':
        return held[1] == entry['target']
    return held[0] == 'dir' or (held[3] and held[2] == sigs.get(entry['path']))


def _still_there(path, held):
    """True when the pre-copy's entry at path (in the copy) is as the pre-copy left it: the folder waits for the stop,
    often for long, and an owner or a tool may remove or change what is in it meanwhile."""
    try:
        st = os.lstat(path)
        if held[0] == 'link':
            return stat.S_ISLNK(st.st_mode) and os.readlink(path) == held[1]
    except (FileNotFoundError, NotADirectoryError):
        return False
    return stat.S_ISDIR(st.st_mode) if held[0] == 'dir' else _sig(st) == held[4]


def finish_copy(run, home, dest, deadline, held, reserve=None):
    """The final pass (in the step "cold-copy", T3 stopped, within the stop limit): walks the stopped home and makes
    dest/userdata exactly its plan. What the pre-copy (held) holds that is the same (_same_since) stays, with the
    sha256 the pre-copy read and read back. A file still a file, whose copy is as the pre-copy left it, gets only
    its changed BLOCKs (_patch_file); the rest is removed (deepest first) and what the home has is copied as
    copy_userdata does, one fsync each. Returns (entries, total, left_out, fresh): fresh are the files copied
    now, the only ones the stop window's read-back must read: a whole copy both sides, a patched file
    ('rewritten': [(offset, length, digest)], 'size') the parts written into the copy; their 'bytes' are the bytes
    written now. Only the folders whose entries changed now are synced again (the pre-copy synced the rest)."""
    run.require_step('cold copy')
    userdata, out = os.path.join(home, 'userdata'), os.path.join(dest, 'userdata')
    sigs = {}
    entries, total, left_out = plan(userdata, sigs=sigs)
    planned = {e['path']: e for e in entries}
    there = {rel for rel, h in held.items() if _still_there(os.path.join(out, rel), h)}
    stale = {rel for rel, h in held.items() if not (rel in there and _same_since(h, planned.get(rel), sigs))}
    patch = {rel for rel in stale & there if held[rel][0] == 'file' == (planned.get(rel) or {}).get('kind')}
    touched = set()
    for rel in sorted(stale - patch, key=lambda r: r.count('/'), reverse=True):  # a folder's entries first
        _in_time(deadline)
        path = os.path.join(out, rel)
        try:
            if held[rel][0] == 'dir':
                os.rmdir(path)  # its entries went first; anything else in it is not the pre-copy's: stop, never delete
            else:
                os.unlink(path)
        except FileNotFoundError:
            pass  # removed from the copy since the pre-copy (_still_there): copied again below
        touched.add(os.path.dirname(rel))
    # Files already held need no second full allocation. Count new files and extensions still to come.
    remaining = reserve(total) if reserve else 0
    due = {e['path']: max(0, e['bytes'] - (held[e['path']][4][2] if e['path'] in patch else 0))
           for e in entries if e['kind'] == 'file' and (e['path'] not in held or e['path'] in stale)}
    remaining += sum(due.values())
    fresh = []
    for e in entries:
        rel = e['path']
        if rel in held and rel not in stale:
            if e['kind'] == 'file':
                e['sha256'] = held[rel][1]
            continue
        _in_time(deadline)
        src, dst = os.path.join(userdata, rel), os.path.join(out, rel)
        if rel in patch:
            remaining -= due[rel]
            size, e['sha256'], rewritten = _patch_file(src, dst, deadline, e['mode'], held[rel][5], held[rel][4],
                                                       remaining, held[rel][6], e['bytes'])
            if size != e['bytes']:
                raise RuntimeError(f'{src} changed size while T3 was stopped ({e["bytes"]} -> {size} bytes)')
            fresh.append({'path': rel, 'kind': 'file', 'sha256': e['sha256'], 'size': size, 'rewritten': rewritten,
                          'bytes': sum(n for _, n, _ in rewritten)})
            continue
        if e['kind'] == 'dir':
            os.mkdir(dst, 0o700)
        elif e['kind'] == 'link':
            os.symlink(e['target'], dst)
        else:
            size, e['sha256'] = _copy_file(src, dst, deadline, e['mode'], remaining, e['bytes'])
            remaining -= size
            if size != e['bytes']:
                raise RuntimeError(f'{src} changed size while T3 was stopped ({e["bytes"]} -> {size} bytes)')
            fresh.append(e)
        touched.add(os.path.dirname(rel))
    for rel in sorted(touched, key=lambda r: r.count('/'), reverse=True):
        path = os.path.join(out, rel)
        if os.path.isdir(path) and not os.path.islink(path):
            _fsync_dir(path)
    _fsync_dir(out)
    _fsync_dir(dest)
    _fsync_dir(os.path.dirname(dest))
    return entries, total, left_out, fresh


def drop(run, backup_dir, dest):
    """Remove this run's own pre-copy (in a step), when the run ends before the stop: it has no manifest, is never
    used and is as big as the home. Only a folder named as a copy, right inside backupDir, and with no manifest."""
    run.require_step('drop pre-copy')
    name = os.path.basename(dest)
    if (os.path.dirname(dest) != backup_dir or not name.startswith(('t3-copy-', 't3-switch-'))
            or os.path.lexists(os.path.join(dest, MANIFEST))):
        raise RuntimeError(f'{dest} is not a pre-copy this run may remove')
    if os.path.lexists(dest):
        shutil.rmtree(dest)


# in a pre-copy folder: the id of the run that made it, so only that run's own pre-copy is ever removed
PRE_COPY_MARK = '.golive-pre-copy'
# in a copy folder taken by a rollout solely as rehearsal input: removed if the rollout fails or stops before switch
ROLLOUT_COPY_MARK = '.golive-rollout-copy'


@contextlib.contextmanager
def dropped_if_unused(run, backup_dir, dest, stopping):
    """Around a run from its pre-copy on: a refusal or error that ends the run while stopping() is false (copy: no
    copy at the stop began, and T3 was never stopped or runs again, verified; switch: before the stop) removes the
    pre-copy (step "drop-pre-copy") as the run ends, if this run made it (the
    list this yields, which precopy fills). From the stop on, the folder is kept, as every copy after a failure is
    (an incomplete one is never used; the owner looks): never a home-sized delete while T3 may be down. A kill, a
    drop that failed, or one kept that way leaves it for the next run, which removes it if the copy at the stop
    never began (drop_left_pre_copies)."""
    made = []
    try:
        yield made
    except BaseException as e:
        if not made or stopping() or not isinstance(e, Exception):
            raise  # a kill-like interrupt leaves it, as a kill does: the next run removes it (drop_left_pre_copies)
        try:
            with run.step('drop-pre-copy', dest=dest, throwaway=True):
                drop(run, backup_dir, dest)
        except Exception as d:  # noqa: BLE001  (the run's own error comes first)
            e.add_note(f'its pre-copy {dest} could not be removed ({type(d).__name__}: {d}); it has no manifest and is '
                       'never used')
        raise


def drop_left_pre_copies(run, backup_dir, state_dir):
    """First in a copy or switch run (the lock held, before any check: a leftover must never be why there is no
    room): remove the pre-copy folders earlier runs left behind (killed, or their own drop failed or never ran)
    that are only a pre-copy: the journal names the folder in that run's step "pre-copy", the run never began its
    copy at the stop (step "cold-copy"), and the folder's PRE_COPY_MARK names that run (so never another run's
    folder of the same name). Each in a step "drop-pre-copy"; one that cannot be removed is journalled as the
    step's error and stays (status names it): it never blocks this run. Returns the folders it removed."""
    runs, _ = journal.read(state_dir)
    gone = []
    for r in runs:
        started = [s for s in r['steps'] if s['phase'] == 'started']
        if r['id'] == run.id or any(s['step'] == 'cold-copy' for s in started):
            continue
        for s in started:
            dest = (s['data'] or {}).get('dest') if s['step'] == 'pre-copy' else None
            if not isinstance(dest, str) or os.path.dirname(dest) != backup_dir or dest in gone:
                continue  # in a backupDir this machine no longer uses: the owner's (status)
            try:
                with open(os.path.join(dest, PRE_COPY_MARK)) as f:
                    if f.read() != r['id']:
                        continue  # another run's folder of the same name
            except (FileNotFoundError, NotADirectoryError):
                continue  # gone already, or never marked (killed before): the owner's (status)
            with run.step('drop-pre-copy', dest=dest, run=r['id'], throwaway=True) as facts:
                try:
                    drop(run, backup_dir, dest)
                    gone.append(dest)
                except Exception as e:  # noqa: BLE001  it stays, named by status; this run goes on
                    facts['error'] = f'{type(e).__name__}: {e}'
    return gone


def read_back(home, dest, entries, deadline):
    """Read from disk again what the stop window copied (finish_copy's fresh): a file copied whole, both sides must
    match the hash taken while copying; a patched file, each part written into the copy must match the digest of
    what was read (the home was read once, and the pre-copy read back the copy's other parts)."""
    for e in entries:
        if e['kind'] != 'file':
            continue
        if 'rewritten' in e:
            path = os.path.join(dest, 'userdata', e['path'])
            if os.stat(path).st_size != e['size']:
                raise RuntimeError(f'read-back: {path} is not {e["size"]} bytes long')
            for offset, length, digest in e['rewritten']:
                _in_time(deadline)
                if _hash_chunk(path, offset, length) != digest:
                    raise RuntimeError(f'read-back: {path} differs at bytes {offset}..{offset + length} from what '
                                       'the copy read')
            continue
        for side in (os.path.join(dest, 'userdata', e['path']), os.path.join(home, 'userdata', e['path'])):
            got = _hash(side, deadline, drop_cache=True)
            if got != e['sha256']:
                raise RuntimeError(f'read-back: {side} has sha256 {got}, the copy read {e["sha256"]}')


def write_manifest(run, dest, manifest):
    """The last write of a copy: manifest.json through a temp file and a rename, fsynced."""
    run.require_step('manifest')
    tmp = os.path.join(dest, f'.{MANIFEST}.tmp')
    with open(tmp, 'x', encoding='utf-8') as f:
        json.dump(manifest, f, separators=(',', ':'), sort_keys=True)  # compact: a million entries, in the stop window
        f.flush()
        os.fsync(f.fileno())
    os.rename(tmp, os.path.join(dest, MANIFEST))
    _fsync_dir(dest)


def read_manifest(copy_dir, home=None, live_version=None):
    """The manifest of a finished copy; Incomplete when it has none, or one this kit cannot read. With home and
    live_version, WrongCopy unless the copy was taken of that home while that T3 version served it."""
    path = os.path.join(copy_dir, MANIFEST)
    try:
        with open(path, encoding='utf-8') as f:
            m = json.load(f)
    except FileNotFoundError:
        raise Incomplete(f'{copy_dir} has no {MANIFEST}: the copy is incomplete and is never used') from None
    except (OSError, ValueError) as e:
        raise Incomplete(f'{path} cannot be read ({e}): the copy is not used') from None
    if not (isinstance(m, dict) and m.get('manifestVersion') == MANIFEST_VERSION and m.get('complete') is True
            and isinstance(m.get('files'), list)):
        raise Incomplete(f'{path} is not a finished manifest of version {MANIFEST_VERSION}: the copy is not used')
    if home is not None and m.get('home') != os.path.normpath(home):
        raise WrongCopy(f'{copy_dir} is a copy of {m.get("home")}, not of {os.path.normpath(home)}')
    if live_version is not None and m.get('liveVersion') != live_version:
        raise WrongCopy(f'{copy_dir} was taken under t3 {m.get("liveVersion")}, not {live_version}: the data may '
                        'not match that build')
    return m


def _verified_size(copy_dir, entry):
    """Count the same bytes we hash. The restore budget relies on both matching the manifest."""
    path = os.path.join(copy_dir, 'userdata', str(entry.get('path')))
    try:
        size, digest = _size_and_hash(path, drop_cache=True)
    except OSError as err:
        raise Incomplete(f'{path} cannot be read ({err}): the copy is not used') from None
    if type(entry.get('bytes')) is not int or entry['bytes'] != size or entry.get('sha256') != digest:
        raise Incomplete(f'{path} does not match its manifest: the copy is not used')
    return size


def verify_copy(copy_dir, home=None, live_version=None):
    """Check identity and lengths against the same manifest used to verify file contents."""
    m = read_manifest(copy_dir, home, live_version)
    for e in m['files']:
        if isinstance(e, dict) and e.get('kind') == 'file':
            _verified_size(copy_dir, e)
    return m


def incomplete_copies(backup_dir):
    """Read only: [(folder, bytes)] of the copy folders (t3-copy-*, and the switch's t3-switch-*) in backup_dir with
    no finished manifest, left by a copy killed or failed half-way. They are never used, and the kit deletes no
    data (only a run's own pre-copy when that run ends before it began to stop T3: dropped_if_unused): the owner
    removes them (a copy names them, and a refusal for free disk counts them)."""
    try:
        names = sorted(n for n in os.listdir(backup_dir) if n.startswith(('t3-copy-', 't3-switch-')))
    except FileNotFoundError:
        return []
    found = []
    for n in names:
        folder = os.path.join(backup_dir, n)
        if os.path.islink(folder) or not os.path.isdir(folder):
            continue
        try:
            read_manifest(folder)
            continue
        except Incomplete:
            pass
        size = 0
        for d, _, files in os.walk(folder):
            for f in files:
                try:
                    size += os.lstat(os.path.join(d, f)).st_size
                except OSError:
                    pass
        found.append((folder, size))
    return found


REMOVING = '.removing-'  # a copy folder renamed so before its removal (prune.py): no copy any more


def leftovers(backup_dir):
    """Read only: the copy folders whose removal (prune.py) stopped half-way; the next verified switch finishes them."""
    try:
        names = sorted(os.listdir(backup_dir))
    except FileNotFoundError:
        return []
    return [os.path.join(backup_dir, n) for n in names
            if n.startswith(REMOVING) and n[len(REMOVING):].startswith(('t3-copy-', 't3-switch-'))]


def kept_files(home):
    """Read only: [(path, bytes)] of the files restores kept in userdata/ (<name>.golive-aside-<time>[-n]), each
    as big as what it kept. Never copied and never removed by the kit: the owner removes them once sure, except
    those a restore stopped half-way names in RESTORE_MARK (the old home until that restore is run again)."""
    userdata = os.path.join(home, 'userdata')
    try:
        names = sorted(n for n in os.listdir(userdata) if ASIDE in n and not n.startswith('.'))
    except FileNotFoundError:
        return []
    found = []
    for n in names:
        try:
            found.append((os.path.join(userdata, n), os.lstat(os.path.join(userdata, n)).st_size))
        except FileNotFoundError:
            pass
    return found


def stopped_restore(home, copy_dir=None):
    """Read only: the record (RESTORE_MARK) a restore stopped half-way left in userdata/, or None. Its 'oldHome'
    names the kept files that are the home as it was before that restore; its 'alsoKept' (when there) what reruns
    kept from the half-way home; its 'names' the files that restore put back; its 'sums' the SHA256 of each kept
    file; its 'copy' and 'alsoCopies' the copies it and its reruns restored from. None as well when the old home
    was moved back by hand (see _read_record; copy_dir, the copy about to be restored, counts as one of the record's
    copies). RuntimeError when the record cannot be read (which kept files are the old home is then unknown), or
    when the old home was put back only in part or with a file of the half-way home left: the owner looks."""
    record, stale = _read_record(home, copy_dir)
    return None if stale else record


def _file_sum(path):
    """SHA256 of a regular file, None for anything else or nothing."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
    except FileNotFoundError:
        return None
    return _hash(path, drop_cache=True)


def _copy_sums(mark, copy_dir=None):
    """({name: {SHA256}} of the files the copies a restore record names (and copy_dir) hold, by their manifests;
    [those copies whose manifest cannot be read, so what they hold is unknown]; {name: {first WAL_HEADER bytes}} of
    each -wal those copies hold that still matches its manifest SHA256; {name: [path]} of each -wal of those copies
    that is gone or no longer matches its manifest SHA256 (someone opened the copy's database in place), so its
    header proves nothing: what begins with it is unknown, as with a copy that cannot be read)."""
    copies = [mark.get('copy')] + list(mark.get('alsoCopies', [])) + ([copy_dir] if copy_dir else [])
    sums, unread, heads, changed = {}, [], {}, {}
    for c in dict.fromkeys(os.path.normpath(c) if isinstance(c, str) else c for c in copies):
        try:
            if not isinstance(c, str):
                raise Incomplete('the record names no copy')
            m = read_manifest(c)
        except Incomplete:
            unread.append(c if isinstance(c, str) else '(the record names no copy)')
            continue
        for e in m['files']:
            if isinstance(e, dict) and e.get('kind') == 'file' and isinstance(e.get('path'), str):
                sums.setdefault(e['path'], set()).add(e.get('sha256'))
                if e['path'].endswith('-wal') and '/' not in e['path']:
                    wal = os.path.join(c, 'userdata', e['path'])
                    try:
                        digest = _file_sum(wal)
                    except OSError:
                        digest = None
                    if digest is None or digest != e.get('sha256'):  # gone, unreadable, or other bytes
                        changed.setdefault(e['path'], []).append(wal)
                        continue
                    head = _wal_head(wal)
                    if head is not None:  # None: shorter than a header (an empty -wal), as its manifest says
                        heads.setdefault(e['path'], set()).add(head)
    return sums, unread, heads, changed


WAL_HEADER = 32  # SQLite's WAL header: magic, version, page size, checkpoint count, the two salts, its checksum


WAL_FRAME_HEADER = 24  # before each page in a WAL; a frame is this and one page


def _wal_head(path):
    """The WAL header of a regular file at path (None when it is shorter or not a regular file). The salts in it
    are new each time SQLite starts a WAL over: a WAL that begins with a copy's header holds that copy's frames,
    whatever was appended after them."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, 'rb') as f:
            head = f.read(WAL_HEADER)
    except OSError:
        return None
    return head if len(head) == WAL_HEADER else None


def _wal_begins_with(path, sha256):
    """True when the WAL at path begins with exactly the bytes of that SHA256, up to its header or a whole frame
    after it (a record holds a kept file's SHA256, not its length; a WAL ends on a whole frame). SQLite only appends
    to a WAL until it starts it over, so a WAL that was moved back and appended to since begins with the bytes it
    had when it was kept. False for anything else: no SHA256, not a regular file, no WAL page size in its header,
    other bytes, or a kept length that is not a whole number of frames."""
    try:
        if not sha256 or not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        with open(path, 'rb') as f:
            head = f.read(WAL_HEADER)
            page = int.from_bytes(head[8:12], 'big')
            if len(head) != WAL_HEADER or not 512 <= page <= 65536 or page & (page - 1):
                return False
            h = hashlib.sha256(head)
            while h.hexdigest() != sha256:
                frame = f.read(WAL_FRAME_HEADER + page)
                if len(frame) != WAL_FRAME_HEADER + page:
                    return False
                h.update(frame)
            return True
    except OSError:
        return False


def _them(names, one='it', more='them'):
    return one if len(names) == 1 else more


def _pending_keeps(userdata, mark):
    """Read either side of each recorded rename. Missing files here cannot mean a manual put-back."""
    pending = mark.get('pending')
    if not isinstance(pending, dict) or not pending:
        raise RuntimeError('invalid pending restore record')
    staged = {}
    for name, item in pending.items():
        tmp = item.get('temp') if isinstance(item, dict) else None
        base = name.split(ASIDE)[0]
        if (
            name not in _record_names(mark)
            or not isinstance(tmp, str)
            or not base
            or not re.fullmatch(re.escape(f'.{base}{RESTORE_TEMP}') + r'[0-9]{8}T[0-9]{6}Z-aside(-[0-9]+)?', tmp)
            or tmp in staged.values()
            or tmp in _record_names(mark)
        ):
            raise RuntimeError(f'invalid pending restore name for {name}')
        src, dst = os.path.join(userdata, tmp), os.path.join(userdata, name)
        if os.path.lexists(src) == os.path.lexists(dst):
            raise RuntimeError(f'expected exactly one of {src} and {dst} during restore')
        if os.path.lexists(src):
            staged[name] = tmp
        path = src if name in staged else dst
        if 'link' in item:
            valid = os.path.islink(path) and os.readlink(path) == item['link']
        else:
            digest = mark.get('sums', {}).get(name)
            valid = digest is not None and _file_sum(path) == digest
        if not valid:
            raise RuntimeError(f'{path} differs from the pending restore record')
    return staged


def _read_record(home, copy_dir=None):
    """(record, stale) of RESTORE_MARK: (None, False) when there is none. Stale when the old home was put back by
    hand in full by moving: every file 'oldHome' names is gone from its kept name and back in the home (a kept -shm
    need not go back). A kept file gone while the home's file of that name holds the bytes of a copy's file (by the
    copy's manifest; one the record's copies restored, or copy_dir) and the kept file did not ('sums') is not moved
    back: it was deleted, and the home holds the half-way home's file. When a copy the record names cannot be read,
    a kept file gone is taken as moved back only when the home's file holds the kept file's bytes ('sums'); the same
    for a kept -wal when a copy's -wal of that name is gone or no longer matches its manifest (its header then
    proves nothing). And the same for a kept -wal gone while the home's -wal begins with the header of a copy's
    -wal: the copy's frames with a T3's after them, or the old WAL moved back and appended to since (a WAL the copy
    was taken with keeps its header). Those two are told apart by the kept bytes (fork #300): a -wal that begins
    with exactly the kept -wal's bytes ('sums', see _wal_begins_with), which are not also a copy's -wal's, was
    moved back and appended to: the home is the old home. Otherwise it cannot be told, and is not moved back. And the
    home then holds no -wal, -journal or -shm of a database the record names that the old home did not have: such a
    file is the half-way home's (the copy's WAL, or what a T3 started after the stop wrote), and next to the old
    database it would serve, or on the first checkpoint write, another database's pages.
    No kept file gone, and each (but a -shm) holding the same bytes as the home's file of its name: copied back, or
    a restore stopped once its kept files were written. The home is then the old home and the record stays live
    (a rerun names its kept files as the old home again), but the same check for a file the old home did not have
    runs.
    RuntimeError, before any data changes, when the record cannot be read, or the old home is put back only in part (a
    rerun would keep that mix as the old home and name no more the kept files still out, such as the WAL with the
    commits), or a file of the half-way home is left beside it; the message names the files and whose each is: the
    copy's by its SHA256 or the copy's with more frames by its WAL header (move it out of userdata, keep the
    record), a stray -shm (always safe to remove), or one that cannot be told (both readings, how to tell them
    apart on scratch copies, and for a -wal what to do when that does not tell either: move it out of userdata,
    never delete it)."""
    userdata = os.path.join(home, 'userdata')
    path = os.path.join(userdata, RESTORE_MARK)
    try:
        with open(path, encoding='utf-8') as f:
            mark = json.load(f)
    except FileNotFoundError:
        return None, False
    except (OSError, ValueError) as e:
        mark = e
    def names_ok(v, aside=True):
        return isinstance(v, list) and all(isinstance(n, str) and (ASIDE in n or not aside) and '/' not in n
                                           and n not in ('', '.', '..') for n in v)
    if not (isinstance(mark, dict) and names_ok(mark.get('oldHome')) and names_ok(mark.get('alsoKept', []))
            and names_ok(mark.get('names', list(DEFAULT_RESTORE)), aside=False)
            and isinstance(mark.get('sums', {}), dict)
            and all(isinstance(v, str) for v in mark.get('sums', {}).values())
            and isinstance(mark.get('alsoCopies', []), list)
            and all(isinstance(c, str) for c in mark.get('alsoCopies', []))):
        raise RuntimeError(f'{path} cannot be read ({mark if isinstance(mark, Exception) else "not a record"}): a '
                           'restore stopped half-way and which kept files are the old home is unknown; look at the '
                           f'*{ASIDE}* files, put the home right, then remove it')
    def base(n):
        return n.split(ASIDE)[0]
    had = {base(n) for n in mark['oldHome']}
    foreign = [c for name in mark.get('names', DEFAULT_RESTORE) for c in _companions(name)
               if c not in had and os.path.lexists(os.path.join(userdata, c))]
    staged = _pending_keeps(userdata, mark) if 'pending' in mark else {}
    gone = [n for n in mark['oldHome'] if n not in staged and not os.path.lexists(os.path.join(userdata, n))]
    if gone and 'pending' in mark:
        raise RuntimeError(f'{path} has pending keeps but old home files are missing: {gone}')
    if not gone:
        # Nothing moved back. Every kept file (a -shm need not) the same bytes as the home's: copied back, or a
        # restore stopped right after keeping. Then only a file the old home did not have can be wrong (fork #244).
        kept = [n for n in mark['oldHome'] if not base(n).endswith('-shm')]
        if (
            foreign
            and kept
            and all(_same_file(os.path.join(userdata, staged.get(n, n)), os.path.join(userdata, base(n))) for n in kept)
        ):
            _refuse_foreign(path, userdata, mark, copy_dir, foreign, moved=False)
        return mark, False
    sums, unread, heads, changed = _copy_sums(mark, copy_dir)
    kept_sums = mark.get('sums', {})
    def copys(name, digest):
        return digest is not None and digest in sums.get(name, ())
    out = [n for n in mark['oldHome'] if n not in gone and not base(n).endswith('-shm')
           and not _same_file(os.path.join(userdata, n), os.path.join(userdata, base(n)))]
    lost = [n for n in gone if not base(n).endswith('-shm') and not os.path.lexists(os.path.join(userdata, base(n)))]
    lost_copy = []  # deleted: the home's file of that name is the copy's, and the kept one was not
    unknown = []  # a copy (or its -wal) cannot be read, the home's file is not the kept bytes: moved back or deleted?
    appended = []  # a -wal that begins with a copy's WAL header, not proven to begin with the kept bytes: the same
    for n in gone:
        if base(n).endswith('-shm') or n in lost:
            continue
        in_home = os.path.join(userdata, base(n))
        digest = _file_sum(in_home)
        if copys(base(n), digest) and kept_sums.get(n) != digest:
            lost_copy.append(n)
        elif (unread or changed.get(base(n))) and digest is not None and kept_sums.get(n) != digest:
            unknown.append(n)
        elif (base(n).endswith('-wal') and digest is not None and kept_sums.get(n) != digest
              and _wal_head(in_home) in heads.get(base(n), ())):
            # Fork #300: the copy's frames with a T3's after them (the kept -wal was deleted), or the old WAL moved
            # back and appended to since: a WAL the copy was taken with keeps its header, so the header cannot say.
            # The kept bytes can: only a -wal that was moved back begins with them. Unless they are a copy's -wal's
            # too (the old home wrote nothing after that copy): then the half-way home's WAL begins with them as well.
            if copys(base(n), kept_sums.get(n)) or not _wal_begins_with(in_home, kept_sums.get(n)):
                appended.append(n)
    if out or lost or lost_copy or unknown or appended:
        said = ([f'{", ".join(out)} not back in the home'] if out else []) \
            + ([f'{", ".join(lost)} gone from the home too'] if lost else []) \
            + ([f'{", ".join(lost_copy)} not moved back: the home\'s '
                f'{", ".join(base(n) for n in lost_copy)} {_them(lost_copy, "holds", "hold")} the bytes of the '
                f'copy\'s file (its manifest SHA256), not the kept {_them(lost_copy, "one", "ones")}, so '
                f'{_them(lost_copy)} was deleted'] if lost_copy else []) \
            + ([f'{", ".join(unknown)}: the home\'s {", ".join(base(n) for n in unknown)} '
                f'{_them(unknown, "does", "do")} not hold the kept bytes (the SHA256 in the record), and with '
                f'{_unread_why(unread, changed, [base(n) for n in unknown])} it cannot be told whether '
                f'{_them(unknown, "it", "they")} '
                f'{_them(unknown, "was", "were")} moved back and written since, or deleted with the half-way home\'s '
                f'file left in {_them(unknown, "its", "their")} place; to tell a database or its -wal, ' + _SCRATCH
                + ('; for a -wal you still cannot tell: ' + _WAL_OUT + ': ' + _WAL_OUT_WHY
                   if any(base(n).endswith('-wal') for n in unknown) else '')]
               if unknown else []) \
            + ([f'{", ".join(appended)}: the home\'s {", ".join(base(n) for n in appended)} '
                f'{_them(appended, "does", "do")} not hold the kept bytes (the SHA256 in the record) and '
                f'{_them(appended, "begins", "begin")} with the header (salts included) of a copy\'s -wal, and '
                f'nothing proves {_them(appended, "it is", "they are")} the kept -wal with more frames after it (no '
                'whole frames from its start are the kept bytes, or the kept bytes are a copy\'s -wal\'s too), so it '
                f'cannot be told whether {_them(appended, "it", "they")} {_them(appended, "was", "were")} moved back '
                f'and a T3 appended to {_them(appended)} since (a WAL the copy was taken with keeps its header; the '
                f'home is then the old home: keep {_them(appended)} and remove the record), or deleted with the '
                'half-way home\'s WAL (the copy\'s frames, then what a T3 wrote) left in '
                f'{_them(appended, "its", "their")} place (what only the kept -wal held is then gone unless that '
                f'file can be got back, and the home\'s -wal is not the old home\'s: move {_them(appended)} out of '
                f'userdata (do not delete {_them(appended)}), then remove the record). Whoever put the files back '
                'knows which; if not, ' + _SCRATCH + '. If you still cannot tell: ' + _WAL_OUT + ', then remove the '
                'record: ' + _WAL_OUT_WHY] if appended else [])
        raise RuntimeError(f'{path} names the kept files of the old home, but they are only partly put back '
                           f'({", ".join(gone)} gone from the kept files; ' + '; '.join(said) + '): '
                           'finish putting the kept files back (a rerun then names any -wal, -journal or -shm left '
                           'in the home that the old home did not have), or remove the record once the home is '
                           'right; nothing was changed')
    if foreign:
        _refuse_foreign(path, userdata, mark, copy_dir, foreign, moved=True)
    return mark, True


_SCRATCH = ('open scratch copies, never the files in the home: copy the database alone into one empty folder and the '
            'database with the -wal into another, open each with sqlite3 and compare the row counts (PRAGMA '
            'integrity_check too): the old home\'s WAL gives a whole database with what it holds alone plus newer '
            'rows, the old home\'s last among them; a WAL of the copy\'s database gives the copy\'s rows, or fewer '
            'than the database alone, or, with a T3\'s commits after the copy\'s frames, the copy\'s rows and that '
            'T3\'s (more rows than the database alone does not make it the old home\'s: what the old home wrote '
            'after the copy was taken is then missing)')
# The way out for a -wal when nothing tells whose it is: out of userdata, never deleted (what follows it differs).
_WAL_OUT = 'move it out of userdata (do not delete it)'
_WAL_OUT_WHY = ('nothing more is lost, the moved file keeps what it holds (if it was the old home\'s WAL, it goes '
                'with the database the next restore keeps)')


def _unread_why(unread, changed, names):
    """Why a copy's files or WAL header are unknown: no readable manifest, or a -wal (of `names`) that changed."""
    wals = [w for n in names for w in changed.get(n, [])]
    return ' and '.join(
        ([f'no readable manifest in {", ".join(unread)}'] if unread else [])
        + ([f'{", ".join(wals)} no longer {_them(wals, "matches its manifest", "match their manifests")}, so '
            f'{_them(wals, "its", "their")} WAL header proves nothing'] if wals else []))


def _refuse_foreign(path, userdata, mark, copy_dir, foreign, moved):
    """Raise the RuntimeError that names each -wal, -journal or -shm in the home the old home did not have, and
    whose it is: the copy's (its manifest SHA256), the copy's with more frames after them (a -wal that begins with
    the header of a copy's -wal: a T3 ran on the half-way home), a stray -shm, or one that cannot be told. `moved`:
    the kept files were moved back (the rerun then finds the record stale), not copied back (the kept files are
    still there, so the record stays live and the rerun names them as the old home)."""
    then = ('the record is then stale: the home is kept as the old home' if moved else
            'the record stays live: the rerun names its kept files as the old home')
    sums, unread, heads, changed = _copy_sums(mark, copy_dir)
    wals = [c for c in foreign if not c.endswith('-shm')]
    theirs = [c for c in wals if sums.get(c, set()) & {_file_sum(os.path.join(userdata, c))} - {None}]
    mixed = [c for c in wals if c not in theirs and c.endswith('-wal')
             and _wal_head(os.path.join(userdata, c)) in heads.get(c, ())]
    groups = {'copy': theirs, 'mixed': mixed, 'unsure': [c for c in wals if c not in theirs + mixed], 'stray': []}
    for c in foreign:
        if c.endswith('-shm'):
            wal = c[:-len('-shm')] + '-wal'
            for key in ('unsure', 'mixed', 'copy'):
                if wal in groups[key]:
                    groups[key].append(c)
                    break
            else:
                groups['stray'].append(c)
    said = []
    if groups['copy']:
        g = groups['copy']
        said.append(f'{", ".join(g)} {_them(g, "is", "are")} the copy\'s (the same SHA256 as in its manifest; '
                    f'a -shm goes with its -wal), left from the restore stopped half-way: move {_them(g)} out of '
                    'userdata, and do NOT remove the record (beside the old database the copy\'s WAL would serve '
                    f'or checkpoint another database\'s pages); then run the restore again ({then})')
    if groups['mixed']:
        g = groups['mixed']
        said.append(f'{", ".join(g)} {_them(g, "is", "are")} the copy\'s WAL with more commits after its frames '
                    '(it begins with the header, salts included, of the copy\'s -wal; a -shm goes with its -wal): '
                    'a T3 ran on the half-way home, the copy\'s database, before the kept files were put back. '
                    'Beside the old database it would serve or checkpoint the copy\'s pages: move '
                    f'{_them(g)} out of userdata (keep {_them(g)} only if you want what that T3 wrote on the copy\'s '
                    'database; it is not the old home\'s), do NOT remove the record, then run the restore again '
                    f'({then})')
    if groups['unsure']:
        g = groups['unsure']
        why = _unread_why([], changed, g)
        why = (f'no readable manifest in {", ".join(unread)}, so the copy\'s files are unknown' if unread else
               'not its SHA256, not its WAL header' + (f'; {why}' if why else ''))
        said.append(f'whose {", ".join(g)} {_them(g, "is", "are")} cannot be told ({why}). Either a T3 ran on the '
                    'put-back home with the record still there and wrote it: then it holds that T3\'s newest '
                    'commits: keep it and remove the record. Or a T3 ran on the half-way home (the copy\'s database) '
                    'before the put-back and its WAL started over: then it must not stay beside the old database: '
                    'move it out of userdata, keep the record and run the restore again. To tell, ' + _SCRATCH
                    + '. If you still cannot tell, or no copy is left to compare with: move it out of userdata (do '
                    'not delete it), keep the record and run the restore again: nothing is lost, the moved file '
                    'keeps what it holds')
    if groups['stray']:
        g = groups['stray']
        said.append(f'{", ".join(g)} {_them(g, "is a -shm", "are -shm files")} with no -wal of the half-way '
                    'home beside it, only SQLite\'s index of a WAL, rebuilt when the database opens: always '
                    'safe to remove' + ('' if len(said) else ' (then run the restore again)'))
    raise RuntimeError(f'{path} names the kept files of the old home and they are back, but the home also '
                       'holds files the old home did not have: ' + '; '.join(said) + '; nothing was changed')


def _record_names(record):
    """The kept files a record of a restore stopped half-way names (its old home, then what reruns kept)."""
    return (record or {}).get('oldHome', []) + (record or {}).get('alsoKept', [])


def _same_file(a, b):
    """True when a and b are both regular files with the same bytes, or both links to the same target."""
    try:
        sa, sb = os.lstat(a), os.lstat(b)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(sa.st_mode) and stat.S_ISLNK(sb.st_mode):
        return os.readlink(a) == os.readlink(b)
    return (stat.S_ISREG(sa.st_mode) and stat.S_ISREG(sb.st_mode) and sa.st_size == sb.st_size
            and _hash(a, drop_cache=True) == _hash(b, drop_cache=True))


def _free_name(folder, name):
    """name, or name-2, name-3 ... : the first that does not exist in folder (an aside never goes over another)."""
    candidate, n = name, 1
    while os.path.lexists(os.path.join(folder, candidate)):
        n += 1
        candidate = f'{name}-{n}'
    return candidate


def _family(name):
    """A database with its WAL and rollback journal (both copied when present) and -shm (never copied)."""
    return [name, f'{name}-wal', f'{name}-journal'] if name.endswith('.sqlite') else [name]


def hold_owner_lock(userdata, wait_seconds):
    """Take upstream's ownership lock of a T3 home (an exclusive SQLite transaction on server-owner.sqlite, which
    holds no data) and return the connection holding it: while it is held, no T3 server can start on this home.
    Raises TimeoutError when a server still holds it after wait_seconds."""
    path = os.path.join(userdata, OWNER_LOCK)
    if not os.path.exists(path):
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC, 0o644))  # as upstream creates it
    end = time.monotonic() + wait_seconds
    while True:
        # check_same_thread=False: the handover (handoff.py) closes it from its own thread; nothing else uses it
        conn = sqlite3.connect(path, timeout=0, isolation_level=None, check_same_thread=False)
        try:
            conn.execute('BEGIN EXCLUSIVE')
            return conn
        except sqlite3.OperationalError:
            conn.close()
            if time.monotonic() >= end:
                raise TimeoutError(f'a T3 server still holds {path} after {wait_seconds} s') from None
            time.sleep(POLL)


def hold_home(adapter, home, wait):
    """The owner lock for a run that stopped T3 and may leave it stopped on purpose (W1, a switch: #530), right
    after the stop: kept by the holder, a transient unit of its own (handoff.py), so the home stays owned when this
    run fails or is killed. A holder an earlier run left is adopted: no gap, and never a second one. When none can
    be started (no transient unit, /proc/locks unreadable) this process holds the lock itself, as before: the home
    is then free once the run ends. Returns (the lock for handoff.adopt, the facts for the journal); raises
    TimeoutError when a server still holds the home after `wait` seconds."""
    pid = handoff.find_holder(home)
    if pid is not None:
        return handoff.Holder(home, pid), {'holder': pid, 'holderFrom': 'an earlier run that stopped T3'}
    unit, why = handoff.holder_unit(home), None
    if handoff.lock_holders(os.path.join(home, 'userdata', OWNER_LOCK)) is None:  # none it could find again
        return hold_owner_lock(os.path.join(home, 'userdata'), wait), {
            'holder': None, 'holderError': f'/proc/locks cannot be read, so {unit} was not started (the kit could '
                                           'not find it again); this run holds the home itself: it is free once the '
                                           'run ends'}
    began = time.monotonic()
    try:
        adapter.run_detached(unit, [KIT_BIN, *handoff.holder_args(home)])
    except osadapter.AdapterError as e:  # none at all, or one of that name still ending
        why = str(e)
    end = began + (min(wait, 2.0) if why else wait)
    while True:
        pid = handoff.find_holder(home)
        if pid is not None:
            return handoff.Holder(home, pid), {'holder': pid, 'holderUnit': unit}
        if time.monotonic() >= end or (why is None and time.monotonic() > began + 1.0
                                       and not _guard_alive(adapter, unit)):
            break
        time.sleep(POLL)
    why = why or f'{unit} did not take the owner lock within {wait} s (look at: journalctl --user -u {unit})'
    try:
        lock = hold_owner_lock(os.path.join(home, 'userdata'), wait)
    except TimeoutError:
        pid = handoff.find_holder(home)  # it came up after all
        if pid is None:
            raise
        return handoff.Holder(home, pid), {'holder': pid, 'holderUnit': unit}
    return lock, {'holder': None, 'holderError': f'{why}; this run holds the home itself: it is free once the run '
                                                 'ends'}


def plan_restore(copy_dir, home, *, from_home, version, names=DEFAULT_RESTORE, floor_bytes=0):
    """Read only: may this copy be restored into `home`? `from_home` is the home the copy must have been taken of
    (the same home for `back`, the live home for a rehearsal) and `version` the T3 build that will start on the
    restored data: it must be the build the copy was taken under (WrongCopy otherwise). Returns
    ({path: manifest entry}, [files to put back]); raises Incomplete (no finished manifest, no database, a file
    that differs from the manifest), ValueError (a name that is not a top-level userdata file), RuntimeError (the
    record of a restore stopped half-way cannot be read or was put back only in part, see stopped_restore) or
    OSError (not enough free disk: the copy's files plus a kept copy of each home file restore() will keep (see
    _to_keep), or only their reflink overhead where both can be reflinks, plus the floor. Credit for leftover
    temps is provisional until restore() removes them and checks again. The refusal names earlier kept files
    that may be removed separately from those a stopped restore's record names, which must stay). A caller runs it as a
    pre-check before its restore step, so a refusal changes nothing and needs no settling; restore() runs it
    again under the ownership lock (so the disk check and the record check hold for the restore itself)."""
    return _plan_restore(copy_dir, home, from_home, version, names, floor_bytes)[:2]


def _plan_restore(copy_dir, home, from_home, version, names, floor_bytes):
    """Also return the budgets, planned kept lengths, already-restored status and checked record."""
    m = read_manifest(copy_dir, from_home, version)
    files = {e.get('path'): e for e in m['files'] if isinstance(e, dict) and e.get('kind') == 'file'}
    userdata = os.path.join(home, 'userdata')
    record, stale = _read_record(home, copy_dir)
    prior = None if stale else record
    want = []
    for name in names:
        if '/' in name or name in ('', '.', '..'):
            raise ValueError(f'restore takes top-level userdata files only, not {name!r}')
        if name == live.DATABASE and name not in files:
            raise Incomplete(f'{copy_dir} holds no {name}')
        want += [n for n in _family(name) if n in files]
    put = sum(_verified_size(copy_dir, files[n]) for n in want)
    keep, already = _to_keep(userdata, names, prior, files, want)
    lengths = {n: os.lstat(os.path.join(userdata, n)).st_size for n in keep}
    kept = sum(lengths.values())
    leftover = sum(
        st.st_size
        for n in _leftover_temps(userdata, prior)
        if stat.S_ISREG((st := os.lstat(os.path.join(userdata, n))).st_mode)
    )
    plain = need = put + kept + floor_bytes
    if _restores_by_reflink(copy_dir, userdata):
        need = restore_cost(put, kept, True) + floor_bytes
        leftover = 0
    if _free_bytes(userdata) + leftover < need:
        named = [os.path.join(userdata, n) for n in _record_names(prior)]
        named.extend(os.path.join(userdata, item['temp']) for item in (prior or {}).get('pending', {}).values())
        note = _room_note((), [(p, b) for p, b in kept_files(home) if p not in named])
        if named:
            note += ('; the record of the restore stopped half-way names these kept files (the old home, and what '
                     f'reruns kept): they must stay until it is done: {", ".join(named)}')
        raise OSError(f'not enough free disk in {userdata} for the restore ({need // MB} MB needed: the copy, a '
                      f'kept copy of each file it replaces that holds something not kept yet, the floor){note}')
    return files, want, plain, need, lengths, already, record, stale


def _companions(name):
    """A database's files that only mean something next to it: -shm, -journal, -wal (empty for other files)."""
    return [f'{name}-shm', f'{name}-journal', f'{name}-wal'] if name.endswith('.sqlite') else []


def _replaced(userdata, names):
    """The home files a restore of `names` replaces or removes, each database before its companions."""
    return [n for name in names for n in [name] + _companions(name) if os.path.lexists(os.path.join(userdata, n))]


def _leftover_temps(userdata, record=None):
    """Only uncommitted staging is disposable. Never credit a pending keep as free space."""
    protected = {item['temp'] for item in (record or {}).get('pending', {}).values()}
    found = []
    for n in os.listdir(userdata):
        if not n.startswith('.') or RESTORE_TEMP not in n or ASIDE in n or n in protected:
            continue
        mode = os.lstat(os.path.join(userdata, n)).st_mode
        if stat.S_ISREG(mode) or (
            stat.S_ISLNK(mode) and re.search(r'\.golive-restore-[0-9]{8}T[0-9]{6}Z-aside(-[0-9]+)?$', n)
        ):
            found.append(n)
    return sorted(found)


def _to_keep(userdata, names, prior, files, want):
    """(home files a restore keeps in step 2, whether the home already holds exactly the copy's files).
    With no record (prior None): every file it replaces, unless the home is exactly the copy's files (`want`, same
    bytes): a restore that stopped after removing its record, before its step ended. Then nothing is kept, so the
    restored data is never named as the old home (the old home is the kept set that restore made; kept_files lists
    it). With a record: only files that hold something new (see _unchanged), against the kept files the record
    names and the copy's."""
    replaced = _replaced(userdata, names)
    if prior is None:
        if sorted(replaced) == sorted(want) and all(_unchanged(userdata, n, (), files[n]) for n in replaced):
            return [], True
        return replaced, False
    named = {}
    for k in _record_names(prior):
        item = prior.get('pending', {}).get(k)
        actual = item['temp'] if item and not os.path.lexists(os.path.join(userdata, k)) else k
        named.setdefault(k.split(ASIDE)[0], []).append(actual)
    return [n for n in replaced if not _unchanged(userdata, n, named.get(n, ()), files.get(n))], False


def _unchanged(userdata, n, kept_names, copied):
    """True when home file n holds exactly one of the kept files kept_names or the copy's file (manifest entry
    `copied`): a rerun has nothing new to keep from it."""
    path = os.path.join(userdata, n)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return any(_same_file(path, os.path.join(userdata, kept)) for kept in kept_names)
    if not stat.S_ISREG(st.st_mode):
        return False
    digest = None
    if copied is not None and copied.get('bytes') == st.st_size:
        digest = _hash(path, drop_cache=True)
        if digest == copied.get('sha256'):
            return True
    for kept_name in kept_names:
        kept = os.path.join(userdata, kept_name)
        try:
            kst = os.lstat(kept)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(kst.st_mode) and kst.st_size == st.st_size:
            digest = digest or _hash(path, drop_cache=True)
            if digest == _hash(kept, drop_cache=True):
                return True
    return False


def _write_mark(userdata, record, stamp):
    """Write RESTORE_MARK through a temp file (a restore temp: a rerun removes it if this stops) and a rename."""
    tmp = os.path.join(userdata, _free_name(userdata, f'.{RESTORE_MARK}{RESTORE_TEMP}{stamp}'))
    with open(tmp, 'x', encoding='utf-8') as f:
        json.dump(record, f, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.rename(tmp, os.path.join(userdata, RESTORE_MARK))
    _fsync_dir(userdata)


def _promote_keeps(userdata, record, stamp):
    """The intent and every staged file are durable before the first rename. Sync all final names
    before retiring the intent. A retry can see either record even if the last directory sync failed."""
    for name, item in record['pending'].items():
        src, dst = os.path.join(userdata, item['temp']), os.path.join(userdata, name)
        if os.path.lexists(src):
            if os.path.lexists(dst):
                raise RuntimeError(f'{dst} already exists during restore')
            os.rename(src, dst)
        elif not os.path.lexists(dst):
            raise RuntimeError(f'missing pending keep {dst}')
    _fsync_dir(userdata)
    complete = dict(record)
    del complete['pending']
    _write_mark(userdata, complete, stamp)
    return complete


def _keep(userdata, n, stamp, copy, expected):
    """Stage an independent, verified copy. Only a durable record can authorize its promotion."""
    src = os.path.join(userdata, n)
    st = os.lstat(src)
    if st.st_size != expected:
        raise _SizeChanged(f'{src} changed size before keeping')
    tmp = os.path.join(userdata, _free_name(userdata, f'.{n}{RESTORE_TEMP}{stamp}-aside'))
    item = {'temp': os.path.basename(tmp)}
    digest = None
    if stat.S_ISLNK(st.st_mode):
        item['link'] = os.readlink(src)
        os.symlink(item['link'], tmp)
    else:
        size, digest = copy(src, tmp, stat.S_IMODE(st.st_mode), expected)
        if size != st.st_size or _hash(tmp, drop_cache=True) != digest:
            raise RuntimeError(f'{tmp} does not read back as {src}')
    name = _free_name(userdata, f'{n}{ASIDE}{stamp}')
    return name, item, digest


def restore(run, copy_dir, home, *, from_home, version, names=DEFAULT_RESTORE, floor_bytes=0):
    """The restore primitive (used by `rehearse` and `back`), in a step, with the home's server stopped: puts
    userdata/<name> from a finished copy back into `home` (see plan_restore for from_home and version). Refused
    (TimeoutError) while any server holds the home's ownership lock. Returns the step's facts.

    Order, so that a stop at any point loses nothing and never leaves a WAL without its database or a database
    with another database's WAL:
    0. remove disposable temps and finish pending promotions under the lock;
    1. the copy's files are copied in under temp names (.<name>.golive-restore-<time>), then read back from disk;
    2. stage and sync independent copies of every home file to keep (see _keep);
    3. publish RESTORE_MARK with their temporary and final names, promote them, then publish the final record;
    4. the database's -shm, -journal and -wal leave the home, then the files the copy does not hold. The home now
       has its own database file without its WAL: older, and not a database to serve (the WAL may hold commits,
       and after a crash in the middle of a checkpoint the file alone may be torn until the WAL is replayed);
    5. the copy's database renames over the home's (atomic), then its WAL and journal go in;
    6. RESTORE_MARK is removed: the restore is done.
    Running it again starts again from the untouched copy. A rerun after a stop in steps 4-6 finds RESTORE_MARK:
    the home is then half-way, not the old home, so its result names the old home from the record ('movedAside')
    and it keeps only home files that hold anything new ('alsoKept': what a T3 started after the stop wrote; the
    record is rewritten to name them, and a rerun's copy ('alsoCopies'), before anything leaves the home, so a
    later rerun names them too). The record holds each kept file's SHA256 ('sums'). A record put back only in part,
    or with a -wal, -journal or -shm the old home did not have, refuses before any data change (see _read_record);
    one moved back in full is stale: the home is the old home ('staleRecord', and 'staleKept' names the record's kept
    files still there). A rerun after a stop between step 6 and
    the end of the caller's step finds no record and the home exactly the copy's: it keeps nothing
    ('alreadyRestored'), so the restored data is never named as the old home.
    The CALLER keeps T3 from starting until the step is done (a T3 started after a stop in steps 4-6 serves that
    older database file or the copy's without its WAL; the kept files stay the old home either way): settling such
    a stop means running the restore again, or, before T3 starts, removing the home's -wal, -journal and -shm,
    then putting the kept files a completed RESTORE_MARK names back and removing it (if a T3 ran
    on it after the stop, or the mark still lists pending keeps, run the restore again instead)."""
    run.require_step('restore')
    userdata = os.path.join(home, 'userdata')
    mark_path = os.path.join(userdata, RESTORE_MARK)
    held = handoff.held(home)  # W1 holds it since its stop (handoff.py): the home is never free in between
    lock, done = held or hold_owner_lock(userdata, 0), False
    try:  # the checks (disk included) under the lock, so nothing changes between them and the restore
        files, want, remaining, need, lengths, already, prior, stale = _plan_restore(
            copy_dir, home, from_home, version, names, floor_bytes
        )

        def copy(src, dst, mode, expected):
            # A probe cannot guarantee each clone. On failure check current free space against everything left.
            nonlocal remaining
            size, digest = _copy_file(src, dst, None, mode, remaining, expected)
            if size != expected:
                raise _SizeChanged(f'{src} changed size during restore')
            remaining -= size
            return size, digest

        stale_kept = [n for n in _record_names(prior) if os.path.lexists(os.path.join(userdata, n))] if stale else []
        prior = None if stale else prior
        stamp, temps, sums, pending = _stamp(), {}, {}, {}
        if prior:
            _fsync_dir(userdata)  # a previous run may have stopped just after either mark rename
        # Free disposable staging first so a failed record write cannot starve the next publication.
        cleaned = _leftover_temps(userdata, prior)
        for n in cleaned:
            os.unlink(os.path.join(userdata, n))
        # A previous attempt may have cloned shared blocks even if today's probe failed.
        if cleaned and _free_bytes(userdata) < need:
            raise OSError(f'not enough free disk in {userdata} for the restore after removing temporary files')
        if prior and 'pending' in prior:
            prior = _promote_keeps(userdata, prior, stamp)
        kept = []
        try:
            for n in want:
                tmp = os.path.join(userdata, _free_name(userdata, f'.{n}{RESTORE_TEMP}{stamp}'))
                _, digest = copy(os.path.join(copy_dir, 'userdata', n), tmp, files[n]['mode'], files[n]['bytes'])
                if digest != files[n]['sha256'] or _hash(tmp, drop_cache=True) != digest:
                    raise Incomplete(f'{tmp} does not read back as the manifest says')
                temps[n] = tmp
            _fsync_dir(userdata)
            if _to_keep(userdata, names, prior, files, want) != (list(lengths), already):
                raise _SizeChanged('the files to keep changed during restore')
            for n in lengths:
                name, item, digest = _keep(userdata, n, stamp, copy, lengths[n])
                pending[name] = item
                kept.append(name)
                if digest:
                    sums[name] = digest
            _fsync_dir(userdata)
            if _free_bytes(userdata) < floor_bytes:
                raise _ReflinkRequired(f'not enough free disk in {userdata} after staging the restore')
        except Exception:
            # No publication attempted. A kill during cleanup also leaves only disposable temps.
            for n in _leftover_temps(userdata):
                os.unlink(os.path.join(userdata, n))
            _fsync_dir(userdata)
            raise
        if prior is None:
            record = {'oldHome': kept, 'at': stamp, 'copy': copy_dir, 'names': list(names), 'sums': sums}
        else:
            copies = [prior.get('copy')] + prior.get('alsoCopies', [])
            new_copy = os.path.normpath(copy_dir) not in [os.path.normpath(c) for c in copies if isinstance(c, str)]
            record = {
                **prior,
                'alsoKept': prior.get('alsoKept', []) + kept,
                'sums': {**prior.get('sums', {}), **sums},
                'alsoCopies': prior.get('alsoCopies', []) + ([copy_dir] if new_copy else []),
            }
        # From the first publication attempt on, even a failed sync may have published these names.
        if pending:
            intent = {**record, 'pending': pending}
            _write_mark(userdata, intent, stamp)
            _promote_keeps(userdata, intent, stamp)
        elif prior is None or new_copy:
            _write_mark(userdata, record, stamp)
        for name in names:
            for n in _companions(name) + ([name] if name not in temps else []):
                if os.path.lexists(os.path.join(userdata, n)):
                    os.unlink(os.path.join(userdata, n))  # kept under its aside name
        _fsync_dir(userdata)
        for name in names:
            for n in _family(name):  # the database first, then its WAL and journal
                if n in temps:
                    os.rename(temps[n], os.path.join(userdata, n))
                    _fsync_dir(userdata)
        os.unlink(mark_path)
        _fsync_dir(userdata)
        done = True
    finally:  # a way back that stopped T3 keeps the lock until the start hands the home over (handoff.py)
        if lock is not held and not (done and handoff.adopt(home, lock)):
            lock.close()
    result = {
        'copy': copy_dir,
        'restored': want,
        'movedAside': record['oldHome'],
        'alsoKept': record.get('alsoKept', []),
        'removedTemps': cleaned,
    }
    if already:
        result['alreadyRestored'] = ('the home already held exactly the copy\'s files (a restore that stopped after '
                                     'it was done): nothing was kept')
    if stale:
        result['staleRecord'] = ('the kept files the record of a stopped restore named were put back by hand: the '
                                 'home was kept as the old home'
                                 + (f'; the kept files that record named and that are still there (copies of what '
                                    f'was put back, and what earlier reruns kept from the half-way home) stay '
                                    f'until the owner removes them: {", ".join(stale_kept)}' if stale_kept else ''))
        result['staleKept'] = stale_kept
    return result


# --- the practice stop ---

def _run_command(path, home, timeout, env_extra=None):
    """(ok, detail) of running an absolute command with no arguments in the T3 home."""
    code, detail, _ = _run_hook(path, home, timeout, env_extra)
    return code == 0, detail


def _run_hook(path, home, timeout, env_extra=None):
    """_run_command, told in full: (exit code, or None when it did not run or was killed at timeout; detail; stdout)."""
    try:
        p = subprocess.run([path], cwd=home, capture_output=True, text=True, timeout=timeout, errors='replace',
                           stdin=subprocess.DEVNULL, env={**os.environ, **(env_extra or {})})
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f'{path}: {e}', ''
    detail = (p.stdout.strip() or p.stderr.strip())[-300:]
    return p.returncode, f'{path} exited {p.returncode}' + (f': {detail}' if detail else ''), p.stdout


def quiet_now(cfg, live_version):
    """One sample of the machine's quiet command (fork setting automaticUpdatesQuietCommand's contract)."""
    return _run_command(cfg.quiet_command, cfg.home, QUIET_TIMEOUT, {
        'T3CODE_AUTO_UPDATE_CURRENT_VERSION': live_version, 'T3CODE_AUTO_UPDATE_TARGET_VERSION': cfg.target_version})


_REAL_QUIET_NOW = quiet_now


class QuietSuperseded(journal.Refused):
    """A quiet wait yielded to a manual update request before anything was changed."""


def _read_json_fd(fd):
    try:
        raw = os.pread(fd, 4096, 0)
        data = json.loads(raw) if raw else None
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json_fd(fd, data):
    os.ftruncate(fd, 0)
    if data is not None:
        os.pwrite(fd, json.dumps(data, sort_keys=True).encode('utf-8'), 0)


def _quiet_wait_active_held(state_dir):
    """True when a live process currently holds `<stateDir>/quiet-wait.active` (kernel-enforced flock).
    Never creates files."""
    path = os.path.join(state_dir, QUIET_WAIT_ACTIVE)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
        except OSError as e:
            return e.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK)
    finally:
        os.close(fd)


class _QuietWait:
    """Atomic quiet-wait state on `<stateDir>/quiet-wait.lock` + kernel-proven liveness flock on
    `<stateDir>/quiet-wait.active`, with a SIGUSR1 self-pipe for instant wakeup on manual takeover.

    Ordering invariant (prevents both missed takeovers and late signals):
      1. Install SIGUSR1 handler FIRST (writing 1 byte to a non-blocking self-pipe).
      2. Under LOCK_EX on quiet-wait.lock: acquire LOCK_EX|LOCK_NB on quiet-wait.active and write
         `{"state": "waiting", "pid": pid, "token": token, "target": target, "at": ...}`.
      3. Run the quiet wait loop (interruptible sleep and quiet command).
      4. Commit/exit: under LOCK_EX on quiet-wait.lock, check whether a manual takeover already flipped
         state to "takeover", truncate quiet-wait.lock, and close quiet-wait.active.
      5. Restore SIGUSR1 handler and close self-pipe AFTER releasing quiet-wait.lock.
    """

    def __init__(self, state_dir, target):
        self.state_dir = state_dir
        self.target = target
        self.token = f'{os.getpid()}-{os.urandom(8).hex()}'
        self._active_fd = None
        self._superseded = False
        self._r = None
        self._w = None
        self._sig = None
        self._old_handler = None

    @property
    def wake_fd(self):
        return self._r

    def __enter__(self):
        self._r, self._w = os.pipe()
        for fd in (self._r, self._w):
            os.set_blocking(fd, False)
            os.set_inheritable(fd, False)
        sig = getattr(signal, 'SIGUSR1', None)
        if sig is not None:
            def _wake(_signum, _frame):
                w = self._w
                if w is not None:
                    try:
                        os.write(w, b'w')
                    except OSError:
                        pass
            try:
                self._old_handler = signal.signal(sig, _wake)
                self._sig = sig
            except ValueError:  # not the main thread (e.g. threaded tests)
                self._sig = None
        if not journal._not_roots(self.state_dir):
            os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
            lock_path = os.path.join(self.state_dir, QUIET_WAIT_LOCK)
            active_path = os.path.join(self.state_dir, QUIET_WAIT_ACTIVE)
            lfd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(lfd, fcntl.LOCK_EX)
                afd = os.open(active_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                try:
                    fcntl.flock(afd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    os.close(afd)
                else:
                    self._active_fd = afd
                    _write_json_fd(lfd, {
                        'state': 'waiting',
                        'pid': os.getpid(),
                        'token': self.token,
                        'target': self.target,
                        'at': _stamp(),
                    })
            finally:
                os.close(lfd)
        return self

    def is_superseded(self):
        """True once a manual update request has claimed takeover of this wait."""
        if self._superseded:
            return True
        if self._active_fd is None:
            return False
        lock_path = os.path.join(self.state_dir, QUIET_WAIT_LOCK)
        try:
            lfd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return False
        try:
            fcntl.flock(lfd, fcntl.LOCK_SH)
            rec = _read_json_fd(lfd)
            if isinstance(rec, dict) and rec.get('token') == self.token and rec.get('state') == 'takeover':
                self._superseded = True
        finally:
            os.close(lfd)
        return self._superseded

    def commit_or_abort(self):
        """Atomically leave the waiting state. Returns True if superseded by a manual takeover (caller must
        not proceed past the wait), False if this run won the transition and may proceed."""
        if self._active_fd is None:
            return self._superseded
        lock_path = os.path.join(self.state_dir, QUIET_WAIT_LOCK)
        try:
            lfd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            os.close(self._active_fd)
            self._active_fd = None
            return self._superseded
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX)
            rec = _read_json_fd(lfd)
            if isinstance(rec, dict) and rec.get('token') == self.token and rec.get('state') == 'takeover':
                self._superseded = True
            if isinstance(rec, dict) and rec.get('token') == self.token:
                _write_json_fd(lfd, None)
            os.close(self._active_fd)
            self._active_fd = None
        finally:
            os.close(lfd)
        return self._superseded

    def __exit__(self, *exc):
        try:
            self.commit_or_abort()
        finally:
            if self._sig is not None:
                signal.signal(self._sig, signal.SIG_DFL if self._old_handler is None else self._old_handler)
                self._sig = None
            w, r = self._w, self._r
            self._w, self._r = None, None
            for fd in (w, r):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        return False


def quiet_wait_holder(state_dir):
    """Read-only check under `quiet-wait.lock`: return the waiting record `{'state', 'pid', 'token', ...}` if a
    live process currently holds `quiet-wait.active` in state 'waiting', else None. Never creates files."""
    lock_path = os.path.join(state_dir, QUIET_WAIT_LOCK)
    try:
        lfd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        fcntl.flock(lfd, fcntl.LOCK_SH)
        if not _quiet_wait_active_held(state_dir):
            return None
        rec = _read_json_fd(lfd)
        if isinstance(rec, dict) and rec.get('state') == 'waiting' and isinstance(rec.get('pid'), int):
            return rec
        return None
    finally:
        os.close(lfd)


def claim_quiet_takeover(state_dir, active_pids, target=None):
    """Atomically claim takeover of a run that is currently only waiting for quiet.

    `active_pids`: callable returning the list of holder PIDs currently holding golive's rollout/journal locks
    (None entries if a held lock's PID cannot be read, or [] when neither lock is held). Checked while holding
    `quiet-wait.lock` so a run that already exited or moved past the wait is never signalled.

    Returns:
      - ('free', None): no rollout/journal lock is held anymore.
      - ('claimed', rec): takeover was recorded and SIGUSR1 sent to `rec['pid']` (if another process).
      - ('not-waiting', None): an active run is past the quiet wait (or already yielding); nothing disturbed.
    """
    lock_path = os.path.join(state_dir, QUIET_WAIT_LOCK)
    try:
        lfd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return ('free', None) if not active_pids() else ('not-waiting', None)
    except OSError:
        return 'not-waiting', None
    try:
        fcntl.flock(lfd, fcntl.LOCK_EX)
        pids = active_pids()
        if not pids:
            if not _quiet_wait_active_held(state_dir):
                _write_json_fd(lfd, None)
            return 'free', None
        if not _quiet_wait_active_held(state_dir):
            return 'not-waiting', None
        rec = _read_json_fd(lfd)
        if not (isinstance(rec, dict) and rec.get('state') == 'waiting'
                and isinstance(rec.get('pid'), int) and isinstance(rec.get('token'), str)):
            return 'not-waiting', None
        if not all(p == rec['pid'] for p in pids):
            return 'not-waiting', None
        updated = {**rec, 'state': 'takeover', 'by': os.getpid(), 'takeoverTarget': target, 'takeoverAt': _stamp()}
        _write_json_fd(lfd, updated)
        sig = getattr(signal, 'SIGUSR1', None)
        if sig is not None and rec['pid'] != os.getpid():
            try:
                os.kill(rec['pid'], sig)
            except OSError:
                pass
        return 'claimed', updated
    finally:
        os.close(lfd)


def _run_command_interruptible(path, home, timeout, env_extra, wake_fd, is_cancelled):
    """Like _run_command, but returns None immediately when is_cancelled() becomes True (terminating the child
    process group cleanly)."""
    try:
        proc = subprocess.Popen([path], cwd=home, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, env={**os.environ, **(env_extra or {})},
                                start_new_session=True)
    except OSError as e:
        return False, f'{path}: {e}'

    def _stop_child():
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

    deadline = time.monotonic() + timeout
    out_buf, err_buf = bytearray(), bytearray()
    max_buf = 64 * 1024
    fds = {}
    try:
        for stream, buf in ((proc.stdout, out_buf), (proc.stderr, err_buf)):
            if stream is not None:
                os.set_blocking(stream.fileno(), False)
                fds[stream.fileno()] = buf
        while True:
            if is_cancelled():
                _stop_child()
                return None
            rem = deadline - time.monotonic()
            if rem <= 0:
                _stop_child()
                return False, f'{path}: timed out after {timeout} s'
            if not fds and proc.poll() is not None:
                break
            step = min(rem, max(0.01, min(POLL, 0.2)))
            if not fds:
                step = min(step, 0.01)
            watch = list(fds) + ([wake_fd] if wake_fd is not None else [])
            if watch:
                try:
                    ready, _, _ = select.select(watch, [], [], step)
                except InterruptedError:
                    ready = []
            else:
                time.sleep(step)
                ready = []
            for fd in ready:
                if fd == wake_fd:
                    try:
                        os.read(wake_fd, 4096)
                    except OSError:
                        pass
                    if is_cancelled():
                        _stop_child()
                        return None
                    continue
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b''
                if not chunk:
                    fds.pop(fd, None)
                else:
                    buf = fds[fd]
                    if len(buf) + len(chunk) > max_buf:
                        del buf[:max(0, len(buf) + len(chunk) - max_buf)]
                    buf.extend(chunk[-max_buf:])
            if not fds and proc.poll() is not None:
                break
        rc = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        _stop_child()
        return False, f'{path}: timed out after {timeout} s'
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
    out_text = out_buf.decode('utf-8', errors='replace').strip()
    err_text = err_buf.decode('utf-8', errors='replace').strip()
    detail = (out_text or err_text)[-300:]
    return rc == 0, f'{path} exited {rc}' + (f': {detail}' if detail else '')


def _quiet_now_interruptible(cfg, live_version, wake_fd, is_cancelled):
    return _run_command_interruptible(cfg.quiet_command, cfg.home, QUIET_TIMEOUT, {
        'T3CODE_AUTO_UPDATE_CURRENT_VERSION': live_version, 'T3CODE_AUTO_UPDATE_TARGET_VERSION': cfg.target_version},
        wake_fd, is_cancelled)


def _sleep_until(until, wake_fd, is_cancelled):
    """Sleep until monotonic `until`, returning True immediately if `is_cancelled()` becomes True."""
    while True:
        rem = until - time.monotonic()
        if rem <= 0:
            return False
        if is_cancelled():
            return True
        step = min(rem, max(0.01, min(POLL, 0.2)))
        if wake_fd is not None:
            try:
                ready, _, _ = select.select([wake_fd], [], [], step)
            except InterruptedError:
                ready = []
            if ready:
                try:
                    os.read(wake_fd, 4096)
                except OSError:
                    pass
                if is_cancelled():
                    return True
        else:
            time.sleep(step)


def wait_quiet(cfg, live_version, say):
    """Read only. Returns when the quiet command said quiet twice, QUIET_GAP seconds apart; journal.Refused when
    quietWaitSeconds pass first, or QuietSuperseded (a journal.Refused) when a manual update request takes over
    while waiting."""
    end, first, last = time.monotonic() + cfg.quiet_wait_seconds, None, ''
    with _QuietWait(cfg.state_dir, cfg.target_version) as qw:
        while True:
            if qw.is_superseded():
                raise QuietSuperseded('superseded by a manual update request; nothing was changed')
            if quiet_now is _REAL_QUIET_NOW:
                sample = _quiet_now_interruptible(cfg, live_version, qw.wake_fd, qw.is_superseded)
                if sample is None:
                    raise QuietSuperseded('superseded by a manual update request; nothing was changed')
                ok, last = sample
            else:
                ok, last = quiet_now(cfg, live_version)
            now = time.monotonic()
            if ok and first is not None and now - first >= QUIET_GAP:
                if qw.commit_or_abort():
                    raise QuietSuperseded('superseded by a manual update request; nothing was changed')
                return
            if qw.is_superseded():
                raise QuietSuperseded('superseded by a manual update request; nothing was changed')
            first = (first if first is not None else now) if ok else None
            if now >= end:
                if qw.commit_or_abort():
                    raise QuietSuperseded('superseded by a manual update request; nothing was changed')
                raise journal.Refused(f'no quiet point within {cfg.quiet_wait_seconds} s (last: {last}); nothing '
                                      'was changed')
            say(f'waiting for a quiet point: {last}')
            until = now + max(0.0, min(QUIET_GAP if ok else POLL * 30, end - now))
            if _sleep_until(until, qw.wake_fd, qw.is_superseded):
                raise QuietSuperseded('superseded by a manual update request; nothing was changed')


def _hooks(run, name, paths, home):
    """A run's pre or post hooks, in one step. They keep the host pause's marker (pause.py): the pre hooks set it
    before the first runs, the post hooks remove it once every one ran ok. A pause that was held before the run (or
    set by hand while it ran) is not the run's to end: the pre hooks journal it (`heldBefore`) and run, the post
    hooks do not run and it stays on."""
    with pause.hooks_lock(run.state_dir), run.step(name, **(
            {'heldBefore': pause.held(pause.read(run.state_dir))} if name == 'pre-hooks' else {})) as facts:
        facts['ran'] = []
        if name == 'post-hooks' and (why := pause.kept(run.state_dir)):
            facts['kept'] = why
            return None
        if name == 'pre-hooks' and paths:
            pause.mark(run.state_dir, f't3-golive {run.command}', 'its stop of T3')
        for path in paths:
            ok, detail = _run_command(path, home, HOOK_TIMEOUT)
            facts['ran'].append(detail)
            if not ok:
                facts['failed'] = detail
                return detail
        if name == 'post-hooks':
            pause.unmark(run.state_dir)
    return None


def _wait_started(cfg, adapter, version, old_pid):
    """T3 runs again: the service is active and its new server, of `version` (None: whatever build the service
    starts), wrote its runtime record."""
    end, why = time.monotonic() + START_WAIT, ''
    watch = handoff.ForeignWatch(cfg.home, old_pid)
    while time.monotonic() < end:
        svc = adapter.service()
        try:
            if svc['active']:
                server = live.live_server(cfg.home, svc['mainPid'])
                if server['pid'] != old_pid and version in (None, server['version']) and not live.markers(cfg.home):
                    return server
                why = f'server pid {server["pid"]}, version {server["version"]}'
            else:
                why = f'{osadapter.UNIT} is not active'
        except live.NotLive as e:
            why = str(e)
        found = watch.check(svc)  # the backstop: no use waiting for a home another server holds
        if found is not None:
            raise RuntimeError(f'T3 did not come back: {handoff.said(found, svc)}')
        time.sleep(POLL)
    raise RuntimeError(f'T3 did not come back within {START_WAIT} s: {why}')


def _wait_stopped(adapter, old_pid):
    end = time.monotonic() + STOP_WAIT
    while time.monotonic() < end:
        if not adapter.service()['active'] and live._proc(old_pid) is None:
            return
        time.sleep(POLL)
    raise RuntimeError(f'{osadapter.UNIT} did not stop within {STOP_WAIT} s')


def _existing(path):
    while not os.path.isdir(path):
        path = os.path.dirname(path)
    return path


def _btrfs_fsid(path):
    """16-byte btrfs filesystem UUID for `path` on Linux, or None when not on btrfs (or non-Linux). OSError when
    `path` cannot be opened."""
    if not sys.platform.startswith('linux'):
        return None
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        buf = bytearray(1024)
        fcntl.ioctl(fd, _BTRFS_IOC_FS_INFO, buf)
        return bytes(buf[16:32])
    except OSError:
        return None
    finally:
        os.close(fd)


def _device(path):
    """Filesystem identity for `path`. On Linux btrfs every subvolume gets its own anonymous st_dev even though
    nested and sibling subvolumes share one filesystem (one free-space pool and cross-subvolume FICLONE support),
    so identify btrfs filesystems by their UUID. A folder golive cannot open (a root-only database backup folder,
    say) is asked through the nearest folder above it with its st_dev (the same subvolume, so the same filesystem);
    OSError when there is none, so a caller counts what it cannot place."""
    dev = os.stat(path).st_dev
    while True:
        try:
            fsid = _btrfs_fsid(path)
            break
        except OSError:
            up = os.path.dirname(path)
            if up == path or os.stat(up).st_dev != dev:
                raise
            path = up
    return ('btrfs', fsid) if fsid is not None else dev


def _free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def _total_bytes(path):
    st = os.statvfs(path)
    return st.f_blocks * st.f_frsize


def _reserve_from_config(cfg_path, total, dev):
    """Read an external job's JSON config (e.g. a database backup config holding min_free_pct/min_free_gb or
    minFreePct/minFreeGb) and return (reserve_bytes, label) for the filesystem `dev`. Fails closed (journal.Refused)
    when a configured file cannot be read or parsed."""
    try:
        with open(cfg_path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise journal.Refused(f'cannot read disk reserve config {cfg_path}: {e}; nothing was changed') from None
    if not isinstance(data, dict):
        raise journal.Refused(f'disk reserve config {cfg_path} must be a JSON object; nothing was changed')
    other_path = data.get('backup_dir') or data.get('backupDir') or data.get('path')
    if isinstance(other_path, str) and os.path.isabs(other_path):
        try:
            if _device(_existing(other_path)) != dev:
                return 0, None
        except OSError:
            pass
    pct = data.get('min_free_pct') if 'min_free_pct' in data else data.get('minFreePct')
    gb = data.get('min_free_gb') if 'min_free_gb' in data else data.get('minFreeGb')
    pct_bytes, gb_bytes = 0, 0
    if pct is not None:
        if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not (0 <= pct < 100):
            raise journal.Refused(f'{cfg_path}: invalid min_free_pct ({pct!r}); nothing was changed')
        pct_bytes = int(total * pct / 100)
    if gb is not None:
        if isinstance(gb, bool) or not isinstance(gb, (int, float)) or gb < 0 or gb == float('inf'):
            raise journal.Refused(f'{cfg_path}: invalid min_free_gb ({gb!r}); nothing was changed')
        gb_bytes = int(gb * 1024 * MB)
    best = max(pct_bytes, gb_bytes)
    if best == 0:
        return 0, None
    parts = ([f'{pct:g}%'] if pct else []) + ([f'{gb:g} GB'] if gb else [])
    return best, f'reserve {"/".join(parts)} from {cfg_path}'


def floor_bytes(cfg, path, unreadable=None):
    """(bytes, why) that must remain free on the filesystem holding `path`: the strictest of golive.freeFloorMb,
    golive.freeFloorPct, the shared machine "disk" section (minFreePct/minFreeGb), and any configured
    golive.diskReserveConfigs on the same disk. unreadable(why): a reserve config that cannot be read is left out
    and said, not refused (a way back must not be stopped by another job's half-written file)."""
    ex = _existing(path)
    total, dev = _total_bytes(ex), _device(ex)
    best, why = cfg.free_floor_mb * MB, f'floor {cfg.free_floor_mb} MB'
    if getattr(cfg, 'free_floor_pct', 0):
        pct_b = int(total * cfg.free_floor_pct / 100)
        if pct_b > best:
            best, why = pct_b, f'floor {cfg.free_floor_pct:g}% ({best_mb(pct_b)} MB)'
    spct = getattr(cfg, 'shared_min_free_pct', 0)
    sgb = getattr(cfg, 'shared_min_free_gb', 0)
    if spct or sgb:
        shared_b = max(int(total * spct / 100), int(sgb * 1024 * MB))
        if shared_b > best:
            parts = ([f'{spct:g}%'] if spct else []) + ([f'{sgb:g} GB'] if sgb else [])
            best, why = shared_b, f'machine disk reserve {"/".join(parts)} ({shared_b // MB} MB)'
    for reserve_path in getattr(cfg, 'disk_reserve_configs', ()):
        try:
            ext_b, ext_why = _reserve_from_config(reserve_path, total, dev)
        except journal.Refused as e:
            if unreadable is None:
                raise
            unreadable(str(e).removesuffix('; nothing was changed'))
            continue
        if ext_b > best:
            best, why = ext_b, f'{ext_why} ({ext_b // MB} MB)'
    return best, why


def best_mb(value):
    return value // MB


def _free_check(cfg, total, incomplete=(), kept=(), reflink=None):
    """Refused unless the backup disk holds the copy (or reflink overhead) plus the effective floor/reserve and the
    stateDir disk (the journal, the guard log) keeps its floor/reserve free; a disk holding both needs the copy plus
    one floor. A refusal names the incomplete copy folders (never used) and the files restores kept that the owner
    may remove to make room."""
    if reflink is None:
        reflink = supports_reflink(os.path.join(cfg.home, 'userdata'), cfg.backup_dir)
    copy_need = copy_cost(total, reflink)
    need = {}
    for folder, size in ((cfg.backup_dir, copy_need), (cfg.state_dir, 0)):
        path = _existing(folder)
        dev = _device(path)
        if dev not in need:
            fl, fl_why = floor_bytes(cfg, path)
            need[dev] = [path, fl, fl_why]
        need[dev][1] += size
    for path, want, fl_why in need.values():
        free = _free_bytes(path)
        if free < want:
            copy_note = (f'reflink overhead {copy_need // MB} MB for {total // MB} MB copy'
                         if reflink else f'the copy {total // MB} MB on the backup disk')
            raise journal.Refused(f'{path}: {free // MB} MB free, needs {want // MB} MB ({copy_note}, {fl_why}); '
                                  f'nothing was changed{_room_note(incomplete, kept)}')


def _room_note(incomplete, kept):
    """'; <what the owner may remove by hand>' naming incomplete copy folders and kept files, or ''."""
    note = ''
    if incomplete:
        note += (f'; {len(incomplete)} incomplete copy folder(s), never used, hold '
                 f'{sum(b for _, b in incomplete) // MB} MB and may be removed by hand: '
                 f'{", ".join(f for f, _ in incomplete)}')
    if kept:
        note += (f'; {len(kept)} file(s) earlier restores kept (old data) hold {sum(b for _, b in kept) // MB} MB '
                 f'and may be removed by hand once no longer needed: {", ".join(f for f, _ in kept)}')
    return note


def _home_problem(cfg):
    """Why this home cannot be copied as it is (None when it can): a database that is a link (a copy takes the
    files of userdata/, so it would hold the link, not the database), or a restore stopped half-way (the home is
    neither the old one nor the copy's)."""
    userdata = os.path.join(cfg.home, 'userdata')
    links = [n for n in _family(live.DATABASE) if os.path.islink(os.path.join(userdata, n))]
    if links:
        return (f'{", ".join(links)} in {userdata} is a link: the copy takes files only and would hold the link, '
                'not the database')
    if os.path.lexists(os.path.join(userdata, RESTORE_MARK)):
        try:  # fork #244: name what is left of the half-way home here, not only in a restore's refusal
            record = stopped_restore(cfg.home)
            if record and 'pending' in record:
                return 'a restore stopped while keeping the old home: leave the record and files in place and rerun it'
            looked = ''
        except (RuntimeError, OSError) as e:
            looked = f'. What the home holds now: {e}'
        return (f'a restore stopped half-way ({os.path.join(userdata, RESTORE_MARK)} is there): if the kept files '
                'it names are back in the home, remove it (first move out of userdata any -wal or -journal of the '
                'copy left beside the old database: a restore run names them); otherwise run the restore again; '
                f'then copy{looked}')
    return None


def _plan_total(cfg):
    try:
        return plan(os.path.join(cfg.home, 'userdata'), live=True)[1]
    except OSError as e:
        raise journal.Refused(f'the T3 home cannot be read in full ({e}); nothing was changed') from None


_server_changed = check_mod.server_changed  # the live server re-read; check runs it after its report


class UpdateAtStop(RuntimeError):
    """The service state changed between the last look and the stop: no copy; T3 starts on the build it names."""


def _same_after_stop(cfg, server):
    """In the stop step, once no server can start: the build the service state names, with no update pending, is
    still the one the checks passed. This is the guard against a wrong label: a server that ran in between of
    another build means the auto-updater moved T3, and it names that build here (or marks the update pending)
    before it starts it. UpdateAtStop otherwise. (A server of the same build that ran in between, a crash
    restarted by the service, changes nothing the copy says, so its pid is not compared: upstream removes the
    runtime record on a clean stop, so such a check could only ever run after a crash.)"""
    active, pending = live.service_state(cfg.home)
    if active != server['version'] or pending:
        raise UpdateAtStop(f'the service state changed at the stop (now t3 {active}'
                           f'{", an update to " + str(pending.get("targetVersion")) + " pending" if pending else ""});'
                           ' the copy is not taken')


def _guard_log(state_dir, record):
    if why := journal._not_roots(state_dir):   # never a root-owned guard.log (fork #1047); callers skip an OSError
        raise PermissionError(why)
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    with open(os.path.join(state_dir, GUARD_LOG), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': _stamp(), **record}) + '\n')
        f.flush()
        os.fsync(f.fileno())


def _guard_waiting(state_dir, run_id):
    """True once the guard of this run logged that it waits (within GUARD_WAIT seconds)."""
    end = time.monotonic() + GUARD_WAIT
    while True:
        try:
            with open(os.path.join(state_dir, GUARD_LOG), encoding='utf-8') as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict) and rec.get('run') == run_id and rec.get('waiting') is True:
                        return True
        except FileNotFoundError:
            pass
        if time.monotonic() >= end:
            return False
        time.sleep(POLL)


def _guard_alive(adapter, unit):
    try:
        return adapter.unit_active(unit)
    except osadapter.AdapterError:
        return False


def open_gap(home):
    """Write upstream's update marker and keep it fresh (handoff.py), just before T3 stops. None, or why it could
    not be written (T3 must not be stopped then: an SSH launch would start its own server in the gap)."""
    try:
        handoff.open_gap(home)
    except OSError as e:
        handoff.close(home)
        return f'the update marker {handoff.marker_path(home)} cannot be written: {e}'
    return None


def _restart(run, cfg, adapter, server, say, version):
    """Start T3 again FIRST and journal it after (a full disk must not keep T3 down), then verify that a new server
    of `version` runs (None: of whatever build the service starts). Returns (error or None, the new server)."""
    try:
        # the owner lock: to the launcher
        handoff.starting(cfg.home, adapter.start, version or server['version'], adapter.service)
        start_error = None
    except BaseException as e:
        start_error = e
    try:
        with run.step('start-service', startedBeforeThisLine=True) as facts:
            if start_error is not None:
                facts['error'] = str(start_error)
                raise start_error
        with run.step('verify') as facts:
            again = _wait_started(cfg, adapter, version, server['pid'])
            facts.update(pid=again['pid'], version=again['version'], **handoff.served(cfg.home))
        say(f't3 {again["version"]} runs again (pid {again["pid"]})')
    except BaseException as e:
        if start_error is not None and e is not start_error:  # the journal failed too: keep why the start failed
            e.add_note(f'and the start had failed: {type(start_error).__name__}: {start_error}')
        return e, None
    return None, again


def _blind(cfg, adapter, server):
    """handoff.handover_blind for a copy: after the stop it starts the live build again, or, after an update caught
    at the stop (UpdateAtStop), whatever build the service state names then (#580)."""
    return handoff.handover_blind(cfg.home, [server['version'], handoff.ANY_BUILD], server['version'], adapter.service)


def _live_target_problem(cfg, adapter, run):
    """A copy of a home whose live T3 already runs the target restarts it and journals it as verified, as it does
    any live build: e.g. to put the service's main process on a build an in-app update moved T3 to (switch._adopt
    names this way). When no golive run verified that target yet, it must first pass the switch's adopt checks
    (switch.adopt_problems; the main process is what the restart puts right), else the copy refuses."""
    from golive import switch  # it uses this module
    runs = [r for r in journal.read(cfg.state_dir)[0] if r['id'] != run.id]
    if switch._newest_verified(runs) != cfg.target_version:
        wrong = switch.adopt_problems(cfg, adapter, runs, main_process=False)[0]
        if wrong:
            raise journal.Refused(f't3 {cfg.target_version} runs but no golive run verified it, and the switch\'s '
                                  f'checks do not hold: {"; ".join(wrong[:8])}; nothing was changed')


def run_copy(cfg, adapter, owner_says_go=False, say=print, ssh_clients_ok=False, rollout_copy=False, reserve=None):
    """The practice stop, in this process. Returns the result dict; raises journal.Refused (nothing changed or
    all undone), journal.Busy / Unfinished, or the error that ended a run (it then needs settling). When more
    than one thing failed, the first error is raised with the others as notes. From just before the stop until T3
    is verified again, upstream's update marker is kept and the home stays owned (handoff.py)."""
    with handoff.run_scope(cfg.home):  # a run that did not verify T3 leaves the marker to run out (60 s)
        return _run_copy(cfg, adapter, owner_says_go, say, ssh_clients_ok, rollout_copy, reserve)


def _run_copy(cfg, adapter, owner_says_go, say, ssh_clients_ok=False, rollout_copy=False, reserve=None):
    from golive import prune  # it uses this module
    with journal.run(cfg.state_dir, 'copy') as run:
        drop_left_pre_copies(run, cfg.backup_dir, cfg.state_dir)  # first: a killed run's folder takes no room
        prune.before_copy(run, cfg, say)  # prune old copies beyond keepCopies before space check and pre-copy
        code, result = check_mod.run_check(cfg, adapter, own_run=run, ssh_clients_ok=ssh_clients_ok)
        failed = [f'{c["name"]}: {c["detail"]}' for c in result['checks'] if not c['ok']]
        if code != 0:
            raise journal.Refused('; '.join(failed + result['info']) or 'check refused')
        if result.get('nothing') == 'already-on-target':  # "nothing to do" is the switch's answer, not a copy's
            if result.get('moveNeedsTarget'):  # follow mode, the pin behind (#2622): a copy moves nothing, so it is
                cfg = cfg.with_target(result['target'])  # judged as a copy of a T3 that runs its target
            _live_target_problem(cfg, adapter, run)
        elif result.get('nothing'):  # e.g. no database: no live server, nothing to protect
            raise journal.Refused('; '.join(result['info']) or f'nothing to copy ({result["nothing"]})')
        server = result['live']
        # and whether the kit can tell the new launcher after the stop: before the wait, the guard and the pre hooks,
        # so a refusal touches nothing and waits for nothing (#580)
        why = _home_problem(cfg) or _blind(cfg, adapter, server)
        if why is not None:
            raise journal.Refused(f'{why}; nothing was changed')
        incomplete, kept = incomplete_copies(cfg.backup_dir), kept_files(cfg.home)
        if incomplete or kept:
            say(_room_note(incomplete, kept)[2:])
        _free_check(cfg, _plan_total(cfg), incomplete, kept)  # before the wait: no use waiting hours for no room
        with_barrier = barrier.usable(cfg, server, owner_says_go, say)
        if cfg.quiet_command is None and not owner_says_go and not with_barrier:
            raise journal.Refused(barrier.NO_QUIET)
        if not owner_says_go and not with_barrier:
            wait_quiet(cfg, server['version'], say)
            _free_check(cfg, _plan_total(cfg), incomplete, kept)  # and again after it: the wait may have taken hours
        # the wait may have taken hours: all of it again
        why = _server_changed(cfg, adapter, server) or _home_problem(cfg) or _blind(cfg, adapter, server)
        if why is not None:
            raise journal.Refused(f'{why}; nothing was changed')
        dest = os.path.join(cfg.backup_dir, f't3-copy-{_stamp()}-{server["version"]}')
        if os.path.lexists(dest):
            raise journal.Refused(f'{dest} already exists; a copy never goes over another: try again in a second')
        say(f'pre-copy of the home into {dest}, while T3 runs')
        # the folder is the run's copy, kept (dropped_if_unused), once the copy at the stop began, and from the stop
        # until T3 is verified running again: never a home-sized delete while T3 may be down
        if reserve is None:
            def reserve(_total):
                return floor_bytes(cfg, _existing(cfg.backup_dir))[0]

        keep = {'stopped': False, 'copying': False, 'runsAgain': False, 'manifest': False}
        with dropped_if_unused(
            run, cfg.backup_dir, dest,
            lambda: ((keep['copying'] and (not rollout_copy or keep['manifest']))
                     or (keep['stopped'] and not keep['runsAgain'])),
        ) as made:
            with run.step('pre-copy', dest=dest, throwaway=True) as facts:
                held = precopy(run, cfg.home, dest, made, rollout_copy, reserve)
                facts['files'] = sum(h[0] == 'file' for h in held.values())
            check_precopy(cfg, held, reserve)
            with run.step('guard', throwaway=True) as facts:
                unit = facts['unit'] = f't3-golive-guard-{os.getpid()}-{os.urandom(3).hex()}'
                try:
                    adapter.run_detached(unit, [KIT_BIN, 'guard', '--run', run.id])
                    facts['waiting'] = _guard_waiting(cfg.state_dir, run.id)
                except osadapter.AdapterError as e:
                    facts.update(waiting=False, error=str(e))
            look = f'look at: journalctl --user -u {unit}, and {os.path.join(cfg.state_dir, GUARD_LOG)}'
            if not facts['waiting']:
                raise journal.Refused(f'the guard {unit} did not come up within {GUARD_WAIT} s'
                                      f'{": " + facts["error"] if "error" in facts else ""}; T3 was not stopped; '
                                      f'{look}')
            busy = barrier.hold(run, cfg, server, owner_says_go, say) if with_barrier else None
            if busy is not None:  # no pre hook ran, so no post hook does
                raise barrier.refusal(run, cfg, adapter, busy, say)
            failed_hook = _hooks(run, 'pre-hooks', cfg.pre_hooks, cfg.home)
            if failed_hook is None and not owner_says_go:
                failed_hook = barrier.changed(run, cfg, server, with_barrier, lambda: quiet_now(cfg, server['version']))
            if failed_hook is None:  # the last look before the stop
                failed_hook = _server_changed(cfg, adapter, server) or _home_problem(cfg)
            if failed_hook is None and not _guard_alive(adapter, unit):
                failed_hook = f'the guard {unit} is not running any more ({look})'
            failed_hook = failed_hook or precopy_problem(cfg, held, reserve)
            # before the marker: a run refused here leaves none behind for SSH launches to wait on
            failed_hook = failed_hook or _blind(cfg, adapter, server) or open_gap(cfg.home)
            if failed_hook is not None:
                again = _hooks(run, 'post-hooks', cfg.post_hooks, cfg.home)
                if again:  # jobs may stay paused: not a clean refusal, the owner must look (settle)
                    raise RuntimeError(f'{failed_hook}; T3 was not stopped; then a post hook failed: {again}')
                raise barrier.refusal(run, cfg, adapter, failed_hook, say)
            say(f'stopping {osadapter.UNIT} (t3 {server["version"]}, pid {server["pid"]}) for the copy')
            error, lock, stopping, watch = None, None, False, None
            try:
                # From before the stop until T3 runs again: a server a desktop app's SSH launch starts on the home is
                # stopped (strays.py); one that ran while the copy was made fails the copy (it may miss its writes).
                watch = strays.Watch(cfg.home, adapter.own_unit())
                keep['stopped'] = True
                with run.step('stop-service', version=server['version'], pid=server['pid'], ownerSaysGo=owner_says_go,
                              marker=handoff.marker_path(cfg.home)):
                    stopping = True
                    adapter.stop()
                    _wait_stopped(adapter, server['pid'])
                    lock = hold_owner_lock(os.path.join(cfg.home, 'userdata'), STOP_WAIT)
                    if handoff.adopt(cfg.home, lock):  # held until the start hands the home over
                        lock = None
                    _same_after_stop(cfg, server)
                strays.checkpoint(run, watch, say)
                deadline = _clock() + cfg.stop_limit_seconds
                with run.step('cold-copy', dest=dest) as facts:
                    keep['copying'] = True
                    entries, total, left_out, fresh = finish_copy(run, cfg.home, dest, deadline, held, reserve)
                    facts.update(files=sum(e['kind'] == 'file' for e in entries), bytes=total, leftOut=left_out,
                                 copiedAtStop=len(fresh), bytesAtStop=sum(e['bytes'] for e in fresh))
                strays.checkpoint(run, watch, say, copied=True)
                with run.step('read-back') as facts:
                    read_back(cfg.home, dest, fresh, deadline)  # the rest the pre-copy read back, and is unchanged
                    facts['sha256'] = {e['path']: e['sha256'] for e in entries if e['path'] in _family(live.DATABASE)}
                strays.checkpoint(run, watch, say, copied=True)
                with run.step('manifest') as facts:
                    write_manifest(run, dest, {
                        'manifestVersion': MANIFEST_VERSION, 'complete': True, 'createdAt': _stamp(), 'runId': run.id,
                        'home': cfg.home, 'liveVersion': server['version'], 'bytes': total, 'files': entries,
                        'leftOut': left_out})
                    keep['manifest'] = True
                    facts['manifest'] = os.path.join(dest, MANIFEST)
                    facts['reportCounts'] = result.get('counts')  # read by check before the wait; `back` compares
            except BaseException as e:
                error = e
            finally:
                if lock is not None:
                    lock.close()
            errors = [error] if error is not None else []
            if stopping:
                # After an update caught at the stop the service starts the build its state names (or upstream's
                # launcher finishes or rolls back the pending update): wait for whichever build, and say which runs.
                updated = isinstance(error, UpdateAtStop)
                restart_error, again = _restart(run, cfg, adapter, server, say, None if updated else server['version'])
                keep['runsAgain'] = restart_error is None
                if restart_error is not None:
                    errors.append(restart_error)
                elif updated:
                    error.add_note(f'T3 runs again, on t3 {again["version"]} (pid {again["pid"]})')
            if watch is not None:  # it ran until T3 ran again: what it stopped since the last step is journalled now
                watch.close()
                try:
                    strays.journal_stops(run, watch, say)
                except BaseException as e:
                    errors.append(e)
            if with_barrier:  # T3 runs again (or did not come up: then it stays up for whoever starts it)
                try:
                    if why := barrier.let_go(run, cfg, adapter, say):
                        errors.append(RuntimeError(why))
                except BaseException as e:
                    errors.append(e)
            try:  # a journal that cannot be written stops this too: the guard then runs the post hooks
                failed_hook = _hooks(run, 'post-hooks', cfg.post_hooks, cfg.home)
                if failed_hook:
                    errors.append(RuntimeError(f'post hook failed: {failed_hook}'))
            except BaseException as e:
                errors.append(e)
            if errors:
                first = errors[0]
                for later in errors[1:]:
                    first.add_note(f'then: {type(later).__name__}: {later}')
                raise first
            return {'copy': dest, 'bytes': total, 'liveVersion': server['version'], 'leftOut': left_out,
                    'incompleteCopies': [f for f, _ in incomplete], 'keptFiles': [f for f, _ in kept]}


def _guard_checks(run):
    steps = {(s['step'], s['phase']) for s in run['steps']}
    paused = ('pre-hooks', 'started') in steps and ('post-hooks', 'done') not in steps
    return ('stop-service', 'started') in steps, paused


def guard(cfg, adapter, run_id):
    """Started detached by a copy run before T3 stops. Logs that it waits (the run stops T3 only after this line),
    then waits for that run to end however it ends (the lock frees when its holder dies), then starts T3 if the
    run had stopped it and left it stopped and the service is enabled (a copy never disables it; a back W1 that
    stopped disables it on purpose), and runs the post hooks if the run ran the pre hooks but not the post hooks. A
    journal it cannot read fails open: T3 is started if it is not active and enabled, and the post hooks run (each
    is safe twice). It changes nothing else and writes no journal line (the run, ended or killed, stays as it is for
    the owner). Logs to <stateDir>/guard.log. Returns what it did."""
    try:
        _guard_log(cfg.state_dir, {'run': run_id, 'waiting': True})
    except OSError:
        pass  # the run then does not see this guard and refuses before T3 stops
    # A slow guard must not take the kit lock from the rehearsal that follows a successful copy.
    # Still check the service: even a verified server could have exited since the copy's last check.
    ended = journal.ended_run(cfg.state_dir, run_id)
    if ended and ended['command'] == 'copy' and ended['end']['result'] == 'ok' and not barrier.needs_lift(ended):
        stopped, paused = _guard_checks(ended)
        try:
            if not paused and (not stopped or adapter.service()['active']):
                return _guard_done(cfg.state_dir, run_id, True, [])
        except osadapter.AdapterError:
            pass  # check again under the lock before recovery
    with journal.lock(cfg.state_dir, 'guard', exclusive=True, wait=True):
        did = []
        try:
            runs, _ = journal.read(cfg.state_dir)
            mine = [r for r in runs if r['id'] == run_id]
            stopped, paused = _guard_checks(mine[0]) if mine else (False, False)
            raised = bool(mine) and barrier.needs_lift(mine[0])
        except (journal.Damaged, OSError) as e:  # Newer included
            mine, stopped, paused, raised = [], True, True, True
            did.append(f'journal unreadable, so T3 is put back as if the run had stopped it: {e}')
        if stopped:
            try:
                svc = adapter.service()
                if not svc['active'] and not svc['enabled']:  # a copy never disables it; a back W1 does, on purpose
                    did.append(f'{osadapter.UNIT} is not enabled: left stopped (a back W1 that stopped may hold it)')
                elif not svc['active']:
                    open_gap(cfg.home)  # a marker that runs out by itself: this guard does not wait for T3
                    # the killed run's stray watch died with it: one of the guard's own until T3 is started
                    with strays.watching(cfg.home, adapter.own_unit()) as watch:
                        try:  # a holder some run left (#530) lets go to the launcher, as the kit's own lock does
                            handoff.starting(cfg.home, adapter.start, None, adapter.service)
                        finally:
                            handoff.close(cfg.home)
                    did.append(f'started {osadapter.UNIT}')
                    did += [f'stopped a stray server: {strays.described(watch.all())}'] if watch.all() else []
            except osadapter.AdapterError as e:
                did.append(f'could not start {osadapter.UNIT}: {e}')
        if raised:
            did += [line] if (line := barrier.told(barrier.release(cfg, adapter, run_id))) else []
        if paused:
            did += pause.run_post_hooks(cfg.state_dir, cfg.post_hooks,
                                        lambda p: _run_command(p, cfg.home, HOOK_TIMEOUT))
        return _guard_done(cfg.state_dir, run_id, bool(mine), did)


def _guard_done(state_dir, run_id, found, did):
    try:
        _guard_log(state_dir, {'run': run_id, 'found': found, 'did': did})
    except OSError:
        pass
    return did


def main_copy(cfg, adapter, here, owner_says_go, out=sys.stdout, err=sys.stderr, ssh_clients_ok=False, target=None):
    if not here:
        unit = f't3-golive-copy-{_stamp().lower()}'
        argv = ([KIT_BIN, 'copy', '--here'] + (['--target', target] if target is not None else [])
                + (['--owner-says-go'] if owner_says_go else [])
                + (['--ssh-clients-ok'] if ssh_clients_ok else []))
        try:
            adapter.run_detached(unit, argv)
        except osadapter.AdapterError as e:
            print(f't3-golive: {e}', file=err)
            return 1
        print(f'started detached as {unit}: it waits until every run is paused (an older T3: for a quiet point), then '
              f'stops T3 for the copy and starts it again. Follow it with: journalctl --user -u {unit} -f',
              file=out)
        return 0
    if adapter.inside_service():
        print(f't3-golive: this runs inside {osadapter.UNIT}; stopping it would kill this copy half-way. Run '
              '`t3-golive copy` without --here (it runs detached).', file=err)
        return 1
    try:
        result = run_copy(cfg, adapter, owner_says_go, say=lambda line: print(line, file=out, flush=True),
                          ssh_clients_ok=ssh_clients_ok)
    except journal.Refused as e:
        print(f'Refused: {e}', file=err)
        return 1
    except (journal.Busy, journal.Unfinished, journal.Damaged) as e:
        print(f't3-golive: {e}', file=err)
        return 1
    except Exception as e:
        notes = ''.join(f'\n{n}' for n in getattr(e, '__notes__', ()))
        print(f't3-golive: the copy failed: {type(e).__name__}: {e}{notes}\nT3 was started again if the run got that '
              f'far; the copy folder (if any) has no manifest and is never used. {journal.SETTLE_HINT}', file=err)
        return 1
    print(f'copy done: {result["copy"]} ({result["bytes"] // MB} MB, t3 {result["liveVersion"]}); read back, '
          'manifest written, T3 runs again', file=out)
    return 0
