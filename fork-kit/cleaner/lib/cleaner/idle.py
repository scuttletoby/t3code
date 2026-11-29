"""The `idle` rule: the direct entries of some folders that nothing has changed in for days, such as the test
servers a project leaves beside its code, a CI runner's diagnostic logs or an updater's backups. Each folder entry of
the machine file (config.IDLE_FOLDER_SPEC) names its folders (`root`, * and ? within one path part), which of their
direct entries it looks at (`names`, never a hidden one), what such an entry must be a folder holding (`holds`,
within `depth` folders), how many days nothing in it may have changed (`days`) and how many of its newest entries
always stay (`keepNewest`).

A folder of the rule may be inside a git work tree (a project's test servers sit in its clone): an entry there goes
only when git has no file in it at all that is tracked, changed or not ignored, for that work tree and every other
one above it. A KEEP file in a folder above, or in the folder itself, keeps every entry, as for compress-cold
(guard.above_refusal). Every refusal of the guard holds for each entry (guard.examine), and the engine reads all of
it again just before the delete (`recheck`)."""
import os, stat

from . import guard
from .config import matches
from .facts import Unreadable, git
from .guard import Refusal

RULE = 'idle'
DAY = 86400
NEVER = ('.*',)         # a hidden entry is somebody's settings or a tool's own state, never an idle folder
UNREAD = float('-inf')  # the time of an entry that could not be read: it never pushes another out of the newest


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


def candidates(cfg, root, names):
    """(taken, unread). `taken`: (path, folder entry, its own time) of each entry of `root` the rule takes by its
    name and what it holds, less the `keepNewest` newest of each folder entry (by the entry's own time; one that
    could not be read is never taken and counts as the oldest, so the newest it might be keeps every other one that
    is newer). `unread`: (path, refusal) of those that could not be read."""
    found, unread = {}, []
    for name in names:
        folder = folder_of(cfg, root, name)
        if folder is None:
            continue
        path = os.path.join(root, name)
        try:
            st = os.lstat(path)
            if folder.holds and not (stat.S_ISDIR(st.st_mode) and holding(path, folder.holds, folder.depth)):
                continue
            top = guard.changed(st)
        except FileNotFoundError:
            continue            # gone, or changing now: not taken this time
        except OSError as ex:
            unread.append((path, Refusal('could not read', f'{ex.filename or path}: {ex.strerror}')))
            top = UNREAD
        found.setdefault(id(folder), (folder, []))[1].append((top, name, path))
    taken = []
    for folder, entries in found.values():
        entries.sort(reverse=True)
        taken += [(path, folder, top) for top, _, path in entries[folder.keep:] if top != UNREAD]
    return sorted(taken, key=lambda t: t[0]), unread


def above(facts, root):
    """(refusal, work trees): a KEEP file in or above `root` keeps all of it; each folder in or above it that holds a
    git folder is a work tree whose files git must ignore before any of them goes (git_refusal)."""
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
    return None, tuple(gits)


def git_refusal(path, gits):
    """None when no work tree in `gits` has a file in `path` that git tracks, has changed, or does not ignore."""
    for top in gits:
        if not path.startswith(top + '/'):
            return Refusal('git folder', f'{top}, above {path}, is not on its path (another mount shows it): what '
                                         'git holds there is not known')
        rel = os.path.relpath(path, top)
        try:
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
    age = facts.now - max(top, look.newest)     # a refusal stops the look early: then the entry's own time counts
    if age < folder.days * DAY:
        return None
    kept = f'; its {folder.keep} newest stay' if folder.keep else ''
    return f'not changed for {days_text(int((age + 1) // DAY))} ({folder.text}: {days_text(folder.days)}{kept})', look


def plan_idle(cfg, facts, plan, measure):
    from .rules import Item, Kept, _entries
    for root in sorted(cfg.idle_roots):
        names, problem = _entries(root)
        if problem:
            plan.kept.append(Kept(root, RULE, problem.code, problem.detail))
            continue
        taken, unread = candidates(cfg, root, names or ())
        for path, refusal in unread:
            plan.kept.append(Kept(path, RULE, refusal.code, refusal.detail))
        taken = [(path, folder, top) for path, folder, top in taken if facts.now - top >= folder.days * DAY]
        if not taken:
            continue
        refusal, gits = above(facts, root)
        if refusal is not None:
            plan.kept.append(Kept(root, RULE, refusal.code, refusal.detail, guard.measure(root) if measure else None))
            continue
        for path, folder, top in taken:
            answer = judge(cfg, facts, path, folder, top, gits)
            if answer is None:
                continue
            why, look = answer
            if look.refusal is not None:
                plan.kept.append(Kept(path, RULE, look.refusal.code, look.refusal.detail,
                                      guard.measure(path) if measure else None))
            else:
                plan.items.append(Item('path', path, RULE, why, look.size, look))


def recheck(cfg, facts, item):
    """Everything about one entry read again, the newest of its folder too: None when it may still go."""
    from .rules import _entries
    root = os.path.dirname(item.path)
    if root not in cfg.idle_roots:
        return Refusal('not a candidate', 'not in a folder of the idle rule in the machine file')
    names, problem = _entries(root)
    if problem:
        return problem
    taken, unread = candidates(cfg, root, names or ())
    for path, refusal in unread:
        if path == item.path:
            return refusal
    found = [(folder, top) for path, folder, top in taken if path == item.path]
    if not found or facts.now - found[0][1] < found[0][0].days * DAY:
        return Refusal('not a candidate', 'it changed, or the rule no longer takes it')
    refusal, gits = above(facts, root)
    if refusal is not None:
        return refusal
    answer = judge(cfg, facts, item.path, found[0][0], found[0][1], gits)
    if answer is None:
        return Refusal('not a candidate', 'it changed, or the rule no longer takes it')
    item.look = answer[1]
    return answer[1].refusal
