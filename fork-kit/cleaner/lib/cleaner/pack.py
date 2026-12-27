"""The `pack-backups` rule: the folders an update tool leaves as backups (`backups.folder`, names that start with
one of `backups.prefixes` and then a time stamp such as 20261128T013355Z) are kept as they are for the newest
`backups.keep` folders of each prefix (archives do not count); each older one is packed into `<name>.tar.zst` beside it, and the folder goes only
after that archive has been read back whole and holds every file of the folder with the same bytes.

It deletes no content and never deletes an archive, its own or one already there: what to do with old archives is
the owner's call. At every moment the folder or a checked archive is there, never neither:

- killed while packing: the hidden part file (`.<name>.tar.zst.<hex>.cleaner-part`) stays beside the folder; the
  next run removes it and packs again;
- killed after the archive got its name, or half-way through removing the folder: both are there; the next run
  reads the archive back against what is left of the folder and removes the rest only when every file left is in
  it with the same bytes. An archive already there must have been quiet for QUIET_HOURS, is synced to the disk
  before it is read back, and must list each name once, in normal form, never below a link it holds, and nothing
  outside the folder. An archive beside a folder that holds anything else (made by somebody else, or the folder
  changed since) keeps both, and the plan names it;
- a folder that changed in the last QUIET_HOURS, is in use, holds a KEEP file, a git folder, a mount or another
  owner's file is kept as it is (guard.examine), and a disk without room for the archive plus
  compressCold.keepFreeGB is refused before anything is written, and stops the packing if it gets that full.

Names that are not `<prefix><stamp>...`, files beside the folders and part files of other tools are never touched.
"""
import hashlib, os, re, secrets, stat, subprocess, tarfile, tempfile, threading, time

from . import guard
from .compress import ZSTD, deadline, free_bytes, zstd
from .facts import Untouched, stop_group
from .guard import Refusal

RULE = 'pack-backups'
SUFFIX = '.tar.zst'
STAMP = re.compile(r'^\d{8}T\d{6}Z')                # what follows the prefix: when the backup was made
PART = '.cleaner-part'
PART_NAME = re.compile(r'^\.(.+)' + re.escape(SUFFIX) + r'\.[0-9a-f]{8}' + re.escape(PART) + '$')
QUIET_HOURS = 1             # a folder changed more recently than this may still be being written
TAR = '/usr/bin/tar'        # GNU tar; tests may point it elsewhere
LEVEL = ('-q', '-10', '-T2')
CHUNK = 1024 * 1024
FREE_EVERY = 256 * CHUNK    # while packing, the free room is read again after this much is written
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


def stamp_of(prefix, name):
    """The time stamp of a backup name of this prefix (folder or archive), or None when it is no such name."""
    if not name.startswith(prefix):
        return None
    found = STAMP.match(name[len(prefix):])
    return found.group(0) if found else None


def _free(path):
    try:
        fd = os.open(path, DIR_FLAGS)
    except OSError:
        return None
    try:
        return free_bytes(fd)
    finally:
        os.close(fd)


def _needed(cfg, size):
    """Room the disk must have before packing a folder of `size` bytes: half of it (the backups here pack to about a
    seventh) plus what compressCold keeps free."""
    return size // 2 + cfg.keep_free


def pack_answer(cfg, facts, path, archived):
    """(refusal, look) for one backup folder older than the newest `keep`. `archived`: its archive is already
    there (then only the read-back and the removal are left)."""
    look = guard.examine(cfg, facts, path, 'pack')
    if look.refusal is not None:
        return look.refusal, look
    age = facts.now - look.newest
    if age < QUIET_HOURS * 3600:
        return Refusal(f'changed under {QUIET_HOURS} h ago', f'something in it changed {int(max(age, 0) // 60)} min ago '
                                                              '(it may still be being written)'), look
    if archived:
        refusal = _archive_quiet(path + SUFFIX, facts.now)
        if refusal is not None:
            return refusal, look
    else:
        free = _free(os.path.dirname(path))
        if free is None:
            return Refusal('could not read', f'the free room on the disk of {os.path.dirname(path)}'), look
        if free < _needed(cfg, look.size):
            return Refusal('disk too full', f'{_human(free)} free, packing needs {_human(_needed(cfg, look.size))}'), look
    return None, look


