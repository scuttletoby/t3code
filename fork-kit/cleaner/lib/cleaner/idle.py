"""The `idle` rule: the direct entries of some folders that nothing has changed in for days, such as the test
servers a project leaves beside its code, a CI runner's diagnostic logs or an updater's backups. Each folder entry of
the machine file (config.IDLE_FOLDER_SPEC) names its folders (`root`, * and ? within one path part), which of their
direct entries it looks at (`names`, never a hidden one), what such an entry must be a folder holding (`holds`,
within `depth` folders), how many days nothing in it may have changed (`days`) and how many of its newest entries
always stay (`keepNewest`).

A folder of the rule may be inside a git work tree (a project's test servers sit in its clone): an entry there goes
only when git has no file in it at all that is tracked, changed or not ignored, for that work tree and every other
one above it. A KEEP file in a folder above, or in the folder itself, keeps every entry, as for compress-cold
(guard.above_refusal). Every refusal of the guard holds for each entry (guard.examine). An entry that is or holds a
git clone, a worktree or a bare repository is never taken: a clone is the worktrees rule's, which asks git itself and
keeps a clone's ignored files that cannot be made again (worlds, local settings).

The newest that stay (`keepNewest`) are ranked by when each entry itself was made (`birth_time`: the birth time of
the entry, never what is in it): a copy keeps its source's file times (cp -a, rsync -a, tar x), and unchanged data
has the same file times in every copy, but the entry a copy makes is born when it is made, and chmod, chown, a
rename, a move out and back or a delete that stopped part-way never change that time. Where a birth time cannot be
read (a file system or kernel that does not keep one) the rule cannot tell which are the newest, so it keeps every
entry of that folder entry and says why. An entry born at the same time as the last one that stays stays too. A
folder with no file in it ranks below those with files (an emptied copy holds nothing to keep). An entry a delete
started on and did not end (the engine's journal, written before each delete, so it holds across a crash or a
restart) takes no place among them, and the engine keeps it as half deleted.

The engine checks each entry again just before its delete (`recheck`): that entry, the folders above it, and that the
newest which stay at the plan are still there as they were; not the whole folder again."""
import os, stat, subprocess

from . import guard
from .config import matches
from .facts import Unreadable, git, run_command
from .guard import Refusal

RULE = 'idle'
DAY = 86400
NEVER = ('.*',)         # a hidden entry is somebody's settings or a tool's own state, never an idle folder
UNREAD = float('-inf')  # the time of an entry that could not be read: it is never taken
FILES, NO_FILES, UNREAD_RANK = 2, 1, 0  # the ranking of the newest: by birth time, then a folder with no file, then unread
STAT = 'stat'          # GNU stat, from /usr/bin or /bin: its %W is the statx birth time, which os.stat lacks on Linux
STAT_SECONDS = 30


def folder_of(cfg, root, name):
    """The first folder entry of the machine file whose folders hold `root` and whose names take `name`; None when
    there is none. The disk report's class is the entries this takes."""
    if matches(name, NEVER):
        return None
    for folder in cfg.idle_folders:
        if root in folder.roots and matches(name, folder.names):
            return folder
    return None


def holding(path, names, depth):
    """True when the folder `path` has an entry that is not a folder named one of `names`, `depth` folders down at
    most (1: directly in it), never through a link. Raises OSError when a folder cannot be read."""
    level = [path]
    for _ in range(depth):
        below = []
        for here in level:
            with os.scandir(here) as it:
                for entry in it:
                    folder = entry.is_dir(follow_symlinks=False)
                    if not folder and entry.name in names:
                        return True
                    if folder:
                        below.append(entry.path)
        level = below
    return False


def matches_holds(path, folder, st):
    """Whether an entry meets the folder rule's optional marker requirement."""
    return not folder.holds or (stat.S_ISDIR(st.st_mode) and holding(path, folder.holds, folder.depth))


