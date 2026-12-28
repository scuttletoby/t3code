"""One row per direct work folder. Names and file metadata only for the inventory."""
import collections, copy, errno, os, stat, time

from . import config, guard, rules
from .facts import GITHUB_URL, Unreadable, git, origin_url, worktree_list
from .guard import Refusal

DAYS = 7
HEADER = 'path\tbytes\tnewest_file_utc\tproject\tkind\tfiles\tcontents\tclass\treason'


class WorkRoot(config.CloneRoot):
    def __init__(self, root, keep=(), move=(), regenerable=()):
        super().__init__(root, regenerable)
        self.keep, self.move = keep, move


def field(value):
    return str(value).encode('utf-8', 'backslashreplace').decode().replace('\\', '\\\\').replace(
        '\t', '\\t').replace('\r', '\\r').replace('\n', '\\n')


class Row:
    def __init__(self, path):
        self.path, self.kind, self.project = path, 'folder', ''
        self.size, self.files, self.newest, self.latest = 0, 0, None, 0
        self.types, self.names, self.links = collections.Counter(), [], set()
        self.status, self.reason, self.look = 'keep', None, None
        self.ident = None

    def line(self):
        newest = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.newest)) if self.newest is not None else ''
        contents = [f'{n} {suffix}' for suffix, n in self.types.most_common(8)]
        if self.names:
            contents.append('top: ' + ', '.join(sorted(self.names)[:8]))
        reason = self.reason.code + (': ' + self.reason.detail if self.reason.detail else '')
        return '\t'.join(map(field, (self.path, self.size, newest, self.project, self.kind, self.files,
                                     '; '.join(contents), self.status, reason)))

    def visit(self, parent, name, st, top=False, admin=False):
        """Keep measuring even after a veto. Open each folder relative to its checked parent, never via links."""
        mode = st.st_mode
        when = guard.changed(st)
        self.latest = max(self.latest, when)
        if not stat.S_ISDIR(mode):
            self.newest = max(self.newest or when, when)
            self.files += 1
            if not admin:
                suffix = os.path.splitext(name)[1].lower()
                self.types[suffix if suffix and len(suffix) < 20 else 'other'] += 1
            if st.st_nlink > 1:
                self.reason = self.reason or Refusal('hard link', name)
                if st.st_ino in self.links:
                    return
                self.links.add(st.st_ino)
            if not stat.S_ISREG(mode):
                self.reason = self.reason or Refusal('symbolic link' if stat.S_ISLNK(mode) else 'special file', name)
            elif not mode & stat.S_IRUSR:
                self.reason = self.reason or Refusal('could not read', name)
        self.size += st.st_blocks * 512
        if not stat.S_ISDIR(mode):
            return
        fd = os.open(name, rules.DIR_FLAGS, dir_fd=parent)
        try:
            if not os.path.samestat(st, os.fstat(fd)):
                raise OSError(errno.ESTALE, 'changed while opening')
            with os.scandir(fd) as entries:
                for entry in entries:
                    child = entry.stat(follow_symlinks=False)
                    if top:
                        self.names.append(entry.name)
                    if child.st_dev != st.st_dev:
                        raise Unreadable('mount inside folder')
                    self.visit(fd, entry.name, child, admin=admin or entry.name == '.git')
            if os.fstat(fd).st_ctime_ns != st.st_ctime_ns:
                self.reason = Refusal('in use', 'changed during scan')
        finally:
            os.close(fd)


def clone_refusal(cfg, facts, root, row):
    path = row.path
    if not row.project:
        return Refusal('no GitHub origin')
    entries = worktree_list(path)
    if len(entries) != 1 or entries[0].get('worktree') != path or 'bare' in entries[0]:
        return Refusal('linked or unknown worktrees')
    if not entries[0].get('HEAD', '').strip('0'):
        return Refusal('no commit')
    refusal = rules.borrow_refusal(cfg, path)
    if refusal:
        return refusal
    # Ask for individual files even below ignored directories. The clone rule's implicit exceptions
    # (generated hooks, for example) do not count as an operator's explicit list here.
    for name in git(path, 'ls-files', '--others', '-z').split('\0'):
        if name and not any(part in root.regenerable for part in name.split('/')[:-1]):
            return Refusal('local files', name)
    refusal, _ = rules.only_here(facts, root, path, 'clone', row.project)
    if refusal:
        return refusal
    # Also retain dangling commits with no ref or reflog left to prove them pushed.
    alone = rules.lonely(path, facts.local.objects(path), ['--all', '--reflog'])
    if alone:
        return Refusal('unreferenced commit', alone[:10])
    return None