def _archive_quiet(archive, now, st=None):
    """A Refusal when the archive already there changed in the last QUIET_HOURS (somebody may still be writing it),
    or is no file of its own."""
    try:
        st = st or os.lstat(archive)
    except OSError as ex:
        return Refusal('could not read', f'{os.path.basename(archive)}: {ex.strerror}')
    if not stat.S_ISREG(st.st_mode):
        return Refusal('not a candidate', f'{os.path.basename(archive)} is no file: the folder stays')
    age = now - guard.changed(st)
    if age < QUIET_HOURS * 3600:
        return Refusal(f'changed under {QUIET_HOURS} h ago', f'{os.path.basename(archive)} changed '
                       f'{int(max(age, 0) // 60)} min ago (it may still be being written): the folder stays')
    return None


def _human(n):
    from .rules import human
    return human(n)


def _backups(cfg, names):
    """{prefix: [(stamp, base, folder?, archive?)]} newest first, from the names in the backups folder."""
    found = {}
    for prefix in cfg.backup_prefixes:
        bases = {}
        for name in names:
            stamp = stamp_of(prefix, name)
            if stamp is None:
                continue
            base, archive = (name[:-len(SUFFIX)], True) if name.endswith(SUFFIX) else (name, False)
            if base.endswith('.tar') or '.tar.' in base:
                continue                # another tool's part file, or an archive of another kind: never ours
            entry = bases.setdefault(base, [stamp, base, False, False])
            entry[3 if archive else 2] = True
        found[prefix] = sorted((tuple(entry) for entry in bases.values()), key=lambda e: (e[0], e[1]), reverse=True)
    return found


def _folders(backups):
    """(index, backup) of the backups that are folders by name, newest first: `keep` counts these only, so the
    newest folders stay as they are even when newer backups exist only as archives. An archive alone is never
    deleted and is not counted."""
    return enumerate(backup for backup in backups if backup[2])


def plan_pack(cfg, facts, plan, measure):
    from .rules import Item, Kept
    folder = cfg.backup_folder
    if not folder:
        return
    if guard.foreign(folder):
        plan.kept.append(Kept(folder, RULE, "not this user's", 'skipped'))
        return
    try:
        st = os.lstat(folder)
    except FileNotFoundError:
        return
    except OSError as ex:
        plan.kept.append(Kept(folder, RULE, 'could not read', f'{folder}: {ex.strerror}'))
        return
    if not stat.S_ISDIR(st.st_mode) or os.path.realpath(folder) != folder:
        plan.kept.append(Kept(folder, RULE, 'symbolic link', f'{folder} is, or is reached through, a link, or is no folder'))
        return
    try:
        names = sorted(os.listdir(folder))
    except OSError as ex:
        plan.kept.append(Kept(folder, RULE, 'could not read', f'{folder}: {ex.strerror}'))
        return
    programs = [name for name, there in ((ZSTD, zstd() is not None), (TAR, os.access(TAR, os.X_OK))) if not there]
    for name in names:
        found = PART_NAME.match(name)
        if found is None:
            continue
        path = os.path.join(folder, name)
        # The run lock holds one run at a time, so a part file of this rule is one an earlier run left.
        look = guard.examine(cfg, facts, path, 'pack')
        if look.refusal is not None:
            plan.kept.append(Kept(path, RULE, look.refusal.code, look.refusal.detail, look.size))
        else:
            plan.items.append(Item('part', path, RULE, 'an archive an earlier run stopped writing (its folder is still '
                                                       'there or it is packed again)', look.size, look))
    for prefix, backups in _backups(cfg, names).items():
        for index, (_, base, is_folder, archived) in _folders(backups):
            path = os.path.join(folder, base)
            try:
                if not stat.S_ISDIR(os.lstat(path).st_mode):
                    continue            # a file with a backup's name is no backup folder
            except OSError as ex:
                plan.kept.append(Kept(path, RULE, 'could not read', ex.strerror))
                continue
            if index < cfg.backup_keep:
                plan.kept.append(Kept(path, RULE, f'newest {cfg.backup_keep} kept as they are',
                                      f'{prefix}: number {index + 1} from the newest',
                                      guard.measure(path) if measure else None))
                continue
            if programs:
                plan.kept.append(Kept(path, RULE, 'could not read', f'{", ".join(programs)} is not installed: nothing is packed'))
                continue
            refusal, look = pack_answer(cfg, facts, path, archived)
            if refusal is not None:
                plan.kept.append(Kept(path, RULE, refusal.code, refusal.detail, look.size if measure else None))
                continue
            why = (f'{base}{SUFFIX} is already there: read back, then the folder goes' if archived
                   else f'older than the newest {cfg.backup_keep} of {prefix}: packed into {base}{SUFFIX}, read back, '
                        'then the folder goes')
            item = Item('pack', path, RULE, why, look.size, look)
            item.archived, item.ctx = archived, cfg
            plan.items.append(item)