def has_file(path, st):
    """True when the entry `path` (its lstat `st`) is not a folder, or holds something that is not a folder (never
    through a link). Raises OSError when a folder in it cannot be read."""
    if not stat.S_ISDIR(st.st_mode):
        return True
    stack = [path]
    while stack:
        with os.scandir(stack.pop()) as it:
            for entry in it:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                else:
                    return True
    return False


def birth_time(path, st):
    """When the entry `path` (its lstat `st`) itself was made: its birth time, which a copy (it is made new), chmod,
    chown, a rename or a delete inside it never changes. None when it is not known: the file system or the kernel
    keeps none (stat says 0), stat is missing or fails, or `path` is no longer the entry of `st`."""
    born = getattr(st, 'st_birthtime', None)    # FreeBSD and macOS (and Windows); not Linux before Python 3.15
    if born:
        return born
    try:
        done = run_command([STAT, '-c', '%d %i %.9W', '--', path], capture_output=True, text=True,
                              env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'}, timeout=STAT_SECONDS,
                              stdin=subprocess.DEVNULL)
        dev, ino, born = done.stdout.split()
        if done.returncode != 0 or (int(dev), int(ino)) != (st.st_dev, st.st_ino):
            return None
        born = float(born)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return born if born > 0 else None


def in_progress(cfg):
    """The paths a delete started on and did not end (the engine's journal). Raises Unreadable."""
    from .engine import read_journal
    return frozenset(entry['path'] for entry in read_journal(cfg) if entry['kind'] != 'volume')


def started_in(path, started):
    """A path of `started` inside the entry `path` (not the entry itself); None when there is none."""
    return next((s for s in sorted(started) if s.startswith(path + '/')), None)


def candidates(cfg, root, names, started, now=None):
    """(taken, kept). `taken`: (path, folder entry, its own time, the newest that stay) of each entry of `root` the
    rule takes by its name and what it holds, less the `keepNewest` newest of each folder entry, ranked by
    `birth_time` (a folder with no file in it below one with files), and less any born at the same time as the last
    of those; the newest that stay are (path, (device, inode)) each, None for one that could not be read. When the
    birth time of an entry of a folder entry with `keepNewest` cannot be read, none of that folder entry's entries is
    taken: each that is `days` old at `now` (any, when None) is in `kept`. An entry in `started` (a delete started on it and did not end)
    takes no place among the newest and is not taken: the engine keeps it. One that could not be read is never taken
    and ranks below the others, so it never pushes another out of the newest. `kept`: (path, refusal) of those that
    could not be read, that hold a path in `started`, or whose newest could not be ranked."""
    found, kept = {}, []
    for name in names:
        folder = folder_of(cfg, root, name)
        if folder is None:
            continue
        path = os.path.join(root, name)
        if path in started:
            continue            # half deleted: the engine names it, and it holds no whole copy
        inside = started_in(path, started)
        if inside is not None:
            kept.append((path, Refusal('half deleted', f'{inside} in it: an earlier run stopped while deleting it')))
            continue
        try:
            st = os.lstat(path)
            if st.st_uid != os.getuid():
                kept.append((path, Refusal("not this user's", 'skipped')))
                continue
            if not matches_holds(path, folder, st):
                continue
            top, ident = guard.changed(st), (st.st_dev, st.st_ino)
            rank = None
            if folder.keep:
                born = birth_time(path, st)
                rank = None if born is None else (FILES if has_file(path, st) else NO_FILES, born)
        except FileNotFoundError:
            continue            # gone, or changing now: not taken this time
        except OSError as ex:
            kept.append((path, Refusal('could not read', f'{ex.filename or path}: {ex.strerror}')))
            top, ident, rank = UNREAD, None, (UNREAD_RANK, 0.0)
        found.setdefault(id(folder), (folder, []))[1].append((rank, name, path, top, ident))
    taken = []
    for folder, entries in found.values():
        if folder.keep and any(rank is None for rank, *_ in entries):
            unknown = next(path for rank, _, path, _, _ in entries if rank is None)
            kept += [(path, Refusal('could not read', f'the birth time of {unknown} (its file system or kernel keeps '
                                    f'none, or stat failed): which {folder.keep} are the newest is not known'))
                     for _, _, path, top, _ in entries
                     if top != UNREAD and (now is None or now - top >= folder.days * DAY)]
            continue
        entries.sort(key=lambda e: (e[0] or (0, 0.0), e[1]), reverse=True)
        cut = folder.keep
        while 0 < cut < len(entries) and entries[cut][0] == entries[cut - 1][0]:
            cut += 1            # born with the last that stays: which is newer is not known, so it stays too
        stay = tuple((path, ident) for _, _, path, _, ident in entries[:cut])
        taken += [(path, folder, top, stay) for _, _, path, top, _ in entries[cut:] if top != UNREAD]
    return sorted(taken, key=lambda t: t[0]), kept