def decide(cfg, facts, root, row):
    path = row.path
    if row.reason:
        return row.reason
    if row.kind == 'worktree':
        return Refusal('linked worktree')
    if row.kind == 'folder' and any(n not in root.regenerable for n in row.names):
        row.status = 'unclear'
        return Refusal('unclassified contents', 'no proof these can be made again')
    if facts.now - row.latest < DAYS * rules.DAY:
        return Refusal('changed within seven days')
    refusal = guard.above_refusal(path, facts.mounts()) or rules.workspace_refusal(facts, path)
    if refusal:
        return refusal
    if rules._hidden_unread(facts.processes()):
        return Refusal('could not read', 'a running process hides its open files')
    if row.kind == 'clone':
        refusal = clone_refusal(cfg, facts, root, row)
        if refusal:
            return refusal
    look = guard.examine(cfg, facts, path, 'clone' if row.kind == 'clone' else 'path', folders=True)
    if look.refusal:
        return look.refusal
    if look.gits:
        return Refusal('another git folder inside')
    if look.ident != row.ident or look.newest != row.latest or look.size != row.size:
        return Refusal('in use', 'changed during scan')
    row.look, row.status = look, 'may go'
    return Refusal('unchanged for seven days', 'no local work found')


def inspect(cfg, facts, root, path, interrupted=False):
    row = Row(path)
    name = os.path.basename(path)
    try:
        started = rules.clock()
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            row.kind, row.size, row.reason = 'link', st.st_blocks * 512, Refusal('symbolic link')
            return row
        if not stat.S_ISDIR(st.st_mode):
            return None
        row.ident = st.st_dev, st.st_ino
        mounts = facts.mounts()
        if any(m == path or m.startswith(path + '/') for m in mounts.points):
            raise Unreadable('mount in or at folder')
        parent = rules._open_parent(path)
        try:
            row.visit(parent, name, st, top=True)
        finally:
            os.close(parent)
        row.kind = rules.tree_kind(path) or 'folder'
        if row.kind in ('clone', 'worktree'):
            found = GITHUB_URL.fullmatch(origin_url(path).strip())
            if found:
                row.project = found[1]
        if row.latest >= started or not os.path.samestat(st, os.lstat(path)):
            row.reason = Refusal('in use', 'changed during scan')
        if interrupted:
            row.reason = Refusal('half deleted')
        elif config.matches(name, root.keep) or config.must_keep_match(cfg.must_keep, path):
            row.reason = Refusal('must keep')
        elif config.matches(name, root.move):
            row.status, row.reason = 'move', Refusal('manual backup and restore verification required')
        else:
            row.reason = decide(cfg, facts, root, row)
    except (OSError, Unreadable, RecursionError) as ex:
        changed = isinstance(ex, OSError) and ex.errno in (errno.ENOENT, errno.ESTALE, errno.ENOTDIR, errno.ELOOP)
        row.status = 'keep'
        row.reason = Refusal('in use', 'changed during scan') if changed else Refusal('could not read', str(ex))
    return row


def listing(cfg, facts, root, say):
    from .engine import read_journal
    if not os.path.isabs(root.root) or os.path.realpath(root.root) != root.root:
        say('work root must be an absolute path without links')
        return 2
    # Let the guard and borrowing check see this root for this read only.
    view = copy.copy(cfg)
    view.clone_roots = [*cfg.clone_roots, root]
    try:
        interrupted = {entry['path'] for entry in read_journal(cfg)}
        names = sorted(os.listdir(root.root))
    except (OSError, Unreadable) as ex:
        say(f'could not list work folders: {ex}')
        return 1
    say(HEADER)
    failed = False
    for name in names:
        path = os.path.join(root.root, name)
        row = inspect(view, facts, root, path, path in interrupted)
        if row is not None:
            say(row.line())
            failed |= row.reason.code == 'could not read'
    return int(failed)