def recheck(cfg, facts, item):
    folder = os.path.dirname(item.path)
    if not cfg.backup_folder or folder != cfg.backup_folder:
        return Refusal('not a candidate', 'not in the backups folder of the machine file')
    name = os.path.basename(item.path)
    if item.kind == 'part':
        if PART_NAME.match(name) is None:
            return Refusal('not a candidate', 'not a part file of this rule')
        look = guard.examine(cfg, facts, item.path, 'pack')
        item.look = look
        return look.refusal
    try:
        names = os.listdir(folder)
    except OSError as ex:
        return Refusal('could not read', f'{folder}: {ex.strerror}')
    for prefix, backups in _backups(cfg, names).items():
        for index, (_, base, is_folder, archived) in _folders(backups):
            if base != name:
                continue
            if index < cfg.backup_keep:
                return Refusal('not a candidate', f'no longer an older backup folder of {prefix}')
            refusal, look = pack_answer(cfg, facts, item.path, archived)
            item.look, item.archived, item.ctx = look, archived, cfg
            return refusal
    return Refusal('not a candidate', 'no longer a backup folder of a listed prefix')


# --- doing it -----------------------------------------------------------------------------------------------------
class _Pipe:
    """Processes in a row, all stopped when they take longer than `seconds` (a hung tar or zstd would else hold the
    run lock for good)."""

    def __init__(self, argvs, stdin, seconds, what):
        self.what, self.seconds, self.late, self.procs, self.errs = what, seconds, False, [], []
        try:
            for argv in argvs:
                err = tempfile.TemporaryFile()
                self.errs.append(err)
                proc = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE, stderr=err, start_new_session=True)
                if stdin is not None and self.procs:
                    self.procs[-1].stdout.close()   # the next one reads it now
                self.procs.append(proc)
                stdin = proc.stdout
        except OSError as ex:
            self.kill()
            raise Untouched(f'{what}: {ex.strerror}: the folder stays') from None
        self.out = self.procs[-1].stdout
        self.timer = threading.Timer(seconds, self._stop)
        self.timer.daemon = True
        self.timer.start()

    def _stop(self):
        self.late = True
        for proc in self.procs:
            stop_group(proc)

    def kill(self):
        if getattr(self, 'timer', None) is not None:
            self.timer.cancel()
        for proc in self.procs:
            stop_group(proc)
            proc.wait()
        for err in self.errs:
            err.close()

    def finish(self):
        """Waits for every process; raises Untouched when one failed or they ran out of time."""
        try:
            codes = [proc.wait() for proc in self.procs]
            self.timer.cancel()
            if self.late:
                raise Untouched(f'{self.what} took longer than {self.seconds:.0f} s and was stopped: the folder stays')
            for proc, code, err in zip(self.procs, codes, self.errs):
                if code != 0:
                    err.seek(0)
                    text = err.read(500).decode('utf-8', 'replace').strip().splitlines()
                    raise Untouched(f'{self.what}: {os.path.basename(proc.args[0])} failed '
                                    f'({text[-1] if text else f"exit {code}"}): the folder stays')
        finally:
            for err in self.errs:
                err.close()


def _write_part(cfg, parent, folder, name, part, size):
    """tar | zstd into the new part file (only this user may read it: a backup holds logins). Raises Untouched
    when it fails or the disk gets too full; the caller removes the part."""
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
    try:
        pipe = _Pipe([[TAR, '--create', '--file=-', '--format=pax', '--hard-dereference', '--numeric-owner',
                       '-C', folder, '--', name], [zstd(), *LEVEL, '-c']], subprocess.DEVNULL, deadline(size), 'packing')
        written, check = 0, FREE_EVERY
        try:
            while True:
                chunk = pipe.out.read(CHUNK)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    view = view[os.write(fd, view):]
                written += len(chunk)
                if written >= check:
                    check += FREE_EVERY
                    free = free_bytes(fd)
                    if free < cfg.keep_free:
                        raise Untouched(f'the disk got too full while packing ({_human(free)} free): the folder stays')
        except BaseException:
            pipe.kill()
            raise
        finally:
            pipe.out.close()
        pipe.finish()
        os.fsync(fd)
    finally:
        os.close(fd)