def above(facts, root):
    """(refusal, work trees): a KEEP file in or above `root` keeps all of it; each folder in or above it that holds a
    git folder is a work tree whose files git must ignore before any of them goes (git_refusal)."""
    if '.git' in root.lower().split(os.sep):
        return Refusal('git folder', f'{root} is inside Git metadata'), ()
    try:
        mounts = facts.mounts()
    except Unreadable as ex:
        return Refusal('could not read', f'the mount list ({ex})'), ()
    gits = []
    refusal = guard.above_refusal(root, mounts, gits=gits)
    if refusal is not None:
        return refusal, ()
    try:
        found = guard.marker(root)
    except OSError as ex:
        return Refusal('could not read', f'{root}: {ex.strerror}'), ()
    if found is not None and found[0] == 'KEEP file':
        return Refusal('KEEP file', f'{found[1]} ({root})'), ()
    if found is not None:
        gits.append(root)
    # Only a checkout can use the worktree exception. The marker also finds bare repositories and separate Git dirs.
    for top in gits:
        dotgit = os.path.join(top, '.git')
        try:
            mode = os.lstat(dotgit).st_mode
        except FileNotFoundError:
            return Refusal('git folder', f'{root} is in or below the Git repository {top}'), ()
        except OSError as ex:
            return Refusal('could not read', f'{dotgit}: {ex.strerror}'), ()
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            return Refusal('git folder', f'{dotgit} must be a directory or a regular file to check what Git ignores'), ()
    return None, tuple(gits)


def git_refusal(path, gits):
    """None when no work tree in `gits` has a file in `path` that git tracks, has changed, or does not ignore."""
    for top in gits:
        if not path.startswith(top + '/'):
            return Refusal('git folder', f'{top}, above {path}, is not on its path (another mount shows it): what '
                                         'git holds there is not known')
        rel = os.path.relpath(path, top)
        try:
            # Empty results can mean Git looked at a different checkout (for example through core.worktree).
            checkout = git(top, 'rev-parse', '--is-inside-work-tree', '--show-toplevel')
            if checkout != f'true\n{os.path.realpath(top)}\n':
                return Refusal('git folder', f'Git does not use {top} as the root of the work tree for {path}')
            tracked = git(top, '--literal-pathspecs', 'ls-files', '-z', '--', rel)
            changed = git(top, '--literal-pathspecs', 'status', '--porcelain', '-z', '--untracked-files=all',
                          '--ignore-submodules=none', '--', rel)
        except Unreadable as ex:
            return Refusal('could not read', f'what git holds in {path} (the work tree {top}: {ex})')
        if tracked or changed:
            return Refusal('git folder', f'{top}, above {path}, tracks or has not ignored files in it: git needs '
                                         'its files as they are')
    return None


def judge(cfg, facts, path, folder, top, gits):
    """(why, look) for one entry the rule takes, after git and the guard; None when something in it changed in the
    last `days` days."""
    from .rules import days_text
    refusal = git_refusal(path, gits)
    if refusal is not None:
        return '', guard.Look(refusal)
    look = guard.examine(cfg, facts, path, 'path')
    if look.refusal is None and look.gits:
        shown = ', '.join('it' if where == path else os.path.relpath(where, path) for where in sorted(look.gits)[:3])
        look.refusal = Refusal('git folder', f'{shown}: a git clone, worktree or repository is the worktrees rule\'s, '
                                             'never this rule\'s (it would take the files git ignores in it)')
    age = facts.now - max(top, look.newest)     # a refusal stops the look early: then the entry's own time counts
    if age < folder.days * DAY:
        return None
    kept = f'; its {folder.keep} newest stay' if folder.keep else ''
    return f'not changed for {days_text(int((age + 1) // DAY))} ({folder.text}: {days_text(folder.days)}{kept})', look


def plan_idle(cfg, facts, plan, measure):
    from .rules import Item, Kept, _entries
    try:
        started = in_progress(cfg)
    except Unreadable as ex:
        plan.kept += [Kept(root, RULE, 'could not read', f'the journal of deletes in progress ({ex}): an entry may be '
                           'half deleted') for root in sorted(cfg.idle_roots)]
        return
    for root in sorted(cfg.idle_roots):
        names, problem = _entries(root)
        if problem:
            plan.kept.append(Kept(root, RULE, problem.code, problem.detail))
            continue
        taken, kept = candidates(cfg, root, names or (), started, facts.now)
        for path, refusal in kept:
            plan.kept.append(Kept(path, RULE, refusal.code, refusal.detail))
        taken = [t for t in taken if facts.now - t[2] >= t[1].days * DAY]
        if not taken:
            continue
        refusal, gits = above(facts, root)
        if refusal is not None:
            plan.kept.append(Kept(root, RULE, refusal.code, refusal.detail, guard.measure(root) if measure else None))
            continue
        for path, folder, top, stay in taken:
            answer = judge(cfg, facts, path, folder, top, gits)
            if answer is None:
                continue
            why, look = answer
            if look.refusal is not None:
                plan.kept.append(Kept(path, RULE, look.refusal.code, look.refusal.detail,
                                      guard.measure(path) if measure else None))
            else:
                item = Item('path', path, RULE, why, look.size, look)
                item.stay = stay        # the newest that stay, as the plan ranked them: the last check needs them
                plan.items.append(item)


GONE = Refusal('not a candidate', 'it changed, or the rule no longer takes it')


def recheck(cfg, facts, item):
    """One entry read again just before its delete, and not the rest of its folder: its name, what it holds, its
    time, that no delete is in progress on it, that the newest which stay at the plan (`item.stay`) are still there
    as they were and none is half deleted, the folders above it, git and the guard. None when it may still go."""
    root, name = os.path.split(item.path)
    folder = folder_of(cfg, root, name) if root in cfg.idle_roots else None
    if folder is None:
        return Refusal('not a candidate', 'not in a folder of the idle rule in the machine file')
    stay = getattr(item, 'stay', None)
    if stay is None or len(stay) < folder.keep:
        return Refusal('not a candidate', f'the plan did not rank it among {folder.keep} newest that stay')
    try:
        started = in_progress(cfg)
    except Unreadable as ex:
        return Refusal('could not read', f'the journal of deletes in progress ({ex})')
    inside = item.path if item.path in started else started_in(item.path, started)
    if inside is not None:
        return Refusal('half deleted', f'{inside}: an earlier delete stopped part-way')
    for path, ident in stay:
        try:
            st = os.lstat(path)
        except OSError:
            st = None
        if path in started or st is None or (ident is not None and (st.st_dev, st.st_ino) != ident):
            return Refusal('not a candidate', f'{path}, one of the {folder.keep} newest that stay, is gone, changed '
                                              'or half deleted: the next plan ranks them again')
    try:
        st = os.lstat(item.path)
        if not matches_holds(item.path, folder, st):
            return GONE
        top = guard.changed(st)
    except FileNotFoundError:
        return GONE
    except OSError as ex:
        return Refusal('could not read', f'{ex.filename or item.path}: {ex.strerror}')
    if facts.now - top < folder.days * DAY:
        return GONE
    refusal, gits = above(facts, root)
    if refusal is not None:
        return refusal
    answer = judge(cfg, facts, item.path, folder, top, gits)
    if answer is None:
        return GONE
    item.look = answer[1]
    return answer[1].refusal