def _tree(path, look):
    """{relative name (from the folder's parent): (kind, lstat)} of the folder and everything in it, never through a
    link. Raises Untouched for an entry the last check did not see, or one that is no file, folder or link."""
    top = os.path.basename(path)
    found = {}
    stack = [(path, top)]
    while stack:
        here, shown = stack.pop()
        st = os.lstat(here)
        if here != path and (st.st_dev != look.ident[0] or st.st_ino not in look.seen):
            raise Untouched(f'{shown}: not there at the last check (made or moved in since): the folder stays')
        if stat.S_ISDIR(st.st_mode):
            found[shown] = ('dir', st)
            for entry in sorted(os.listdir(here)):
                stack.append((os.path.join(here, entry), f'{shown}/{entry}'))
        elif stat.S_ISREG(st.st_mode):
            found[shown] = ('file', st)
        elif stat.S_ISLNK(st.st_mode):
            found[shown] = ('link', st)
        else:
            raise Untouched(f'{shown} is no file, folder or link: the folder stays')
    return found


def _file_sha(parent_dir, name, st):
    """sha256 of the file at parent_dir/name, which must still be the file `st` describes."""
    fd = os.open(os.path.join(parent_dir, name), READ)
    try:
        now = os.fstat(fd)
        if (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) != (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns):
            raise Untouched(f'{name} changed while it was compared: the folder stays')
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, CHUNK)
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)
    finally:
        os.close(fd)


def member_name(member):
    """The member's name, when it is written the one way the read-back can compare: no `./`, `.`, `..` or empty part
    (`//`), not absolute, and no trailing `/` but on a folder (tarfile takes that off a folder). Else Untouched: GNU
    tar restores `top/./x` or `top//x` over `top/x`, so a second copy under such a name would never be compared."""
    name = member.name
    if name.startswith('/') or name.endswith('/') or any(part in ('', '.', '..') for part in name.split('/')):
        raise Untouched(f'the archive holds {name!r}, a name not in normal form (./, //, .. or a trailing /; a restore '
                        'may write it over another file): both stay (compare them by hand)')
    return name


def verify(archive_fd, path, look, size, exact=True):
    """Reads the whole archive back (zstd checks its own checksum on the way) and compares it with the folder as it
    is now: every folder, link and file in the folder must be in the archive with the same kind, link target, size
    and sha256. Each name must be in it once (a tar with a name twice restores the last copy), in normal form
    (member_name), never below a link member (a restore writes through the link) and nothing outside the folder. `exact` (an archive this run just wrote): nothing else either. Not exact (an archive already there):
    more names in the folder do not matter, since an earlier run may have removed part of the folder. Raises
    Untouched when anything differs or cannot be read. Pages are dropped from the cache first: the bytes come from
    the disk."""
    parent_dir = os.path.dirname(path)
    try:
        tree = _tree(path, look)
    except OSError as ex:
        raise Untouched(f'{ex.filename or path}: {ex.strerror}: the folder stays') from None
    os.posix_fadvise(archive_fd, 0, 0, os.POSIX_FADV_DONTNEED)
    os.lseek(archive_fd, 0, os.SEEK_SET)
    pipe = _Pipe([[zstd(), '-q', '-d', '-c']], archive_fd, deadline(size), 'reading the archive back')
    left = dict(tree)
    top = os.path.basename(path)
    names, links, above = set(), set(), set()
    try:
        try:
            with tarfile.open(fileobj=pipe.out, mode='r|') as tar:
                for member in tar:
                    name = member_name(member)
                    if name in names:
                        raise Untouched(f'{name} is in the archive more than once (a restore brings back the last '
                                        'copy): both stay (compare them by hand)')
                    names.add(name)
                    parts = name.split('/')
                    through = [p for p in ('/'.join(parts[:i]) for i in range(1, len(parts))) if p in links]
                    if through or (member.issym() and name in above):
                        raise Untouched(f'{name} is below a link in the archive ({through[0] if through else name}; a '
                                        'restore writes through it): both stay (compare them by hand)')
                    above.update('/'.join(parts[:i]) for i in range(1, len(parts)))
                    if member.issym():
                        links.add(name)
                    if name != top and not name.startswith(top + '/'):
                        raise Untouched(f'the archive holds {name}, which is not in {top}: both stay')
                    want = left.pop(name, None)
                    if want is None:
                        if exact:
                            raise Untouched(f'the archive holds {name}, which is not in the folder (it changed while '
                                            'packing): the folder stays')
                        continue
                    kind, st = want
                    if kind == 'dir':
                        ok = member.isdir()
                    elif kind == 'link':
                        ok = member.issym() and member.linkname == os.readlink(os.path.join(parent_dir, name))
                    else:
                        ok = member.isreg() and member.size == st.st_size
                        if ok:
                            digest, src = hashlib.sha256(), tar.extractfile(member)
                            while True:
                                chunk = src.read(CHUNK)
                                if not chunk:
                                    break
                                digest.update(chunk)
                            ok = digest.hexdigest() == _file_sha(parent_dir, name, st)
                    if not ok:
                        raise Untouched(f'{name} in the archive differs from the folder: both stay (compare them by hand)')
        except (tarfile.TarError, EOFError) as ex:
            raise Untouched(f'the archive cannot be read as tar ({ex}): both stay') from None
        except OSError as ex:
            raise Untouched(f'{ex.filename or path}: {ex.strerror}: the folder stays') from None
        rest = pipe.out.read(CHUNK)
        while rest:                     # tar's end blocks and padding: zstd must reach its end to check it
            rest = pipe.out.read(CHUNK)
    except BaseException:
        pipe.kill()
        raise
    finally:
        pipe.out.close()
    pipe.finish()
    if left:
        missing = sorted(left)
        raise Untouched(f'the archive lacks {missing[0]}' + (f' and {len(missing) - 1} more' if len(missing) > 1 else '')
                        + ': both stay')


def _sync(parent):
    os.fsync(parent)


def pack(item):
    """Packs the folder into its archive (unless an earlier run did), reads the archive back against the folder, and
    only then removes the folder. Never removes or replaces an archive. Raises Untouched when the folder stays as it
    was."""
    from .rules import _open_parent, clock, remove_tree
    cfg = item.ctx
    path, name = item.path, os.path.basename(item.path)
    archive = name + SUFFIX
    folder = os.path.dirname(path)
    try:
        parent = _open_parent(path)
    except OSError as ex:
        raise Untouched(f'{path}: its folder: {ex.strerror}: nothing done') from None
    try:
        made = None
        if not item.archived:
            part = f'.{archive}.{secrets.token_hex(4)}{PART}'
            try:
                _write_part(cfg, parent, folder, name, part, item.size)
                made = part
                target = part
            except BaseException:
                try:
                    os.unlink(part, dir_fd=parent)
                except FileNotFoundError:
                    pass
                raise
        else:
            target = archive
        try:
            fd = os.open(target, READ, dir_fd=parent)
        except OSError as ex:
            raise Untouched(f'{target}: {ex.strerror}: the folder stays') from None
        try:
            ast = os.fstat(fd)
            if not stat.S_ISREG(ast.st_mode):
                raise Untouched(f'{target} is no file: the folder stays')
            if made is None:
                # An archive somebody else made: it must be quiet, and its pages on the disk before it is read
                # back (dropping the cache keeps dirty pages), so a crash after the folder goes cannot cut it short.
                refusal = _archive_quiet(target, time.time(), ast)
                if refusal is not None:
                    raise Untouched(f'{refusal.code}: {refusal.detail}')
                os.fsync(fd)
            item.look.checked = clock()     # a file changed after this stops the removal (rules._clear)
            verify(fd, path, item.look, item.size, exact=made is not None)
            now = os.fstat(fd)
            if (now.st_size, now.st_mtime_ns, now.st_ctime_ns) != (ast.st_size, ast.st_mtime_ns, ast.st_ctime_ns):
                raise Untouched(f'{target} changed while it was read back: the folder stays')
        except BaseException:
            if made is not None:
                os.unlink(made, dir_fd=parent)
            raise
        finally:
            os.close(fd)
        if made is not None:
            try:
                os.link(made, archive, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
            except FileExistsError:
                os.unlink(made, dir_fd=parent)
                raise Untouched(f'{archive} appeared while packing (somebody else made it): the folder stays; the '
                                'next run reads that archive back') from None
            except BaseException:
                os.unlink(made, dir_fd=parent)
                raise
            os.unlink(made, dir_fd=parent)
            _sync(parent)
    finally:
        os.close(parent)
    remove_tree(path, item.look)
    item.result = f'{path} ({_human(item.size)}) into {archive}'
