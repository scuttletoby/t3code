"""The rules: `worktrees`, `clones`, `docker`, `tmp` and `agent-scratch` here, `compress-cold`, `dedupe`, `idle` and
`pack-backups` in their own modules. A rule only names what it wants gone and why; whether a path
may go at all is the guard's answer (guard.py), and every rule asks it.

`plan` reads and decides, and changes nothing. `recheck` reads everything about one item again, just before its
delete. `delete` is the only code in the kit that removes anything.
"""
import bisect, calendar, errno, fnmatch, hashlib, heapq, json, os, re, shutil, stat, sys, tempfile, time

import branch_work  # fork-kit/common, on the path beside machine_file
from checkout_files import GENERATED_HOOKS, made_again

from . import checkpoints, compress, dedupe, guard, idle, pack
from .config import REGENERABLE, matches, must_keep_match
from .facts import (DELETED, GITHUB_URL, OID, Unreadable, Untouched, default_branch, elsewhere, git, git_code, local_branches,
                    local_tags, lonely, merged_seconds, origin_url, orphaned_worktree, reflog, remote_refs, remote_urls,
                    remove_branch, remove_volume, remove_worktree, symbolic_refs, unconfirmed, worktree_list)
from .guard import Refusal

DAY = 86400
# Names in the temp folder no pattern can take: hidden entries (sockets of the desktop), what the system or a
# login session owns, and agent scratch folders (the agent-scratch rule's, never the tmp rule's).
TMP_NEVER = ('.*', 'claude-*', 'tmux-*', 'ssh-*', 'systemd-private-*', 'snap-private-tmp', 'snap.*', 'lost+found')
ANONYMOUS = re.compile(r'^[0-9a-f]{64}$')       # the name Docker gives a volume nobody named
# A URL as git uses it for a fetch that is GitHub's: its own host exactly (no gist., no ssh., no port), https or
# ssh (no remote helper such as persistent-https://, no plain http), and a path that is only <owner>/<name>.
GITHUB_USED = re.compile(r'^(?:(?:https|ssh)://(?:[^@/?#]*@)?github\.com/|(?:[^@/:]*@)?github\.com:)'
                         r'([^/?#:]+/[^/?#:]+?)(?:\.git)?/?$', re.IGNORECASE)
# The test hook: a URL root that stands for https://github.com/ (the test fixture's `github.invalid` stand-in). None
# outside the tests: nothing a user configures sets it.
TEST_GITHUB_ROOT = None
# In a worktree's own git folder: files the commands of somebody working in it write (`fetch` writes FETCH_HEAD).
USE_MARKS = ('HEAD', 'index', 'ORIG_HEAD', 'FETCH_HEAD', 'COMMIT_EDITMSG')
REFLOG_LINE = re.compile(rb'(?:[0-9a-f]{40}|[0-9a-f]{64}) (?:[0-9a-f]{40}|[0-9a-f]{64}) [^<>\n]*<[^<>\n]*> (\d+) [+-]\d{4}(?:\t[^\n]*)?')
# In a worktree's own git folder: an operation somebody started and did not finish.
MARKS = ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'BISECT_LOG', 'rebase-merge', 'rebase-apply', 'index.lock')


class Item:
    """One thing a rule wants gone. `kind` is path, worktree, clone or volume; for a volume `path` is its name."""

    def __init__(self, kind, path, rule, why, size, look=None, branch=None, oid=None):
        self.kind, self.path, self.rule, self.why, self.size = kind, path, rule, why, size
        self.done = None        # after a run: deleted, refused or failed
        self.look = look        # the guard's look at the last check: the delete removes only what it saw
        self.branch, self.oid = branch, oid     # kind 'branch': `path` is its clone, `oid` the commit last judged

    @property
    def label(self):
        if self.kind == 'branch':
            return branch_label(self.path, self.branch)
        return f'docker volume {self.path}' if self.kind == 'volume' else self.path


class Kept:
    """One thing a rule looked at and keeps, and why."""

    def __init__(self, path, rule, code, detail, size=None):
        self.path, self.rule, self.code, self.detail, self.size = path, rule, code, detail, size


class Plan:
    def __init__(self, progress=None):
        self.progress = progress
        self.items, self.kept = [], []
        self.notes = []         # lines the plan and the run print before the items
        self.temp_deadline = None  # only a bounded hourly temp pass
        self.after = []         # called after a real run; each returns a problem line or None
        self.skip = frozenset()  # paths the journal names half deleted: the tmp rule judges none (the engine keeps)

    def checkout(self, result):
        (self.kept if isinstance(result, Kept) else self.items).append(result)
        if self.progress and result.path not in self.skip:
            self.progress(result)


def human(n):
    if n is None:
        return 'size not known'
    if n < 1024:
        return f'{n} B'
    for unit in ('KB', 'MB', 'GB'):
        n /= 1024
        if n < 1024:
            break
    return f'{n:.1f} {unit}'


def files_text(n):
    return f'{n} file' if n == 1 else f'{n} files'


def days_text(n):
    return f'{n} day' if n == 1 else f'{n} days'


def _entries(root, shared=False):
    """The names directly in a rule's folder. (None, None): the folder is not there, and so there is nothing to do."""
    if not shared and guard.foreign(root):
        return None, Refusal("not this user's", 'skipped')
    try:
        return sorted(os.listdir(root)), None
    except (FileNotFoundError, NotADirectoryError):
        return None, None
    except OSError as ex:
        return None, Refusal('could not read', f'{root}: {ex.strerror}')


# --- tmp ----------------------------------------------------------------------------------------------------------
def tmp_match(cfg, name):
    """(pattern, days, enforced, folders) of the first pattern, then test prefix, that takes an entry of the temp
    folder called `name`; None when none matches or none may take it. `folders`: a test prefix's match, which takes
    folders only (#1604). The disk report's temp class is the entries this takes."""
    if matches(name, TMP_NEVER):
        return None
    match = None
    for pattern, days in cfg.tmp_patterns:
        if fnmatch.fnmatchcase(name, pattern):
            match = (pattern, days, True, False)
            break
    for pattern, days in () if match else cfg.tmp_tests:
        if fnmatch.fnmatchcase(name, pattern):
            match = (pattern, days, cfg.tmp_tests_enforce, True)
            break
    return match


def tmp_answer(cfg, facts, path):
    """(why, look, enforced) for one entry of the temp folder, or None when the rule does not take it: no pattern
    matches its name, or it changed too recently. Not enforced: a test prefix's, only reported (tmp.tests.enforce)."""
    match = tmp_match(cfg, os.path.basename(path))
    if match is None:
        return None
    pattern, days, enforced, folders = match
    try:
        top = guard.changed(os.lstat(path))
    except FileNotFoundError:
        return None
    except OSError as ex:  # tmp entry
        return '', guard.Look(Refusal('could not read', f'{path}: {ex.strerror}')), enforced
    look = guard.examine(cfg, facts, path, 'path', orphans=True, folders=folders)
    age = facts.now - max(top, look.newest)       # a refusal stops the look early: then the entry's own time counts
    if age < days * DAY:
        return None
    why = f'not changed for {days_text(int((age + 1) // DAY))} ({pattern}: {days_text(days)})'
    for where, gone in look.orphans[:1]:
        why += f'; orphaned worktree{"" if where == "." else " " + where}: its git folder {gone} is gone, so it holds no commit'
    return why, look, enforced


def _old_tmp_entries(cfg, facts, names, skip=(), start=None):
    """(deletable, key, path) of the entries a pattern takes whose own time is old enough (the newest change inside
    is judged later), in the order they are judged (#1604): those that can be deleted this run first (a pattern's, or
    a test prefix's once tmp.tests.enforce is on), then this user's own, then the oldest. `skip`: paths the journal
    names half deleted, never judged. `start`: the key of the last deletable entry an earlier run judged; the
    deletable entries after it come first, then those before it, so the queue goes round."""
    old = []
    for name in names:
        match = tmp_match(cfg, name)
        if match is None:
            continue
        path = os.path.join(cfg.tmp_root, name)
        if path in skip:
            continue
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError:                                 # tmp_answer says why
            old.append((not match[2], True, 0.0, path))
            continue
        top = guard.changed(st)
        if facts.now - top >= match[1] * DAY:
            later = stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid() or match[3] and not stat.S_ISDIR(st.st_mode)
            old.append((not match[2], later, top, path))
    old.sort()
    if start is not None:
        deletable = sum(1 for key in old if not key[0])
        first = min(bisect.bisect_right(old, start), deletable)
        old = old[first:deletable] + old[:first] + old[deletable:]
    return [(not key[0], key, key[3]) for key in old]


def _tmp_start(cfg):
    """The key the last run that left deletable entries for later stopped at (cfg.tmp_start_file), or None. It only
    picks where the queue starts; a file that is missing or not the cleaner's own means the start."""
    try:
        key = json.loads(dedupe._read_own_file(cfg.tmp_start_file) or 'null')
    except ValueError:
        return None
    if (isinstance(key, list) and len(key) == 4 and key[0] is False and isinstance(key[1], bool)
            and isinstance(key[2], (int, float)) and not isinstance(key[2], bool) and isinstance(key[3], str)):
        return tuple(key)
    return None


def _save_tmp_start(cfg, key):
    """After a real run: writes `key` (a new file put in place), or removes the file when `key` is None. Returns a
    problem line or None."""
    try:
        if key is None:
            try:
                os.unlink(cfg.tmp_start_file)
            except FileNotFoundError:
                pass
            return None
        fd, new = tempfile.mkstemp(dir=os.path.dirname(cfg.tmp_start_file), prefix='cleaner.tmp-start.')
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(list(key), f)
            os.replace(new, cfg.tmp_start_file)
        except BaseException:
            try:
                os.unlink(new)
            except OSError:
                pass
            raise
    except OSError as ex:
        return (f'tmp: where the next run goes on could not be written ({cfg.tmp_start_file}: {ex.strerror}): '
                'it starts at the oldest')
    return None


def _tmp_next_start(judged, start, after):
    """Where the next run's queue starts (a key, or None for the oldest): `after` (the last deletable entry judged,
    when more waited than tmp.maxEntries), unless a delete was left by the time budget: then just before the first
    one left in judged order (the key judged before it, or this run's own `start` when it was the first), so the
    entries this run judged but did not delete come first next time."""
    for at, (key, item) in enumerate(judged):
        if item is not None and item.done == 'left':
            return judged[at - 1][0] if at else start
    return after


def plan_tmp(cfg, facts, plan, measure):
    """Each plan or run judges at most tmp.maxEntries deletes, tmp.maxEntries deletable entries that do not go
    (kept, changed inside, gone) and tmp.maxEntries report-only entries (#1604), so it reads at most three times
    tmp.maxEntries trees. A kept entry takes no delete slot, and a run that leaves deletable entries for later notes
    the last one it judged: the next run goes on after it, so entries kept on every run never stop the rule.
    Report-only entries come last and never take a delete slot. Entries the journal names half deleted (plan.skip)
    are not judged: the engine keeps them. A delete a run's time budget left (engine.Budget: done 'left') was not
    done: the next run starts at the first such entry, not after it (_tmp_next_start)."""
    if not cfg.tmp_patterns and not cfg.tmp_tests:
        return
    names, problem = _entries(cfg.tmp_root, shared=True)
    if problem:
        plan.kept.append(Kept(cfg.tmp_root, 'tmp', problem.code, problem.detail))
    cap = cfg.tmp_max_entries if plan.temp_deadline is None else min(cfg.tmp_max_entries, TEMP_BATCH)
    kept, items = [], []
    taken = {True: 0, False: 0}                         # deletes, report-only entries
    held = 0                                            # deletable entries judged that do not go
    left = {True: 0, False: 0}
    last = None                                         # the key of the last deletable entry judged
    start = _tmp_start(cfg)
    judged = []                                         # (key, its item or None), deletable entries in judged order
    for deletable, key, path in _old_tmp_entries(cfg, facts, names or (), plan.skip, start):
        if plan.temp_deadline is not None and time.monotonic() >= plan.temp_deadline:
            left[deletable] += 1
            plan.notes.append('tmp: planning budget reached, more entries for the next start')
            break
        if taken[deletable] >= cap or deletable and held >= cap:
            left[deletable] += 1
            continue
        if deletable:
            last = key
            judged.append((key, None))
        else:
            taken[False] += 1                           # charged before the read: kept, changed inside or gone
        answer = tmp_answer(cfg, facts, path)
        if answer is None or answer[1].refusal is not None:
            held += deletable
            if answer is not None:
                look = answer[1]
                size = guard.measure(path) if measure and look.refusal.code != 'another owner' else None
                kept.append(Kept(path, 'tmp', look.refusal.code, look.refusal.detail, size))
            continue
        why, look, enforced = answer
        if not enforced:
            kept.append(Kept(path, 'tmp', 'report only', f'{why}; it goes once tmp.tests.enforce is on', look.size))
        else:
            taken[True] += 1
            items.append(Item('path', path, 'tmp', why, look.size, look))
            judged[-1] = (key, items[-1])
    plan.kept += sorted(kept, key=lambda k: k.path)
    plan.items += sorted(items, key=lambda i: i.path)
    plan.after.append(lambda: _save_tmp_start(cfg, _tmp_next_start(judged, start, last if left[True] else None)))
    waiting = [f'{n} more {what} than tmp.maxEntries ({cap})'
               for n, what in ((left[True], 'old entries' if left[True] > 1 else 'old entry'),
                               (left[False], 'report-only entries' if left[False] > 1 else 'report-only entry')) if n]
    if waiting:
        plan.kept.append(Kept(cfg.tmp_root, 'tmp', 'left for a later run',
                              '; '.join(waiting) + "; deletable entries first, this user's oldest first"))


# --- agent-scratch ------------------------------------------------------------------------------------------------
# The scratch folder of one agent session is `<root>/<project>/<session id>` (Claude Code: /tmp/claude-<uid>/<the
# project folder, as a name>/<the session's uuid>). Only folders named like a session id are looked at.
SESSION_NAME = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
SCRATCH = 'agent-scratch'
MANIFEST = 'manifest.json'
NO_FOLLOW = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class KeepFirstError(Exception):
    """The copy into the archive could not be made or verified: the session folder stays."""


def _stamp(seconds):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))


def _seconds(stamp):
    try:
        return float(calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ')))
    except (TypeError, ValueError, OverflowError):
        return None


class Found:
    """What keep first finds in a session folder. `keep`: (name, size, source) of each file it copies (`source`:
    the parts of the path it is read from, inside the session folder; for an output that is a link, where the link
    leads). `held`: (name, size) of each report over maxFileBytes, which keeps the session whole (it is not copied,
    and nothing may be deleted before it is). `listed`: (name, size, source) of each command output over
    maxFileBytes: not copied, and named in the manifest with its sha256. `out`: (name, link text) of each output
    that is a link out of the session folder (to a sub-agent's transcript, which stays): never followed."""

    def __init__(self):
        self.keep, self.held, self.listed, self.out = [], [], [], []


def _matching(path, pattern, look):
    """(entry path, relative parts, lstat) of each entry the pattern names in the session folder: folders on the
    way are real folders the last check walked, never a link, never a git folder or a clone."""
    bases = [(path, ())]
    for depth, glob in enumerate(pattern):
        last = depth == len(pattern) - 1
        nxt = []
        for base, rel in bases:
            try:
                with os.scandir(base) as it:
                    entries = list(it)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as ex:
                raise Unreadable(f'{base}: {ex.strerror}') from None
            for entry in entries:
                if entry.name == '.git' or not fnmatch.fnmatchcase(entry.name, glob):
                    continue
                st = entry.stat(follow_symlinks=False)
                if st.st_ino not in look.seen:
                    continue
                if last:
                    nxt.append((entry.path, rel + (entry.name,), st))
                elif stat.S_ISDIR(st.st_mode) and not os.path.lexists(os.path.join(entry.path, '.git')):
                    nxt.append((entry.path, rel + (entry.name,)))
        bases = nxt
    return sorted(bases, key=lambda b: b[1])


def _inside(path, entry_path, look):
    """For an output that is a link: (parts, lstat) of the regular file it leads to when that is in the session
    folder and the last check walked it; None when it leads out (or to anything else)."""
    if os.path.realpath(path) != path:
        return None
    target = os.path.realpath(entry_path)
    if not target.startswith(path + '/'):
        return None
    try:
        st = os.lstat(target)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_ino not in look.seen:
        return None
    return tuple(target[len(path) + 1:].split('/')), st


def keep_first_files(cfg, path, look):
    """What keep first copies, holds or names in a session folder (Found). The machine file's report patterns:
    regular files only, never through a link, never inside a git folder; a report over maxFileBytes holds the
    session. Its output patterns: the same, and a link is resolved only to a regular file inside the session
    folder; an output over maxFileBytes is named, not copied."""
    found, names = Found(), set()
    for outputs, patterns in ((False, cfg.keep_patterns), (True, cfg.keep_outputs)):
        for pattern in patterns:
            for entry_path, rel, st in _matching(path, pattern, look):
                name = '/'.join(rel)
                if name in names:
                    continue
                source = rel
                if outputs and stat.S_ISLNK(st.st_mode):
                    resolved = _inside(path, entry_path, look)
                    if resolved is None:
                        try:
                            found.out.append((name, os.readlink(entry_path)))
                        except OSError:
                            found.out.append((name, '?'))
                        names.add(name)
                        continue
                    source, st = resolved
                if not stat.S_ISREG(st.st_mode):
                    continue
                names.add(name)
                if st.st_size <= cfg.keep_max_file:
                    found.keep.append((name, st.st_size, source))
                elif outputs:
                    found.listed.append((name, st.st_size, source))
                else:
                    found.held.append((name, st.st_size))
    found.keep.sort()
    return found


def _open_session(item):
    """A descriptor of the session folder, opened one name at a time from /, never through a link, and only when
    it is still the folder the last check judged."""
    try:
        parent = _open_parent(item.path)
        try:
            top = os.open(os.path.basename(item.path), DIR_FLAGS, dir_fd=parent)
        finally:
            os.close(parent)
    except OSError as ex:
        raise KeepFirstError(f'{item.path}: {ex.strerror}') from None
    st = os.fstat(top)
    if item.look is None or item.look.ident != (st.st_dev, st.st_ino):
        os.close(top)
        raise KeepFirstError(f'{item.path} is not what the last check saw')
    return top


def _open_in(top, parts, look):
    """A descriptor of the file `parts` in the open session folder: every folder on the way entered by descriptor
    and never through a link, the file opened without following a link, and only a regular file the last check
    walked (its inode)."""
    fd = top
    try:
        for part in parts[:-1]:
            new = os.open(part, DIR_FLAGS, dir_fd=fd)
            if fd != top:
                os.close(fd)
            fd = new
        out = os.open(parts[-1], NO_FOLLOW, dir_fd=fd)
    except OSError as ex:
        raise KeepFirstError(f'{"/".join(parts)}: {ex.strerror}') from None
    finally:
        if fd != top:
            os.close(fd)
    st = os.fstat(out)
    if not stat.S_ISREG(st.st_mode) or st.st_ino not in look.seen:
        os.close(out)
        raise KeepFirstError(f'{"/".join(parts)}: not the regular file the last check saw')
    return out


def _read_fd(fd, sha=None):
    """The whole file (or, with `sha`, only its size, the content fed to `sha`); closes the descriptor."""
    try:
        chunks, size = [], 0
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                return size if sha is not None else b''.join(chunks)
            size += len(chunk)
            if sha is None:
                chunks.append(chunk)
            else:
                sha.update(chunk)
    finally:
        os.close(fd)


def _read_whole(path):
    return _read_fd(os.open(path, NO_FOLLOW))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read_manifest(folder):
    """The manifest of an archived copy as ({path: sha256} of the copied files, {path: sha256} of the files only
    named); None when there is none or it cannot be used."""
    try:
        manifest = json.loads(_read_whole(os.path.join(folder, MANIFEST)))
        return ({f['path']: f['sha256'] for f in manifest['files']},
                {f['path']: f['sha256'] for f in manifest.get('notCopied', [])})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _verified(folder, wanted, named=None):
    """True when the archived copy in `folder` (a real folder, never a link) holds every (path, sha256) of
    `wanted`, each file read back, and names every (path, sha256) of `named`."""
    try:
        if not stat.S_ISDIR(os.lstat(folder).st_mode):
            return False
    except OSError:
        return False
    have = _read_manifest(folder)
    if have is None or any(have[0].get(name) != sha for name, sha in wanted.items()):
        return False
    if any(have[1].get(name) != sha for name, sha in (named or {}).items()):
        return False
    try:
        return all(_sha(_read_whole(os.path.join(folder, *name.split('/')))) == sha for name, sha in wanted.items())
    except OSError:
        return False


def _sync_folder(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _own_folder(path, top):
    """Makes the folder `path` and every missing folder above it (mode 0700), each synced into its parent, so a
    copy in it outlives a power cut. Every folder from `top` (the archive) down to `path` must then be a real folder
    of this user: the copy is never written through a link."""
    missing, here = [], path
    while not os.path.lexists(here):
        missing.append(here)
        here = os.path.dirname(here)
    for folder in reversed(missing):
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass
        _sync_folder(os.path.dirname(folder))
    here = path
    while True:
        st = os.lstat(here)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise KeepFirstError(f'{here}: a link, not a folder, or not this user\'s: no copy is written there')
        if here == top:
            return
        here = os.path.dirname(here)


def keep_first(cfg, item):
    """Copies the files worth keeping (keep_first_files) of a session folder into the archive, verifies the copy
    and returns what it says about it; None when there is nothing to keep. Raises KeepFirstError when the copy
    cannot be made or read back, or a report is too large to copy: the folder then stays. Runs again safely: a copy
    already in the archive that holds the same files with the same sha256 is used as it is; a half-written copy
    (`.<session>.partial`, the cleaner's own) is thrown away and made again; a different older copy stays, and the
    new one gets the next free name."""
    try:
        found = keep_first_files(cfg, item.path, item.look)
    except Unreadable as ex:
        raise KeepFirstError(str(ex)) from None
    if found.held:
        raise KeepFirstError(f'{found.held[0][0]}: larger than maxFileBytes: the session stays')
    if ([(name, size) for name, size, _ in found.keep] != list(item.look.keep_first) or
            [(name, size) for name, size, _ in found.listed] != list(item.look.keep_named)):
        raise KeepFirstError('what is worth keeping is not what the last check saw: the session stays')
    if not found.keep and not found.listed:
        return None
    project, session = item.path.split('/')[-2:]
    data, named, sizes = {}, {}, {}
    top = _open_session(item)
    try:
        for name, _, source in found.keep:
            data[name] = _read_fd(_open_in(top, source, item.look))
        for name, _, source in found.listed:
            sha = hashlib.sha256()
            sizes[name] = _read_fd(_open_in(top, source, item.look), sha)
            named[name] = sha.hexdigest()
    except OSError as ex:
        raise KeepFirstError(f'{ex.filename or item.path}: {ex.strerror}') from None
    finally:
        os.close(top)
    wanted = {name: _sha(body) for name, body in data.items()}
    total = sum(len(body) for body in data.values())
    folder = os.path.join(cfg.keep_archive, project)
    final = os.path.join(folder, session)
    told = f'{files_text(len(data))} ({human(total)})' + (f', {len(named)} larger named only' if named else '')
    try:
        _own_folder(folder, cfg.keep_archive)
        versions = [final] + [f'{final}.{n}' for n in range(2, 100)]
        for version in versions:
            if not os.path.lexists(version):
                break
            if _verified(version, wanted, named):
                return f'{told} already in {version} (verified)'
        else:
            raise KeepFirstError(f'{final}: 99 different copies are there already')
        partial = os.path.join(folder, f'.{session}.partial')
        if os.path.lexists(partial):
            _remove_own(partial)
        os.mkdir(partial, 0o700)
        for name, body in data.items():
            target = os.path.join(partial, *name.split('/'))
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                os.write(fd, body)
                os.fsync(fd)
            finally:
                os.close(fd)
        manifest = {'version': 1, 'rule': SCRATCH, 'source': item.path, 'project': project, 'session': session,
                    'keptAt': _stamp(time.time()),
                    'files': [{'path': name, 'bytes': len(data[name]), 'sha256': wanted[name]} for name in sorted(data)],
                    'notCopied': [{'path': name, 'bytes': sizes[name], 'sha256': named[name],
                                   'why': f'larger than maxFileBytes ({cfg.keep_max_file})'} for name in sorted(named)],
                    'linksOut': [{'path': name, 'to': to, 'why': 'a link out of the session folder: not followed'}
                                 for name, to in found.out]}
        fd = os.open(os.path.join(partial, MANIFEST), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (json.dumps(manifest, indent=1) + '\n').encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        for here, _, _ in os.walk(partial):
            _sync_folder(here)
        if not _verified(partial, wanted, named):
            raise KeepFirstError(f'{partial}: the copy does not read back the same')
        os.rename(partial, version)
        _sync_folder(folder)
    except OSError as ex:
        raise KeepFirstError(f'{ex.filename or folder}: {ex.strerror}') from None
    if not _verified(version, wanted, named):
        raise KeepFirstError(f'{version}: the copy does not read back the same')
    return f'{told} in {version} (verified)'


def _remove_own(partial):
    """Removes a half-written copy of the cleaner's own from the archive, never through a link: a link or a file at
    its name is unlinked as itself (whatever it leads to stays), and a folder is removed by descriptors, which
    refuse a link at the top and never follow one below (shutil.rmtree's fd-based walk)."""
    if not shutil.rmtree.avoids_symlink_attacks:
        raise KeepFirstError(f'{partial}: this system cannot remove a folder without following links')
    st = os.lstat(partial)
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(partial)
        return
    shutil.rmtree(partial)


# Processes of the user that hide their open files and environment on purpose (not dumpable, so only root may
# read them) and hold no agent session: a login session's helpers and the key agents. The name excuses only what
# cannot be read: what can be read of such a process (its command line, its sockets) still keeps a session. Any
# other hidden process of the user is judged by its nearest readable ancestor (_judged_by); one with none keeps
# every session (HIDDEN). Compared with /proc/<pid>/comm.
HIDDEN_OK = ('systemd', '(sd-pam)', 'gpg-agent', 'ssh-agent', 'scdaemon', 'keyboxd', 'gnome-keyring-d')
# A hidden `ssh` that is the main process of a system service root installed, with User= this user (Proc.system_service,
# facts.SERVICE_TUNNELS) is that service's tunnel, like a root daemon's helper: it hides itself and runs no agent.
# Only that case: a hidden process of the user in any other system service (cron, atd, vsftpd, smbd, an agent runner
# with User=) may be an agent's and is judged as above.
# OpenSSH's session process and Tailscale's shell launcher can hide their files after dropping privileges.
# Tailscale can also serve SFTP inside the same helper, so _root_helper checks its arguments. The shell and
# its children are judged separately. Other root services' workers (vsftpd, smbd) stay unknown (HIDDEN).
ROOT_HELPERS = ('sshd', 'sshd-session', 'tailscaled')
# The code of what stays only because a process of the user hides what it works in. Such a process is often gone a
# moment later (a crash handler), so the path waits for a later run and the run is no failure, until the same path
# has waited on engine.HIDDEN_DAYS daily runs in a row. Who the process is changes nothing: the path always stays.
HIDDEN = 'hidden process'
# The user's service manager (systemd --user): where an ancestor walk stops, as at pid 1. A hidden process started
# by it, or by pid 1, has no agent above it to be judged by.
USER_MANAGER = 'systemd'


def _judged_by(p, own):
    """The nearest ancestor of the hidden process `p` that can be read in full and is the user's own: what it works
    in, has open and names decides for `p` too (a Codex started by an agent's tool hides itself, and its parent
    names the agent's session). None when there is none short of pid 1 or the user's service manager, or an
    ancestor is not the user's, has ended or cannot be told."""
    by_pid = {q.pid: q for q in own}
    walked, pid = set(), p.parent
    while pid is not None and pid > 1 and pid not in walked:
        walked.add(pid)
        q = by_pid.get(pid)
        if q is None or q.name == USER_MANAGER:
            return None
        if not q.hidden:
            return q
        pid = q.parent
    return None


def session_alive(cfg, facts, path, look):
    """A refusal when the session may still be alive (README, agent-scratch): its transcript changed within
    `days`; a process works in its folder, has something in it open or names its path; a process names its id; a
    process of the user cannot be read in full; or a process works in another session of the same project without
    naming that one, and started before this session last changed (after /clear or /resume a session's process
    works on under a new id). None when it is gone. Asked as late as possible: the plan and the last check ask it
    last, and the run asks it again after keep first, just before the delete."""
    sid, project = os.path.basename(path), os.path.dirname(path)
    days = cfg.scratch_days
    try:
        transcripts = facts.transcripts()
    except Unreadable as ex:
        return Refusal('could not read', f'the transcripts ({ex})')
    said = transcripts.get(sid)
    if said is not None and facts.now - said < days * DAY:
        return Refusal(f'transcript changed under {days_text(days)} ago', f'{_stamp(said)}')
    try:
        processes = facts.processes()
    except Unreadable as ex:
        return Refusal('could not read', f'the process list ({ex})')
    newest = max(look.newest if look is not None else 0.0, said or 0.0)
    refusal = _processes_refusal(processes, path, sid, project, newest)
    # A hidden process may only be starting or ending: one look again after a pause, for all of them at once
    # (read_processes). Then whatever it shows is asked again from the start, a process that started in the pause too.
    if refusal is not None and refusal.code == HIDDEN and processes.look_again():
        refusal = _processes_refusal(processes, path, sid, project, newest)
    return refusal


def _root_helper(p):
    """Only a session launcher handed to the user by a known root daemon."""
    if not (p.forked_by_root and p.name in ROOT_HELPERS):
        return False
    if p.name != 'tailscaled':
        return True
    # Go accepts one or two dashes and an optional =value. The text inside --cmd= is a single argument.
    return (p.argv[1:3] == ('be-child', 'ssh') and os.path.basename(p.argv[0]) == 'tailscaled'
            and not any(arg.partition('=')[0] in ('-sftp', '--sftp') for arg in p.argv[3:]))


def _hidden_unread(processes):
    """The user's hidden processes nothing can be said of: not a helper that hides on purpose (HIDDEN_OK), not a root
    daemon's helper (ROOT_HELPERS), not a system service's own tunnel (Proc.system_service), and without a readable ancestor."""
    return [p for p in processes.own if p.hidden and p.name not in HIDDEN_OK
            and not _root_helper(p) and p.system_service is None
            and _judged_by(p, processes.own) is None]


def _processes_refusal(processes, path, sid, project, newest):
    """session_alive's questions to the process list: a refusal, or None."""
    if processes.uses(path):
        return Refusal('session alive', 'a process works in it, has a file or folder in it open, or names its path')
    if processes.names(sid):
        return Refusal('session alive', 'a process names its id (command line or environment)')
    # A hidden process with a readable ancestor is that ancestor's: the ancestor's command line, environment, working
    # folder and open files were asked above and are asked below, like every other process.
    unread = _hidden_unread(processes)
    if unread:
        return Refusal(HIDDEN, f'process {unread[0].pid} ({unread[0].name or "?"}) of this user does not show its open '
                               'files or environment')
    for p in processes.own:
        for where in sorted(p.paths):
            if where.endswith(DELETED):
                where = where[:-len(DELETED)]
            if not where.startswith(project + '/'):
                continue
            other = where[len(project) + 1:].split('/')[0]
            if other == sid or (SESSION_NAME.match(other) and other in p.words):
                continue                # this one (uses), or a session the process names: it is that one's
            if p.start is None or p.start <= newest:
                return Refusal('session alive', f'process {p.pid} ({p.name or "?"}) works in {other} of the same '
                               'project without naming it, and started before this session last changed')
    return None


def scratch_answer(cfg, facts, path, started=None):
    """(why, look) for one session folder, or None when the rule does not take it (changed too recently).
    `started`: an earlier run began to delete it at this time (seconds); then the folders' own times do not count
    (that delete changed them), and nothing that is not a folder may have changed since."""
    sid = os.path.basename(path)
    if not SESSION_NAME.match(sid):
        return None
    try:
        top = guard.changed(os.lstat(path))
    except FileNotFoundError:
        return None
    except OSError as ex:
        return '', guard.Look(Refusal('could not read', f'{path}: {ex.strerror}'))
    days = cfg.scratch_days
    look = guard.examine(cfg, facts, path, 'path')
    if started is None:
        age = facts.now - max(top, look.newest)
        if age < days * DAY:
            return None
        why = f'session gone, not changed for {days_text(int((age + 1) // DAY))}'
    else:
        if look.newest_file > started:
            look.refusal = look.refusal or Refusal('changed since the delete began', f'after {_stamp(started)}')
        why = f'finishing the delete an earlier run began at {_stamp(started)}, session gone'
    if look.refusal is not None:
        return why, look
    # A lock-named file directly in the session folder. Deeper, `yarn.lock` or `Cargo.lock` of a clone is ordinary
    # content; a lock a process holds anywhere in it is the guard's `in use`.
    try:
        with os.scandir(path) as it:
            locks = sorted(entry.name for entry in it if guard.matches(entry.name, guard.LOCK_NAMES))
    except OSError as ex:
        look.refusal = Refusal('could not read', f'{path}: {ex.strerror}')
        return why, look
    if locks:
        look.refusal = Refusal('lock file', some(locks))
        return why, look
    try:
        found = keep_first_files(cfg, path, look)
    except Unreadable as ex:
        look.refusal = Refusal('could not read', str(ex))
        return why, look
    if found.held:
        look.refusal = Refusal('report too large to keep first',
                               f'{some([name for name, _ in found.held])}: more than maxFileBytes '
                               f'({human(cfg.keep_max_file)}); it stays until a person keeps it or it is gone')
        return why, look
    total = sum(size for _, size, _ in found.keep)
    if total > cfg.keep_max_session:
        look.refusal = Refusal('too much to keep first', f'{files_text(len(found.keep))}, {human(total)}: more than '
                                                         f'maxSessionBytes ({human(cfg.keep_max_session)})')
        return why, look
    # The session: asked last, so that the answer is as late as possible.
    look.refusal = session_alive(cfg, facts, path, look)
    if look.refusal is not None:
        return why, look
    look.keep_first = [(name, size) for name, size, _ in found.keep]
    look.keep_named = [(name, size) for name, size, _ in found.listed]
    first = f'keep first: {files_text(len(found.keep))} ({human(total)})' if found.keep else 'nothing to keep first'
    if found.listed:
        first += f', {len(found.listed)} larger output{"s" if len(found.listed) != 1 else ""} named only'
    return f'{why}; {first}', look


TEMP_BATCH = 128
SCRATCH_CURSOR = 'last-scratch.json'


def _sessions(cfg, plan):
    if not cfg.scratch_enabled:
        return
    projects, problem = _entries(cfg.scratch_root)
    if problem:
        plan.kept.append(Kept(cfg.scratch_root, SCRATCH, problem.code, problem.detail))
    for project in projects or ():
        folder = os.path.join(cfg.scratch_root, project)
        try:
            st = os.lstat(folder)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            plan.kept.append(Kept(folder, SCRATCH, 'symbolic link', 'a link is never followed and never removed'))
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        names, problem = _entries(folder)
        if problem:
            plan.kept.append(Kept(folder, SCRATCH, problem.code, problem.detail))
        for name in names or ():
            if SESSION_NAME.match(name):
                yield os.path.join(folder, name)


def plan_scratch(cfg, facts, plan, measure):
    paths = _sessions(cfg, plan)
    if plan.temp_deadline is not None:
        from . import daily
        start = daily.read_status(cfg, SCRATCH_CURSOR).get('after')
        # Store only a batch of paths, even with many projects. Wrap past the last name.
        start = start if isinstance(start, str) else ''
        paths = heapq.nsmallest(min(TEMP_BATCH, cfg.tmp_max_entries) + 1,
                                (p for p in paths if p not in plan.skip), key=lambda p: (p <= start, p))
        judged = []

        def save():
            if judged:
                after = _tmp_next_start(judged, start, judged[-1][0])
                try:
                    daily.write_json(cfg.daily_dir, SCRATCH_CURSOR, {'after': after})
                except OSError as ex:
                    return f'agent-scratch: could not record progress ({ex.strerror})'

        plan.after.append(save)
    for path in paths:
        if path in plan.skip:
            continue
        if plan.temp_deadline is not None:
            if len(judged) >= min(TEMP_BATCH, cfg.tmp_max_entries) or time.monotonic() >= plan.temp_deadline:
                plan.notes.append('agent-scratch: more sessions for the next start')
                break
            judged.append((path, None))
        answer = scratch_answer(cfg, facts, path)
        if answer is None:
            continue
        why, look = answer
        if look.refusal is not None:
            plan.kept.append(Kept(path, SCRATCH, look.refusal.code, look.refusal.detail,
                                  guard.measure(path) if measure else None))
        else:
            plan.items.append(Item('session', path, SCRATCH, why, look.size, look))
            if plan.temp_deadline is not None:
                judged[-1] = (path, plan.items[-1])


def finish_scratch(cfg, facts, entry):
    """An agent-scratch folder an earlier run began to delete (its journal line): an Item to finish it, or a Kept
    with the reason it stays. The whole folder was judged deletable then; what is left is judged again now."""
    path = entry['path']
    started = _seconds(entry.get('at'))
    if started is None or not cfg.scratch_enabled or not cfg.session_parent(os.path.dirname(path)):
        return None
    answer = scratch_answer(cfg, facts, path, started)
    if answer is None:
        return None
    why, look = answer
    if look.refusal is not None:
        return Kept(path, SCRATCH, look.refusal.code, look.refusal.detail)
    item = Item('session', path, SCRATCH, why, look.size, look)
    item.started = started
    return item


def finish_tmp(cfg, facts, entry):
    """A temp entry an earlier run began to delete: an Item to finish it, a Kept with the reason it stays, or None
    when the rule does not take what is left (yet): its pattern's days count again from the newest change in it.
    The whole entry was judged deletable then; what is left is judged again now, by every check of the rule."""
    path = entry['path']
    if entry.get('kind') != 'path' or not (cfg.tmp_patterns or cfg.tmp_tests) or os.path.dirname(path) != cfg.tmp_root:
        return None
    answer = tmp_answer(cfg, facts, path)
    if answer is None or not answer[2]:     # a test prefix's, not enforced: only reported, never finished
        return None
    why, look, _ = answer
    if look.refusal is not None:
        return Kept(path, 'tmp', look.refusal.code, look.refusal.detail)
    return Item('path', path, 'tmp', why + '; an earlier run began its delete', look.size, look)


FINISH = {SCRATCH: finish_scratch, 'tmp': finish_tmp}   # the rules whose half-deleted paths are judged again


def finish(cfg, facts, entry):
    """finish_scratch or finish_tmp for a journal line of their rule; None for every other rule (it stays half
    deleted until a person looks: engine.HALF)."""
    again = FINISH.get(entry.get('rule'))
    return None if again is None else again(cfg, facts, entry)


# --- deleting -----------------------------------------------------------------------------------------------------
# Every delete goes through descriptors, one name at a time, and never through a link: a name that is a link now is
# removed as a link, and a folder is entered only when it is the folder the name showed a moment before.
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _open_parent(path):
    """A descriptor of the folder `path` is in, opened from / one name at a time, never through a link."""
    fd = os.open('/', DIR_FLAGS)
    try:
        for part in os.path.dirname(path).split('/'):
            if part:
                new = os.open(part, DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = new
        return fd
    except BaseException:
        os.close(fd)
        raise


def _clear(top, names, look, shown):
    """Removes `names` from the open folder `top`, each folder with everything in it. Every entry must be one the
    last check saw (its inode, on its device): a folder moved in since, a new mount or a new file stops the delete
    there, so nothing the check did not judge is removed. With `look.checked`, an entry whose inode changed since
    the check began also stops it: a new file can reuse a deleted inode number. Unlinking one hard link changes
    ctime on the others. Accept that change only after our own unlink, with the expected link count and mtime.
    Only the folder it works in is open (and for a moment the next one), so no tree is too deep for the open file
    limit. The way back up is `..` of the emptied folder, which must be the folder it came down from: one moved
    elsewhere meanwhile stops the delete there."""
    here = os.dup(top)
    try:
        st = os.fstat(here)
        ident, left = (st.st_dev, st.st_ino), sorted(names, reverse=True)
        above = []              # for each folder on the way down: its (device, inode), its names left, the one entered

        def where(name):        # made only for a message: a path for every level of a deep tree would fill the memory
            return '/'.join([shown, *(entered for _, _, entered in above), name])
        while left or above:
            if not left:
                below, emptied = here, ident
                here = os.open('..', DIR_FLAGS, dir_fd=below)
                os.close(below)
                ident, left, name = above.pop()
                ust = os.fstat(here)
                if (ust.st_dev, ust.st_ino) != ident:  # back up
                    raise Unreadable(f'{where(name)}: moved while it was deleted: the delete stopped')
                _rmdir(name, here, emptied, where(name))
                continue
            name = left.pop()
            st = os.stat(name, dir_fd=here, follow_symlinks=False)
            if st.st_dev != look.ident[0] or st.st_ino not in look.seen:  # seen
                raise Unreadable(f'{where(name)}: not there at the last check (moved in, made or mounted since): the delete stopped')
            if (look.checked is not None and st.st_ctime >= look.checked and  # made since
                    (stat.S_ISDIR(st.st_mode) or (st.st_nlink == 1 and st.st_ino not in look.linked)
                     or look.linked.get(st.st_ino) != (st.st_nlink, st.st_mtime_ns))):
                raise Unreadable(f'{where(name)}: changed after the last check (a new file can reuse an inode '
                                 'number): the delete stopped')
            if not stat.S_ISDIR(st.st_mode):
                os.unlink(name, dir_fd=here)
                if st.st_ino in look.linked:
                    look.linked[st.st_ino] = st.st_nlink - 1, st.st_mtime_ns
                continue
            sub = open_folder(name, here, st)
            sst = os.fstat(sub)
            if (sst.st_dev, sst.st_ino) != (st.st_dev, st.st_ino):
                os.close(sub)
                raise Unreadable(f'{where(name)}: changed while it was deleted: the delete stopped')
            here, up = sub, here
            os.close(up)
            writable(sub, sst)
            above.append((ident, left, name))
            ident, left = (sst.st_dev, sst.st_ino), sorted(os.listdir(sub), reverse=True)
    finally:
        os.close(here)


def _rmdir(name, dir_fd, ident, shown):
    """Removes the folder `name` in the open folder `dir_fd` when it is still the one just emptied (`ident`)."""
    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    if (st.st_dev, st.st_ino) != ident:  # emptied
        raise Unreadable(f'{shown}: another entry took its place while it was deleted: the delete stopped')
    os.rmdir(name, dir_fd=dir_fd)


# Linux's CLOCK_REALTIME_COARSE (Python names no constant for it): the clock the kernel stamps file times with.
CLOCK_COARSE = getattr(time, 'CLOCK_REALTIME_COARSE', 5)


def clock():
    """Now, by the clock file times are stamped with, so a file changed after this moment never shows an earlier
    time: on Linux the coarse clock (the precise one runs up to a tick ahead of file times). Elsewhere the precise
    clock, a tenth of a second back."""
    if sys.platform.startswith('linux'):
        try:
            return time.clock_gettime(CLOCK_COARSE)
        except OSError:
            pass
    return time.time() - 0.1


def writable(fd, st):
    """Gives an open folder of this user's that its owner may not read, enter or write (a test's or a build's
    read-only folder, `dr-x------`, `dr--------`) its owner's read, enter and write bits (u+rwx), so the names in it
    can be stat'ed and removed: without them the delete stopped half way (EACCES) and the folder stayed "half
    deleted" for good. It runs in every rule's delete (_clear, remove_tree: tmp, clones, agent-scratch, pack), inside
    a tree the guard already judged (the guard's walk refuses up front a folder it cannot read or enter). Only the
    folder the descriptor holds (never through a name, so never through a link), only this user's own, and only
    after its identity was checked. A delete that stops half way leaves the folders it touched with the new mode."""
    if st.st_uid == os.geteuid() and st.st_mode & stat.S_IRWXU != stat.S_IRWXU:
        os.fchmod(fd, stat.S_IMODE(st.st_mode) | stat.S_IRWXU)


def open_folder(name, dir_fd, st):
    """A reading descriptor of the folder `name` in the open folder `dir_fd`, never through a link. A folder its
    owner may not read (`d-wx------`, `d---------`: its mode changed after the last check) cannot be opened that way;
    when it is this user's and still the folder `st` describes, it gets u+rwx first, through an O_PATH descriptor of
    that folder itself (never through a name), so the delete does not stop half way. Anything else raises as before."""
    try:
        return os.open(name, DIR_FLAGS, dir_fd=dir_fd)
    except PermissionError:
        if st.st_uid != os.geteuid():
            raise
    held = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        now = os.fstat(held)
        if (now.st_dev, now.st_ino, now.st_uid) != (st.st_dev, st.st_ino, os.geteuid()):
            raise PermissionError(errno.EACCES, f'{name}: changed while it was opened')
        os.chmod(f'/proc/self/fd/{held}', stat.S_IMODE(now.st_mode) | stat.S_IRWXU)   # the inode `held` holds
        return os.open('.', DIR_FLAGS, dir_fd=held)
    finally:
        os.close(held)


def remove_tree(path, look, last=None):
    """Removes the file or folder at `path` if it is still what the last check judged (`look.ident`); else raises
    Untouched and removes nothing. A folder is emptied through its descriptor, `last` (a name in it) after
    everything else, and then removed."""
    if look is None or look.ident is None:
        raise Untouched(f'{path}: no last check to compare with: nothing removed')
    try:
        parent = _open_parent(path)
    except OSError as ex:
        raise Untouched(f'{path}: its folder: {ex.strerror}: nothing removed') from None
    try:
        name = os.path.basename(path)
        try:
            st = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if (st.st_dev, st.st_ino) != look.ident:  # ident
                raise Untouched(f'{path} is not what the last check saw (it was moved, or a link or another folder '
                                'is there now): nothing removed')
            if not stat.S_ISDIR(st.st_mode):
                os.unlink(name, dir_fd=parent)
                return
            top = open_folder(name, parent, st)
        except Untouched:
            raise
        except OSError as ex:
            raise Untouched(f'{path}: {ex.strerror}: nothing removed') from None
        try:
            tst = os.fstat(top)
            if (tst.st_dev, tst.st_ino) != look.ident:
                raise Untouched(f'{path} changed as it was opened: nothing removed')
            writable(top, tst)
            names = os.listdir(top)
            _clear(top, [n for n in names if n != last], look, path)
            _clear(top, [n for n in names if n == last], look, path)
        finally:
            os.close(top)
        _rmdir(name, parent, look.ident, path)
    finally:
        os.close(parent)


def _still(item):
    """Untouched unless the folder at item.path is still the one the last check judged (never through a link)."""
    try:
        parent = _open_parent(item.path)
    except OSError as ex:
        raise Untouched(f'{item.path}: its folder: {ex.strerror}: nothing removed') from None
    try:
        st = os.stat(os.path.basename(item.path), dir_fd=parent, follow_symlinks=False)
    except OSError as ex:
        raise Untouched(f'{item.path}: {ex.strerror}: nothing removed') from None
    finally:
        os.close(parent)
    if item.look is None or (st.st_dev, st.st_ino) != item.look.ident:
        raise Untouched(f'{item.path} is not what the last check saw (it was moved, or a link or another folder is '
                        'there now): nothing removed')


def delete_path(item):
    remove_tree(item.path, item.look)


# --- docker -------------------------------------------------------------------------------------------------------
def volume_answer(cfg, facts, volume):
    """(why, refusal) for one unused anonymous volume."""
    age = facts.now - volume.created
    if age < cfg.docker_days * DAY:
        return '', Refusal(f'under {cfg.docker_days} days old', f'made {days_text(int(max(age, 0) // DAY))} ago')
    try:
        processes = facts.processes()
    except Unreadable as ex:
        return '', Refusal('could not read', f'the process list ({ex})')
    if volume.mountpoint in processes.busy:
        return '', Refusal('in use', 'a process runs in it, has a file in it open or names it')
    return f'anonymous, no container uses it, made {days_text(int(age // DAY))} ago', None


def plan_docker(cfg, facts, plan, measure):
    kept = plan.kept
    if not cfg.docker_enabled:
        return
    try:
        volumes = facts.dangling()
    except Unreadable as ex:
        kept.append(Kept('docker', 'docker', 'could not read', str(ex)))
        return
    for volume in volumes:
        if not ANONYMOUS.match(volume.name):
            continue                    # a named volume is never touched, and never listed
        why, refusal = volume_answer(cfg, facts, volume)
        if refusal is not None:
            kept.append(Kept(volume.name, 'docker', refusal.code, refusal.detail))
        else:
            plan.items.append(Item('volume', volume.name, 'docker', why, None))


def recheck_volume(cfg, facts, item):
    if not cfg.docker_enabled or not ANONYMOUS.match(item.path):
        return Refusal('not a candidate', 'the docker rule does not take it')
    try:
        names = {volume.name: volume for volume in facts.dangling()}
    except Unreadable as ex:
        return Refusal('could not read', str(ex))
    if item.path not in names:
        return Refusal('in use', 'a container uses it now, or it is gone')
    return volume_answer(cfg, facts, names[item.path])[1]


# --- worktrees ----------------------------------------------------------------------------------------------------
def same_repo(url, github):
    found = GITHUB_URL.match(url.strip())
    return bool(found) and found.group(1).lower() == github.lower()


def numbers(rows):
    return ', '.join(f'#{row["number"]}' for row in rows[:5]) + (' ...' if len(rows) > 5 else '')


def some(names):
    return ', '.join(names[:5]) + (f' and {len(names) - 5} more' if len(names) > 5 else '')


def regenerable(repo, path, name, ignored_dirs):
    """Use the same path rules whether Git lists a directory or its contents."""
    parts = name.rstrip('/').split('/')
    folders = parts if name.endswith('/') else parts[:-1]
    output = False
    full = os.path.join(path, *parts)
    # A name above a built-in cache says nothing about what is in the cache (`packages/secret-provider/node_modules`).
    # Git names a linked cache without the final slash. The link goes, never its target.
    above = parts if os.path.islink(full) else folders
    above_cache = next((part for part in above if part in repo.regenerable), None) in REGENERABLE
    for part in folders:
        if (output or not above_cache) and guard.protected_output(part, stat.S_IFDIR, output):
            return False
        output = guard.output_below(part, output or part in repo.regenerable)
    try:
        parent = _open_parent(full)
        try:
            mode = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False).st_mode
            if name.endswith('/') != stat.S_ISDIR(mode):
                return False
            if not stat.S_ISDIR(mode):
                if not guard.allowed_output_entry(parts[-1], mode, output):
                    return False
                if stat.S_ISLNK(mode):
                    return True
            if not output and not made_again(name, GENERATED_HOOKS):
                return False
            if stat.S_ISDIR(mode):
                if ignored_dirs is None:
                    return False
                # Git collapsed the directory. Check its contents in the guard's existing walk.
                ignored_dirs[full] = output
            return True
        finally:
            os.close(parent)
    except (OSError, RecursionError) as ex:
        raise Unreadable(f'ignored entry {name}: {ex}') from None


def tree_kind(path):
    """'clone' for a folder with a .git folder, 'worktree' for one with a .git file, None for anything else.
    Raises Unreadable when it cannot tell (a folder it may not read)."""
    try:
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode):
            return None
        dot = os.lstat(os.path.join(path, '.git'))
    except OSError as ex:
        if ex.errno in (errno.ENOENT, errno.ENOTDIR):
            return None
        raise Unreadable(f'{ex.filename or path}: {ex.strerror}') from None
    return 'clone' if stat.S_ISDIR(dot.st_mode) else 'worktree' if stat.S_ISREG(dot.st_mode) else None


def missing_age(cfg, facts, ended, here):
    """A missing head cannot prove ancestry, but might be the newest PR that holds the tip. It must not
    shorten the wait by leaving only an older PR to judge."""
    for row, word in ended:
        if row['headRefOid'] not in here:
            when = merged_seconds(row, 'mergedAt' if word == 'merged' else 'closedAt')
            if when is None:
                return Refusal('could not read', f'GitHub (no end time for {numbers([row])})')
            if facts.now - when < cfg.merged_hours * 3600:
                return Refusal(f'{word} under {cfg.merged_hours} h ago', f'{numbers([row])}: head missing here')
    return None


def ended_refusal(cfg, facts, path, head, here, ended, out):
    """Why a worktree or clone whose branch some merged or closed pull request (`ended`: [(row, word)]) has stays;
    None when one of them finishes it, with `out['why']` naming it. `here`: the listed heads this folder has."""
    holding = []
    for row, word in ended:
        oid = row['headRefOid']
        if oid != head:
            if oid not in here:
                continue                # GitHub's head is a commit this folder does not have: nothing to compare
            if git_code(path, 'merge-base', '--is-ancestor', head, oid) != 0:
                continue
        holding.append((row, word))
    if not holding:
        word = 'merged' if any(w == 'merged' for _, w in ended) else 'closed'
        return Refusal(f'commits not in the {word} PR', f'HEAD is not in {numbers([r for r, _ in ended])}')
    doubt = missing_age(cfg, facts, ended, here)
    if doubt:
        return doubt
    times = [merged_seconds(row, 'mergedAt' if word == 'merged' else 'closedAt') for row, word in holding]
    if None in times:
        late = [(r, w) for (r, w), t in zip(holding, times) if t is None]
        what = 'merge' if late[0][1] == 'merged' else 'close'
        return Refusal('could not read', f'GitHub (no {what} time for {numbers([r for r, _ in late])})')
    rows, word = [r for r, _ in holding], holding[times.index(max(times))][1]
    age = facts.now - max(times)
    if age < cfg.merged_hours * 3600:
        return Refusal(f'{word} under {cfg.merged_hours} h ago', f'{numbers(rows)} {word} {int(max(age, 0) // 3600)} h ago')
    out['why'] = f'{numbers(rows)} {word} {days_text(int(age // DAY))} ago, nothing in it that is only here'
    return None


def origin_here(path):
    """The `origin on this machine` refusal: a URL git really uses for `origin` (after the user's insteadOf rules,
    each url and pushurl) is a folder or host on this machine, so what it answers is not GitHub's. None when every
    one is on another machine."""
    local = [url for url in remote_urls(path, 'origin') if not elsewhere(url)]
    return Refusal('origin on this machine', f'{local[0]}: what it has does not count as on GitHub') if local else None


def on_github(url, github):
    """True when `url`, as git uses it for a fetch (after insteadOf), is the repository on GitHub itself: host exactly
    github.com, https or ssh (scp form too), path exactly its owner/name. Another host whose path ends in owner/name (a
    mirror, GitHub Enterprise, a proxy path), gist.github.com, a remote helper or a fork does not count."""
    url = url.strip()
    if TEST_GITHUB_ROOT and url.startswith(TEST_GITHUB_ROOT):
        url = 'https://github.com/' + url[len(TEST_GITHUB_ROOT):]
    found = GITHUB_USED.match(url)
    return bool(found) and found.group(1).lower() == github.lower()


def pushed_refusal(facts, path, github, branch, head, default):
    """`pushedToDefault` (#855): why a branch no pull request ended stays, or None when GitHub's default branch holds
    its HEAD right now. GitHub's answer is live (`git ls-remote`): the clone's remote-tracking ref may be stale, and a
    commit this folder does not have cannot be compared (a fetch brings it). `ls-remote` asks the first URL git uses
    for origin, after insteadOf, while the folder was matched to the repository by the last one as written: so the
    answer counts only when every URL git uses is on another machine and every one, as written and as used, is this
    repository on github.com (not a mirror here or on another host, not a fork). What `core.sshCommand`, GIT_SSH or an
    ssh Host alias does with a github.com URL is not checked (as on the clone and branch paths)."""
    here = origin_here(path)
    if here is not None:  # pushed: origin here
        return here
    written = git(path, 'config', '--get-all', 'remote.origin.url').splitlines()
    used = git(path, 'remote', 'get-url', '--all', 'origin').splitlines()
    other = [url for url in written if not same_repo(url, github)] + [url for url in used if not on_github(url, github)]
    if other:  # pushed: another repository
        return Refusal('origin not this repository', f'{other[0]}: what it answers is not {default} of {github}')
    main = remote_refs(path, 'origin', '--heads').get('refs/heads/' + default)
    if main is None:
        raise Unreadable(f'ls-remote: origin has no branch {default}')
    if main not in facts.present(path, [main]):
        return Refusal('not in the default branch', f'no pull request has {branch}, and {default} on GitHub '
                       f'({main[:10]}) is a commit this folder does not have (git fetch)')
    if git_code(path, 'merge-base', '--is-ancestor', head, main) != 0:
        return Refusal('not in the default branch', f'no pull request has {branch}, and {head[:10]} is not in '
                       f'{default} on GitHub')
    return None


def tree_refusal(cfg, facts, repo, path, kind, prs, out):
    """Why a worktree or clone of the listed repository stays; None when it may go. Raises Unreadable when git
    cannot answer. `out` gets the pull request it is finished by ('why') and the look at its files ('look')."""
    entries = worktree_list(path)
    real = os.path.realpath(path)
    mine = [entry for entry in entries if os.path.realpath(entry['worktree']) == real]
    if len(mine) != 1 or (kind == 'clone') != (mine[0] is entries[0]) or 'bare' in entries[0]:
        raise Unreadable('worktree list: does not name this folder as expected (was it moved?)')
    entry = mine[0]
    if kind == 'clone':
        # A full clone goes only after its worktrees: a later run, when git no longer lists one that is there.
        others = [e['worktree'] for e in entries[1:] if e.get('locked') is not None or os.path.lexists(e['worktree'])]
        if others:
            return Refusal('worktrees hang off it', f'{len(others)}: {some([os.path.basename(o) for o in others])}')
        refusal = borrow_refusal(cfg, path)
        if refusal:
            return refusal
    if entry.get('locked') is not None:
        return Refusal('locked', entry['locked'] or 'no reason given')
    head = entry.get('HEAD', '')
    branch = entry.get('branch', '')
    branch = branch[len('refs/heads/'):] if branch.startswith('refs/heads/') else ''
    if not branch:
        return Refusal('no branch', 'HEAD is detached')
    if not head.strip('0'):
        # The branch has no commit: it was deleted under the worktree, or never had one (`git checkout --orphan`).
        # What is in the worktree (staged files too) is in no commit anywhere.
        return Refusal('no commit', f'{branch} has no commit (deleted under it, or never had one)')
    if repo.branches and not matches(branch, repo.branches):
        return Refusal('branch not listed', f'{branch} matches none of {some(list(repo.branches))}')

    opened = [row for row in prs['open'] if row['headRefName'] == branch]
    if opened:
        return Refusal('open PR', numbers(opened))
    # A branch other pull requests merge into (main, or the lower branch of a stack) is not finished by one of them,
    # and nor is GitHub's default branch, even when no pull request in the list merges into it.
    default = default_branch(path)
    if branch == default:
        return Refusal('base branch', f'{branch} is the default branch on GitHub')
    based = [row for row in prs['open'] + prs['merged'] if row['baseRefName'] == branch]
    if based:
        return Refusal('base branch', f'pull requests merge into {branch}: {numbers(based)}')
    # The rule the gardener reads too (fork-kit/common/branch_work.py): a branch that never got a commit of its own
    # (a worktree only made, or rebased onto the base) is no pull request's work, whatever has its name; one whose
    # tip is the head of a merged or closed pull request of this repository is that pull request's work, but only
    # outside the base: a worktree made from main whose tip such a head happens to be is still no work. Outside means
    # git says "not in" for each of origin's and the local base branch that exists; no base branch, or no answer, keeps.
    # In a shallow clone git can wrongly say "not in" for a pull request's head that main does hold (the history that
    # links them was not fetched). That is harmless: it only lets the branch on to the checks below, which still need
    # a pull request named like the branch and ended, a clean tree, no refs of its own, and the rest. With
    # `pushedToDefault` on, a branch no pull request names skips that need (#1381), so there no pull request's head
    # counts: a branch with no commits of its own stays, whatever GitHub's default branch holds.
    ended = [(row, word) for word in ('merged', 'closed') for row in prs[word]
             if row['headRefName'] == branch and not row['isCrossRepository']]
    upstream = git(path, 'for-each-ref', '--format=%(upstream)', f'refs/heads/{branch}').strip()
    subjects = git(path, 'reflog', 'show', '--format=%gs', f'refs/heads/{branch}').splitlines()
    bases = [ref for ref in (f'refs/remotes/origin/{default}', f'refs/heads/{default}')
             if git_code(path, 'rev-parse', '-q', '--verify', f'{ref}^{{commit}}') == 0]
    outside = bool(bases) and all(git_code(path, 'merge-base', '--is-ancestor', head, ref) == 1 for ref in bases)
    named = bool(ended) or not repo.pushed_to_default
    heads = {row['headRefOid'] for word in ('merged', 'closed') for row in prs[word]
             if not row['isCrossRepository']} if outside and named else set()
    if branch_work.own_commits(subjects, upstream, default, head, heads) is False:
        doubt = branch_work.no_work_doubt(subjects, default)
        if doubt:
            return Refusal('reflog cannot tell', f'{branch}: no commit of its own in its reflog, but {doubt}')
        tip = (f'there is no {default} here to compare its tip with' if not bases else
               f'its tip is in {default}' if not outside else
               'its tip is no merged or closed pull request\'s head' if named else
               'no pull request has the branch (pushedToDefault counts no other pull request\'s head)')
        return Refusal('no commits of its own', f'{branch} was only made, rebased or moved here, and {tip}')
    tips = [e['HEAD'] for e in entries if e.get('HEAD', '').strip('0')]
    here = facts.present(path, [row['headRefOid'] for row in prs['merged'] + prs['closed'] + prs['open']], required=tips)
    # Only a pull request from this repository: a fork's "main" is not this repository's main. One closed without a
    # merge finishes it too (#982): its head stays on GitHub (refs/pull/<n>/head) and `git worktree remove` leaves the
    # branch in the clone; every check below still keeps what is only here.
    if not ended:
        # `pushedToDefault`: in this repository work also lands on the default branch by a push, with no pull
        # request at all (#855). Such a branch is finished when GitHub's default branch holds its HEAD right now.
        if not repo.pushed_to_default:
            return Refusal('no merged PR', f'no merged or closed pull request of this repository has the branch {branch}')
        refusal = pushed_refusal(facts, path, repo.github, branch, head, default)
        if refusal is not None:
            return refusal
        out['why'] = f'its HEAD is in {default} on GitHub (pushed there, no pull request), nothing in it that is only here'
    else:
        refusal = ended_refusal(cfg, facts, path, head, here, ended, out)
        if refusal is not None:
            return refusal

    ignored_dirs = {}
    refusal, git_dir = only_here(facts, repo, path, kind, repo.github, ignored_dirs=ignored_dirs)
    if refusal is not None:
        return refusal

    look = guard.examine(cfg, facts, path, kind, ignored_dirs=ignored_dirs)
    out['look'] = look
    if look.refusal is not None:
        return look.refusal
    # Somebody may still use it although its pull request merged: an agent's shell between two commands holds no
    # file open. Any change to its files (build output too) or to its own git state says it was used.
    used, what = last_used(path, git_dir, look)
    age = facts.now - used
    if age < cfg.used_hours * 3600:
        return Refusal(f'used under {cfg.used_hours} h ago', f'{what} changed {int(max(age, 0) // 3600)} h ago')
    return None


def _filtered_change(path, files):
    """Status compares filtered bytes. Check raw bytes only where Git can apply a filter."""
    if not files:
        return None
    # A driver can itself be called "unset" or "unspecified". In that case check the ambiguous files too.
    keys = git(path, 'config', '--null', '--name-only', '--list').split('\0')
    drivers = {key[7:key.rfind('.')] for key in keys if key.startswith('filter.') and key.endswith(('.clean', '.process'))}
    attrs = git(path, 'check-attr', '-z', '--stdin', 'filter', stdin='\0'.join(files) + '\0').split('\0')
    if len(attrs) != 3 * len(files) + 1 or attrs[-1]:
        raise Unreadable('check-attr: incomplete filter list')
    for i, (name, oid) in enumerate(files.items()):
        reported, attr, value = attrs[3 * i:3 * i + 3]
        if reported != name or attr != 'filter':
            raise Unreadable('check-attr: unexpected filter entry')
        if value in ('unspecified', 'unset') and value not in drivers:
            continue
        try:
            parent = _open_parent(os.path.join(path, name))
            try:
                fd = os.open(os.path.basename(name), NO_FOLLOW, dir_fd=parent)
            finally:
                os.close(parent)
            with os.fdopen(fd, 'rb') as f:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise Unreadable('expected a regular file')
                digest = hashlib.new('sha1' if len(oid) == 40 else 'sha256', f'blob {st.st_size}\0'.encode())
                for chunk in iter(lambda: f.read(1 << 20), b''):
                    digest.update(chunk)
                if digest.hexdigest() != oid or os.fstat(fd).st_ctime_ns != st.st_ctime_ns:
                    return name
        except OSError as ex:
            raise Unreadable(f'filtered file {name}: {ex.strerror}') from None
    return None


def only_here(facts, repo, path, kind, github, *, ignored_dirs=None, checked_others=False):
    """(refusal, git_dir): why the folder holds something that is only here (a change, an ignored file that is no
    build output, a hidden change, an unfinished git operation, refs of its own, a submodule's history; for a clone
    also a stash, a local origin, a commit or tag GitHub does not have); refusal None when it holds nothing of that.
    `repo.regenerable` names its build output. Pass `ignored_dirs` on to guard.examine unless checked_others.
    Raises Unreadable when git cannot answer."""
    changed, ignored = [], []
    # work-folders already checked every non-index file with ls-files, including untracked build output.
    options = ['--untracked-files=no'] if checked_others else ['--untracked-files=normal', '--ignored=matching']
    fields = git(path, 'status', '--porcelain', '-z', *options).split('\0')
    while fields:
        field = fields.pop(0)
        if len(field) < 4:
            continue
        if field[0] in 'RC':
            fields.pop(0)               # a rename or copy is followed by the name it came from
        (ignored if field[:2] == '!!' else changed).append(field[3:])
    if changed:
        return Refusal('uncommitted or untracked', some(changed)), None
    precious = [name for name in ignored if not regenerable(repo, path, name, ignored_dirs)]
    if precious:
        return Refusal('ignored files', some(precious)), None
    # `git status` does not show a change in a file marked skip-worktree (S) or assume-unchanged (lower case).
    hidden, files = [], {}
    # With a clean status, stage zero names the committed blobs. Keep the index flags in the same query.
    rows = git(path, 'ls-files', '-v', '--stage', '-z').split('\0')
    if rows.pop():
        raise Unreadable('ls-files: incomplete index')
    for row in rows:
        # Keep refusing tracked names containing LF even though the reader preserves every byte.
        meta, _, name = row.partition('\t')
        info = meta.split()
        if not name or '\n' in name or len(info) != 4 or info[3] != '0' or not OID.fullmatch(info[2]):
            raise Unreadable('ls-files: unexpected index entry')
        flag, mode, oid, _ = info
        if flag == 'S' or flag.islower():
            hidden.append(name)
        elif flag != 'H' or mode not in ('100644', '100755', '120000', '160000'):
            raise Unreadable('ls-files: unknown index flag or mode')
        elif mode in ('100644', '100755'):
            files[name] = oid
    if hidden:
        return Refusal('hidden from git status', some(hidden)), None
    del rows
    changed_file = _filtered_change(path, files)
    if changed_file:
        return Refusal('working bytes differ from git', changed_file), None
    git_dir = git(path, 'rev-parse', '--absolute-git-dir').strip()
    marks = [mark for mark in MARKS if os.path.lexists(os.path.join(git_dir, mark))]
    if marks:
        return Refusal('unfinished git operation', some(marks)), git_dir
    own = git(path, 'for-each-ref', '--format=%(refname)', 'refs/worktree', 'refs/bisect', 'refs/rewritten').split()
    if own:
        return Refusal('refs of its own', some(own)), git_dir
    # A submodule's history is in the git folder (a worktree's own one too), and stays there after `git submodule
    # deinit`: removing the clone or the worktree removes it.
    modules = guard.modules_refusal(facts, path, git_dir)
    if modules is not None:
        return modules, git_dir

    if kind == 'worktree':
        # Removing a worktree removes its own HEAD log and nothing else of git's: branches, their logs and every
        # other ref stay in the clone. So only a commit that nothing but this HEAD log names would be lost.
        mine = reflog(path, 'HEAD')
        stays = ['--branches', '--tags', '--remotes', *reflog(path, '--branches')]
        alone = lonely(path, mine, stays) if mine else ''
        if alone:  # reflog
            return Refusal('commits only in its reflog', f'{alone[:10]} (made with no branch checked out)'), git_dir
    else:
        if git_code(path, 'rev-parse', '-q', '--verify', 'refs/stash') == 0:
            return Refusal('stash entries', 'git stash list'), git_dir
        # A PR row can name a commit that is no longer readable. Only live refs or the commit API count.
        here_refusal = origin_here(path)
        if here_refusal is not None:  # origin here
            return here_refusal, git_dir
        if not on_github(git(path, 'remote', 'get-url', 'origin'), github):
            return Refusal('origin not this repository', 'origin does not fetch from this repository on GitHub'), git_dir
        refs = remote_refs(path, 'origin', '--heads', '--tags')
        has = sorted(facts.present(path, refs.values()))
        alone = unconfirmed(path, has, github)
        if alone:  # clone
            return Refusal('commits GitHub does not have', f'{alone[:10]} (git log --all --reflog)'), git_dir
        # A tag is more than its commit: an annotated tag has its own message and signature.
        missing = sorted(ref[len('refs/tags/'):] for ref, oid in local_tags(path).items() if refs.get(ref) != oid)
        if missing:
            return Refusal('tags GitHub does not have', some(missing)), git_dir
    return None, git_dir


def last_used(path, git_dir, look):
    """(time, what) of the newest sign of use: a change to anything in the folder (the guard's look, which walks
    all of it, a clone's git folder too), to the git files a command in it writes (USE_MARKS), or the newest time
    written in its own HEAD reflog. The reflog file's own change time does not count: `git gc` rewrites it.
    Raises Unreadable when a reflog line cannot be read."""
    used, what = look.newest, 'a file in it'
    for name in USE_MARKS:
        try:
            when = guard.changed(os.lstat(os.path.join(git_dir, name)))
        except FileNotFoundError:
            continue                    # most are there only after the command that writes them
        except OSError as ex:
            raise Unreadable(f'{name} in its git folder: {ex.strerror}') from None
        if when > used:
            used, what = when, f'git {name}'
    when = reflog_newest(os.path.join(git_dir, 'logs', 'HEAD'))
    if when > used:
        used, what = when, 'its HEAD reflog'
    return used, what


def reflog_newest(path):
    """The newest time a reflog file names; 0 when there is no such file."""
    try:
        with open(path, 'rb') as f:
            lines = f.read().split(b'\n')
    except FileNotFoundError:
        return 0.0
    except OSError as ex:
        raise Unreadable(f'{path}: {ex.strerror}') from None
    newest = 0.0
    for number, line in enumerate(lines, 1):
        found = REFLOG_LINE.fullmatch(line)
        if found:
            newest = max(newest, float(found.group(1)))
        elif line or number < len(lines):  # the text ends with a newline: only the last piece may be empty
            raise Unreadable(f'line {number} of the reflog {path} is no reflog line')
    return newest


def tree_of(repo, path):
    """'worktree' or 'clone' when `path` is one of the listed repository (by its origin URL), the folders this rule
    looks at; None for anything else. Raises Unreadable when it cannot tell. The disk report's worktrees class.
    An orphaned worktree in the repository's folder counts as one (tree_answer keeps it under that name)."""
    kind = tree_kind(path)
    if kind == 'worktree' and orphaned_worktree(path) is not None:
        return kind
    return kind if kind is not None and same_repo(origin_url(path), repo.github) else None


def tree_answer(cfg, facts, repo, path):
    """(kind, refusal, why, look) for one entry of a repository's folder; None when it is not a worktree or clone
    of that repository, and so not this rule's."""
    try:
        kind = tree_kind(path)
    except Unreadable as ex:
        return 'folder', Refusal('could not read', str(ex)), '', None
    if kind is None:
        return None
    gone = orphaned_worktree(path) if kind == 'worktree' else None
    if gone is not None:            # whose it is cannot be read: it is in this repository's folder, and kept
        return kind, Refusal('orphaned worktree', f'its git folder {gone} is gone (the main repository was removed)'), '', None
    try:
        url = origin_url(path)
    except Unreadable as ex:
        return kind, Refusal('could not read', f'git: {ex}'), '', None  # whose it is
    if not same_repo(url, repo.github):
        return None
    try:
        prs = facts.prs(repo.github)
    except Unreadable as ex:
        return kind, Refusal('could not read', str(ex)), '', None  # GitHub
    out = {}
    try:
        refusal = tree_refusal(cfg, facts, repo, path, kind, prs, out)
    except Unreadable as ex:
        refusal = Refusal('could not read', f'git: {ex}')
    return kind, refusal, out.get('why', ''), out.get('look')


def plan_worktrees(cfg, facts, plan, measure):
    for repo in cfg.repos:
        names, problem = _entries(repo.root)
        if problem:
            plan.checkout(Kept(repo.root, 'worktrees', problem.code, problem.detail))
        for name in names or ():
            path = os.path.join(repo.root, name)
            if guard.foreign(path):
                plan.checkout(Kept(path, 'worktrees', "not this user's", 'skipped'))
                continue
            answer = tree_answer(cfg, facts, repo, path)
            if answer is None:
                continue
            kind, refusal, why, look = answer
            if refusal is not None:
                plan.checkout(Kept(path, 'worktrees', refusal.code, refusal.detail, guard.measure(path) if measure else None))
            else:
                plan.checkout(Item(kind, path, 'worktrees', why, look.size, look))
            if kind == 'clone' and repo.merged_branches and refusal is not None:   # a clone that goes takes its branches
                plan_branches(cfg, facts, repo, path, plan)
        for clone in repo.clones:
            if guard.foreign(clone):
                plan.checkout(Kept(clone, 'worktrees', "not this user's", 'skipped'))
                continue
            plan_clone_branches(cfg, facts, repo, clone, plan)


def plan_clone_branches(cfg, facts, repo, clone, plan):
    """The merged branches of a clone `clones` names (the clone the worktrees in root were made from): the clone
    itself is never a candidate, only its branches, on the same checks as those of a clone in root."""
    refusal = other_clone_refusal(repo, clone)
    if refusal is not None:
        plan.kept.append(Kept(f'branches in {clone}', 'worktrees', refusal.code, refusal.detail, 0))
        return
    plan_branches(cfg, facts, repo, clone, plan)


def other_clone_refusal(repo, clone):
    """Why the branches of a clone `clones` names are not looked at: it is, or is reached through, a link, it is not
    a full clone (missing, a worktree, a plain folder), git cannot read it, or its origin is another repository. None
    when they are."""
    if os.path.realpath(clone) != clone:        # a link is never followed: git would act on what it points at
        return Refusal('symbolic link', 'clones names it, but it is, or is reached through, a link')
    try:
        if tree_kind(clone) != 'clone':
            return Refusal('not a clone', 'no .git folder there (gone, a worktree or a plain folder)')
        origin = origin_url(clone)
    except Unreadable as ex:
        return Refusal('could not read', f'git: {ex}')
    if not same_repo(origin, repo.github):
        return Refusal('another repository', f'its origin is {origin or "not set"}, not {repo.github}')
    return None


def recheck_tree(cfg, facts, item):
    for repo in cfg.repos:
        if repo.root == os.path.dirname(item.path):
            answer = tree_answer(cfg, facts, repo, item.path)
            if answer is None or answer[0] != item.kind:
                return Refusal('not a candidate', f'no longer a {item.kind} of {repo.github}')
            item.look = answer[3]
            return answer[1]
    return Refusal('not a candidate', 'no repository in the machine file has this folder')


def delete_worktree(item):
    """Git removes it, without --force: git refuses on its own when a file changed after the last check, and then
    raises Untouched (nothing removed). The local branch stays in the clone. The folder must still be the one the
    last check judged, and git itself removes a worktree only when its .git file points back at its own entry in
    the clone, so a link or another folder swapped in is refused."""
    _still(item)
    try:
        common = git(item.path, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()
    except Unreadable as ex:
        raise Untouched(f'could not read: {ex}: nothing removed') from None
    _still(item)
    remove_worktree(common, item.path)


def delete_clone(item):
    """The working files first and .git last, so a clone that is only half gone still has its history. The engine
    notes the delete before it starts; a later run names a half-gone clone "half deleted" (engine.py)."""
    remove_tree(item.path, item.look, last='.git')


# --- merged branches (the worktrees rule, `mergedBranches`) --------------------------------------------------------
# `git worktree remove` leaves the worktree's branch in its clone. With `mergedBranches` on, a later run deletes such
# a branch of a clone directly in the root, or of a clone `clones` names, once it is finished the way a worktree is,
# and once nothing it or its reflog names would be lost: every one of those commits is on GitHub right now.
def branch_label(clone, branch):
    return f'branch {branch} in {clone}'


def branch_busy(git_dir, branch):
    """True when a worktree of the clone rebases or bisects the branch: it is then detached, and `git worktree list`
    does not name the branch (git's own `branch -d` refuses it too). Raises Unreadable when a file cannot be read."""
    folders = [git_dir]
    try:
        folders += sorted(os.path.join(git_dir, 'worktrees', name) for name in os.listdir(os.path.join(git_dir, 'worktrees')))
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as ex:
        raise Unreadable(f'{ex.filename}: {ex.strerror}') from None
    for folder in folders:
        for name in ('rebase-merge/head-name', 'rebase-apply/head-name', 'BISECT_START'):
            try:
                with open(os.path.join(folder, name), errors='surrogateescape') as f:
                    named = f.read().strip()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as ex:
                raise Unreadable(f'{ex.filename}: {ex.strerror}') from None
            if named in ('refs/heads/' + branch, branch):
                return True
    return False


def branch_used(git_dir, branch):
    """(time, what) of the newest sign the branch was used: the newest time its reflog names, or a change to its
    loose ref file (a packed branch has none); 0 when neither is there."""
    used, what = reflog_newest(os.path.join(git_dir, 'logs', 'refs', 'heads', *branch.split('/'))), 'its reflog'
    try:
        when = guard.changed(os.lstat(os.path.join(git_dir, 'refs', 'heads', *branch.split('/'))))
    except (FileNotFoundError, NotADirectoryError):
        when = 0.0
    except OSError as ex:
        raise Unreadable(f'its ref file: {ex.strerror}') from None
    return (when, 'its ref') if when > used else (used, what)


def clone_keeps(cfg, clone):
    """Why every branch of a clone stays whatever else holds: the clone is or is in a must-keep path or name, is
    reached through a link, or has a KEEP file at its top. None when nothing does."""
    if must_keep_match(cfg.must_keep, clone) is not None or any(guard.kept_name(cfg, p) for p in clone.split('/') if p):
        return Refusal('must keep', clone)
    if os.path.realpath(clone) != clone:
        return Refusal('symbolic link', f'{clone} is reached through a link')
    keep = os.path.join(clone, guard.KEEP_FILE)
    if os.path.lexists(keep):
        return Refusal('KEEP file', guard._keep_reason(keep))
    return None


def branch_refusal(cfg, facts, clone, git_dir, branch, oid, prs, default, on_github, main):
    """(refusal, why) for one branch: why it stays, or None and the pull request (or default branch) it is finished by.
    `on_github`: the commits this clone has that GitHub holds right now (its refs, its tags, the listed pull requests'
    heads); `main`: the commit of GitHub's default branch. Raises Unreadable when git cannot answer."""
    open_rows = [row for row in prs['open'] if row['headRefName'] == branch]
    if open_rows:
        return Refusal('open PR', numbers(open_rows)), ''
    if branch == default:  # the default branch: a branch
        return Refusal('base branch', f'{branch} is the default branch on GitHub'), ''
    bases = [row for row in prs['open'] + prs['merged'] if row['baseRefName'] == branch]
    if bases:
        return Refusal('base branch', f'pull requests merge into {branch}: {numbers(bases)}'), ''
    finished = [row for row in prs['merged'] if row['headRefName'] == branch and row['isCrossRepository'] is False]
    if not finished:
        return Refusal('no merged PR', f'no merged pull request of this repository has the branch {branch}'), ''
    holding = [row for row in finished if row['headRefOid'] == oid or (
        row['headRefOid'] in on_github and git_code(clone, 'merge-base', '--is-ancestor', oid, row['headRefOid']) == 0)]
    where = 'its tip is in the merged head'
    if not holding and main in on_github and git_code(clone, 'merge-base', '--is-ancestor', oid, main) == 0:
        holding, where = finished, f'its tip is in {default} on GitHub'     # a squash or rebase merge
    if not holding:
        return Refusal('commits not in the merged PR', f'{oid[:10]} is in neither {numbers(finished)} nor {default} on GitHub'), ''
    doubt = missing_age(cfg, facts, [(row, 'merged') for row in finished], on_github)
    if doubt:
        return doubt, ''
    times = [merged_seconds(row) for row in holding]
    if None in times:
        return Refusal('could not read', f'GitHub (no merge time for {numbers(holding)})'), ''
    since = facts.now - max(times)
    if since < cfg.merged_hours * 3600:
        return Refusal(f'merged under {cfg.merged_hours} h ago', f'{numbers(holding)} merged {int(max(since, 0) // 3600)} h ago'), ''
    # Deleting a branch deletes its reflog: a commit amended or reset away is there and maybe nowhere else.
    lost = lonely(clone, [oid, *reflog(clone, 'refs/heads/' + branch)], sorted(on_github))
    if lost:
        return Refusal('commits GitHub does not have', f'{lost[:10]} (in it or its reflog: git log -g {branch})'), ''
    used, what = branch_used(git_dir, branch)
    if facts.now - used < cfg.used_hours * 3600:
        return Refusal(f'used under {cfg.used_hours} h ago', f'{what} changed {int(max(facts.now - used, 0) // 3600)} h ago'), ''
    return None, (f'{numbers(holding)} merged {days_text(int(since // DAY))} ago, {where}, every commit it and its '
                  'reflog name is on GitHub')


def branch_answers(cfg, facts, repo, clone, only=None):
    """[(branch, oid, refusal, why)] for each local branch of a clone of the repository that a `branches` pattern
    names and no worktree has checked out, rebases or bisects (such a branch is its worktree's: the worktree goes
    first, the branch in a later run). `only`: that branch alone. Raises Unreadable when git or GitHub cannot answer
    for the clone."""
    git_dir = os.path.join(clone, '.git')
    branches = {name: oid for name, oid in local_branches(clone).items()
                if matches(name, repo.branches) and (only is None or name == only)}
    if not branches:
        return []
    out = {entry['branch'][len('refs/heads/'):] for entry in worktree_list(clone)
           if entry.get('branch', '').startswith('refs/heads/')}
    branches = {name: oid for name, oid in branches.items() if name not in out and not branch_busy(git_dir, name)}
    if not branches:
        return []
    refusal = clone_keeps(cfg, clone)
    if refusal is None:
        refusal = origin_here(clone)  # branch: origin here
    if refusal is not None:
        return [(name, oid, refusal, '') for name, oid in sorted(branches.items())]
    prs = facts.prs(repo.github)
    default = default_branch(clone)
    refs = remote_refs(clone, 'origin', '--heads', '--tags')
    remote = [row['headRefOid'] for row in prs['merged'] + prs['open']] + list(refs.values())
    on_github = facts.present(clone, remote, required=branches.values())
    main = refs.get('refs/heads/' + default)
    aliases = {}
    for ref, target in symbolic_refs(clone).items():
        aliases.setdefault(target, []).append(ref)
    answers = []
    for name, oid in sorted(branches.items()):
        named = sorted(aliases.get('refs/heads/' + name, ()))
        if named:   # another name of it: deleting the branch would leave that name pointing at nothing
            answers.append((name, oid, Refusal('symbolic ref names it', f'{named[0]} points at it'), ''))
            continue
        try:
            refusal, why = branch_refusal(cfg, facts, clone, git_dir, name, oid, prs, default, on_github, main)
        except Unreadable as ex:
            refusal, why = Refusal('could not read', f'git: {ex}'), ''
        answers.append((name, oid, refusal, why))
    return answers


def branch_why(why, oid):
    """The log line of a branch delete names the commit it pointed at, as `git branch -d` does: one line undoes it
    (`git fetch origin <oid> && git branch <name> <oid>`; every commit is on GitHub)."""
    return f'{why} (was {oid})'


def plan_branches(cfg, facts, repo, clone, plan):
    try:
        answers = branch_answers(cfg, facts, repo, clone)
    except Unreadable as ex:
        plan.kept.append(Kept(f'branches in {clone}', 'worktrees', 'could not read', str(ex), 0))
        return
    for name, oid, refusal, why in answers:
        if refusal is not None:
            plan.kept.append(Kept(branch_label(clone, name), 'worktrees', refusal.code, refusal.detail, 0))
        else:
            plan.items.append(Item('branch', clone, 'worktrees', branch_why(why, oid), 0, branch=name, oid=oid))


def recheck_branch(cfg, facts, item):
    """The branch read again: the commit it points at now is the one the delete removes it at, and the one its log
    line names. Several repositories may share one folder: the one whose clone it is judges it."""
    for repo in cfg.repos:
        if (repo.root == os.path.dirname(item.path) or item.path in repo.clones) and repo.merged_branches:
            try:
                if tree_kind(item.path) != 'clone':
                    return Refusal('not a candidate', 'no longer a clone')
                if not same_repo(origin_url(item.path), repo.github):
                    continue
                answers = branch_answers(cfg, facts, repo, item.path, only=item.branch)
            except Unreadable as ex:
                return Refusal('could not read', str(ex))
            if not answers:
                return Refusal('not a candidate', 'it is gone, checked out, rebased or bisected, or no pattern names it')
            _, item.oid, refusal, why = answers[0]
            if refusal is None:
                item.why = branch_why(why, item.oid)
            return refusal
    return Refusal('not a candidate', 'no repository in the machine file that deletes merged branches in this folder '
                   'or names it in clones has this clone')


def delete_branch(item):
    remove_branch(item.path, item.branch, item.oid)


# --- clones: loose clones in a folder such as ~/work ----------------------------------------------------------------
# A clone of any GitHub repository directly in a `clones` root goes when nothing in it is only here (the checks the
# worktrees rule makes of a clone: only_here), no live T3 thread or project names it as its workspace, no other clone
# of a root depends on its paths, and either its branch is finished (a pull request of it
# merged or closed with HEAD in it, or the remote branch it tracks is gone)
# and nothing changed in it for finishedHours, or nothing changed in it for usedHours. guard.examine still has the
# last word (a process in it, a KEEP file, a mount, another owner, another git folder inside).
CLONES = 'clones'
# The git files a clone, a fetch, a checkout or a commit writes. One that changed under finishedHours says somebody
# is at work in it (a clone still being made, a fetch half done): it is kept before git is asked anything.
GIT_FRESH = ('', 'HEAD', 'index', 'FETCH_HEAD', 'ORIG_HEAD', 'config', 'packed-refs', 'shallow', 'objects',
             'objects/pack', 'refs', 'refs/heads', 'refs/remotes', 'refs/remotes/origin')


def git_fresh(path):
    """(time, name) of the newest change to the clone's own git files GIT_FRESH names."""
    newest, what = 0.0, ''
    for name in GIT_FRESH:
        try:
            when = guard.changed(os.lstat(os.path.join(path, '.git', name)))
        except FileNotFoundError:
            continue
        except OSError as ex:
            raise Unreadable(f'{ex.filename}: {ex.strerror}') from None
        if when > newest:
            newest, what = when, f'.git/{name}'.rstrip('/')
    return newest, what


def workspace_refusal(facts, path):
    """A Refusal when a live T3 thread or project names this clone, or a folder in it, as its workspace. Both sides
    are matched as stored and with their links resolved (a workspace stored through a link to the root counts)."""
    try:
        spaces = facts.workspaces()
    except Unreadable as ex:
        return Refusal('could not read', f'the workspaces of the T3 threads ({ex})')
    forms = {space: space for space in spaces}
    forms.update({os.path.realpath(space): space for space in spaces if os.path.realpath(space) not in forms})
    for form in dict.fromkeys((path, os.path.realpath(path))):
        named = sorted(stored for space, stored in forms.items() if space == form or space.startswith(form + '/'))
        if named:
            return Refusal('agent workspace', f'a live T3 thread or project works in {named[0]}')
    return None


def _dependency_path(path, needed, *, links=False):
    """Record the end of each leg of an absolute path, before .. or a link can hide it.
    Follow links in configured paths, but keep declining linked Git metadata.
    None when nothing is there: nobody can lose what is not there, so it holds back no other checkout. The path is still
    recorded, and keeps a checkout that would contain it. Any error but "does not exist" is raised."""
    # Also require the original spelling to work, including search permission on directories before ..
    try:
        os.stat(path)
        absent = False
    except FileNotFoundError:
        absent = True
    gone = False
    here = '/'
    pending = path.split('/')[::-1]
    followed = 0
    while pending:
        part = pending.pop()
        if part in ('', '.'):
            continue
        if part == '..':
            needed.add(here)
            here = os.path.dirname(here)
            continue
        child = os.path.join(here, part)
        try:
            mode = os.lstat(child).st_mode
        except FileNotFoundError:
            if not absent:
                raise
            gone, here = True, child
            continue
        if stat.S_ISLNK(mode):
            if not links or followed >= 40:
                raise Unreadable(f'{path}: git directory reached through a link')
            followed += 1
            needed.add(child)
            target = os.readlink(child)
            if os.path.isabs(target):
                here = '/'
            pending.extend(reversed(target.split('/')))
        else:
            if (pending or not links) and not stat.S_ISDIR(mode):
                raise Unreadable(f'{child}: not a folder')
            here = child
    needed.add(here)
    if absent and not gone:
        raise Unreadable(f'{path}: changed while it was read')
    return None if absent else here


def _configured_folder(path, needed):
    """Missing roots are optional. A dangling link anywhere on the way is not a missing root."""
    here = path
    while guard._lstat_or_none(here) is None:
        parent = os.path.dirname(here)
        if parent == here:
            raise Unreadable(f'{path}: cannot resolve parent')
        here = parent
    real = _dependency_path(here, needed, links=True)
    if real is None:
        raise Unreadable(f'{here}: a link to a missing folder')
    if not stat.S_ISDIR(os.stat(real).st_mode):
        raise Unreadable(f'{here}: not a folder')
    return real if here == path else None


def _git_pointer(path, needed, prefix=b''):
    """Read the single path in a gitfile or commondir, relative to the file's own directory."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise Unreadable(f'{path}: not a regular file')
    line = _read_whole(path).rstrip(b'\r\n')
    name = line[len(prefix) :]
    if not line.startswith(prefix) or not name or any(c in name for c in (b'\0', b'\n', b'\r')):
        raise Unreadable(f'{path}: invalid git directory')
    return _dependency_path(os.path.join(os.path.dirname(path), os.fsdecode(name)), needed)


def _common_objects(admin, needed):
    """The object store of a git folder, None when the git folder or its common folder is not there."""
    if admin is None:
        return None
    needed.add(admin)
    common = os.path.join(admin, 'commondir')
    if guard._lstat_or_none(common) is not None:
        admin = _git_pointer(common, needed)
    return None if admin is None else os.path.join(admin, 'objects')


def _object_stores(path, needed):
    """Ordinary, separate and linked checkouts, and bare repositories. No Git process per sibling."""
    dot = os.path.join(path, '.git')
    marker = guard._lstat_or_none(dot)
    if marker is not None:
        admin = dot if stat.S_ISDIR(marker.st_mode) else _git_pointer(dot, needed, b'gitdir: ')
        yield _common_objects(admin, needed)
    # A bare repository may itself use commondir, also beside a .git that leads nowhere.
    bare = guard._lstat_or_none(os.path.join(path, 'objects'))
    if (bare is not None and stat.S_ISDIR(bare.st_mode)) or (
        guard._lstat_or_none(os.path.join(path, 'HEAD')) is not None
        and any(guard._lstat_or_none(os.path.join(path, name)) is not None for name in ('refs', 'commondir', 'objects'))
    ):
        yield _common_objects(path, needed)


def _alternates(objects):
    info = os.path.join(objects, 'info')
    st = guard._lstat_or_none(info)
    if st is None:
        return
    if not stat.S_ISDIR(st.st_mode):
        raise Unreadable(f'{info}: not a directory or reached through a link')
    path = os.path.join(info, 'alternates')
    st = guard._lstat_or_none(path)
    if st is None:
        return
    if not stat.S_ISREG(st.st_mode):
        raise Unreadable(f'{path}: not a regular file')
    # Git splits on LF. Spaces are filename bytes. Decline C escapes and ambiguous quoting.
    for line in _read_whole(path).split(b'\n'):
        if not line or line.startswith(b'#'):
            continue
        if line.startswith(b'"'):
            if not line.endswith(b'"') or len(line) <= 2 or b'"' in line[1:-1] or b'\\' in line:
                raise Unreadable(f'{path}: unsupported quoted alternate')
            line = line[1:-1]
        if b'\0' in line or b'\r' in line:
            raise Unreadable(f'{path}: ambiguous alternate')
        yield os.path.join(objects, os.fsdecode(line))


def borrowed_from(cfg, strict=False):
    """Map configured entries to required paths. Keep the original name even for a sibling symlink.
    `strict`: a configured root that is not there is an error, since what its checkouts need cannot be read."""
    paths, out = {}, {}
    for repo in cfg.repos:
        for clone in repo.clones:
            needed = set()
            real = _configured_folder(clone, needed)
            if real:
                paths[clone] = real
                out[clone] = needed
    for entry in [*cfg.repos, *cfg.clone_roots, *cfg.work_roots]:
        needed = set()
        root = _configured_folder(entry.root, needed)
        if root:
            out.setdefault(entry.root, set()).update(needed)
            for name in os.listdir(root):
                path = os.path.join(root, name)
                paths.setdefault(path, path)
        elif strict:
            raise Unreadable(f'{entry.root}: a configured root that is not there')
    for user, path in paths.items():
        needed = out.setdefault(user, set())
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            path = _dependency_path(path, needed, links=True)
            if path is None:
                continue
            st = os.stat(path)
        if not stat.S_ISDIR(st.st_mode):
            continue
        seen = set()
        pending = list(_object_stores(path, needed))
        while pending:
            store = pending.pop()
            objects = None if store is None else _dependency_path(store, needed)
            if objects is not None and objects not in seen:
                seen.add(objects)
                pending.extend(_alternates(objects))
    return out


def absent_notes(cfg):
    """One line for each path a configured checkout needs that is not there, so that a person can repair or remove it.
    Empty when the paths cannot be read: each clone that is kept for that says so itself."""
    try:
        return [f'not there: {path}, which {user} needs; only a checkout that would contain it is kept for this'
                for user, needed in sorted(borrowed_from(cfg).items())
                for path in sorted(needed) if guard._lstat_or_none(path) is None]
    except (OSError, Unreadable):
        return []


def borrow_refusal(cfg, path, strict=False):
    """Keep paths needed to reach another checkout, its private and common Git directories or its objects."""
    try:
        mine = os.path.realpath(path, strict=True)
        borrowed = borrowed_from(cfg, strict)
    except (OSError, Unreadable) as ex:
        return Refusal('could not read', f'the alternates of the clones ({ex})')
    users = sorted(
        user
        for user, needed in borrowed.items()
        if user != mine and any(dep == mine or dep.startswith(mine + '/') for dep in needed)
    )
    names = some([os.path.basename(user) for user in users])
    if users:
        return Refusal('objects borrowed', f'{len(users)} checkout(s) need paths here: {names}')
    return None


def clone_finished(path, branch, head, prs, github, here):
    """What finishes the clone's branch ('' when nothing does): a pull request of this repository from the branch,
    merged or closed, whose head holds HEAD; or the remote branch its upstream names is no longer on GitHub. Raises
    Unreadable when git cannot answer."""
    if not branch:
        return ''
    rows = [(row, word) for word in ('merged', 'closed') for row in prs[word]
            if row['headRefName'] == branch and not row['isCrossRepository']]
    for row, word in rows:
        oid = row['headRefOid']
        if oid == head or (oid in here and git_code(path, 'merge-base', '--is-ancestor', head, oid) == 0):
            return f'#{row["number"]} of {github} {word}'
    upstream = git_code(path, 'config', '--local', '--get', f'branch.{branch}.merge')
    if upstream != 0:
        return ''                   # it never tracked a remote branch: "gone" cannot be told
    merge = git(path, 'config', '--local', '--get', f'branch.{branch}.merge').strip()
    remote = git(path, 'config', '--local', '--get', f'branch.{branch}.remote').strip() \
        if git_code(path, 'config', '--local', '--get', f'branch.{branch}.remote') == 0 else ''
    if remote != 'origin' or not merge.startswith('refs/heads/'):
        return ''
    if merge not in remote_refs(path, 'origin', '--heads'):
        return f'its remote branch {merge[len("refs/heads/"):]} is gone from {github}'
    return ''


def clone_answer(cfg, facts, croot, path):
    """(refusal, why, look) for one entry of a clones root: refusal None when it may go."""
    try:
        kind = tree_kind(path)
    except Unreadable as ex:
        return Refusal('could not read', str(ex)), '', None
    if kind != 'clone':
        what = ('a symbolic link' if os.path.islink(path) else 'a worktree' if kind == 'worktree'
                else 'a folder without a .git folder' if os.path.isdir(path) else 'no folder')
        return Refusal('not a clone', f'{what}: this rule takes only clones'), '', None
    try:
        fresh, what = git_fresh(path)
    except Unreadable as ex:
        return Refusal('could not read', str(ex)), '', None
    age = facts.now - fresh
    if age < cfg.clone_finished_hours * 3600:
        return Refusal(f'used under {cfg.clone_finished_hours} h ago', f'{what} changed {int(max(age, 0) // 60)} min ago '
                       '(a clone, fetch or commit may be running)'), '', None
    refusal = workspace_refusal(facts, path)
    if refusal is not None:
        return refusal, '', None
    try:
        url = origin_url(path)
        if not url:
            return Refusal('no remote', 'it has no origin: what it holds is only here'), '', None
        found = GITHUB_URL.match(url.strip())
        if found is None:
            return Refusal('no remote', 'its origin is no GitHub repository: what it has does not count as pushed'), '', None
        github = found.group(1)
        entries = worktree_list(path)
        if not entries or os.path.realpath(entries[0]['worktree']) != os.path.realpath(path) or 'bare' in entries[0]:
            raise Unreadable('worktree list: does not name this folder as expected (was it moved?)')
        others = [e['worktree'] for e in entries[1:] if e.get('locked') is not None or os.path.lexists(e['worktree'])]
        if others:
            return Refusal('worktrees hang off it', f'{len(others)}: {some([os.path.basename(o) for o in others])}'), '', None
        refusal = borrow_refusal(cfg, path)
        if refusal:
            return refusal, '', None
        head = entries[0].get('HEAD', '')
        branch = entries[0].get('branch', '')
        branch = branch[len('refs/heads/'):] if branch.startswith('refs/heads/') else ''
        if not head.strip('0'):
            return Refusal('no commit', 'HEAD has no commit: what is in it is in no commit anywhere'), '', None
        prs = facts.prs(github)
        heads = [row['headRefOid'] for word in ('merged', 'closed') for row in prs[word]]
        here = facts.present(path, heads, required=[head])
        ignored_dirs = {}
        refusal, git_dir = only_here(facts, croot, path, 'clone', github, ignored_dirs=ignored_dirs)
        if refusal is not None:
            return refusal, '', None
        finished = clone_finished(path, branch, head, prs, github, here)
    except Unreadable as ex:
        return Refusal('could not read', f'git: {ex}'), '', None
    look = guard.examine(cfg, facts, path, 'clone', ignored_dirs=ignored_dirs)
    if look.refusal is not None:
        return look.refusal, '', look
    try:
        used, what = last_used(path, git_dir, look)
    except Unreadable as ex:
        return Refusal('could not read', f'git: {ex}'), '', look
    hours = cfg.clone_finished_hours if finished else cfg.clone_used_hours
    age = facts.now - used
    if age < hours * 3600:
        return Refusal(f'used under {hours} h ago', f'{what} changed {int(max(age, 0) // 3600)} h ago'
                       + (f' ({finished})' if finished else '')), '', look
    on = f'on {branch}' if branch else 'HEAD detached'
    why = (f'{finished}, unused for {int(age // 3600)} h' if finished else f'{on}, unused for {int(age // 3600)} h') \
        + ', nothing in it that is only here'
    return None, why, look


def plan_clones(cfg, facts, plan, measure):
    for croot in cfg.clone_roots:
        names, problem = _entries(croot.root)
        if problem:
            plan.checkout(Kept(croot.root, CLONES, problem.code, problem.detail))
        for name in names or ():
            path = os.path.join(croot.root, name)
            if guard.foreign(path):
                plan.checkout(Kept(path, CLONES, "not this user's", 'skipped'))
                continue
            refusal, why, look = clone_answer(cfg, facts, croot, path)
            if refusal is not None:
                plan.checkout(Kept(path, CLONES, refusal.code, refusal.detail, guard.measure(path) if measure else None))
            else:
                plan.checkout(Item('clone', path, CLONES, why, look.size, look))


def recheck_clone(cfg, facts, item):
    for croot in cfg.clone_roots:
        if croot.root == os.path.dirname(item.path):
            refusal, why, look = clone_answer(cfg, facts, croot, item.path)
            if refusal is None:
                item.look, item.why = look, why
            return refusal
    return Refusal('not a candidate', 'no clones root in the machine file has this folder')


def plan_work_folders(cfg, facts, plan, measure):
    from . import work_folders
    work_folders.plan(cfg, facts, plan, measure)


# --- all rules ----------------------------------------------------------------------------------------------------
# The rules, by the name each one writes on what it plans: the one list of them. The disk report (report.py) needs
# a class for each (config.CLASSES), and report.test.py fails for a rule here that has none.
RULES = {'worktrees': plan_worktrees, CLONES: plan_clones, 'docker': plan_docker, 'tmp': plan_tmp, SCRATCH: plan_scratch,
         'work-folders': plan_work_folders, compress.RULE: compress.plan_compress, dedupe.RULE: dedupe.plan_dedupe, idle.RULE: idle.plan_idle,
         checkpoints.RULE: checkpoints.plan_checkpoints, pack.RULE: pack.plan_pack}
# Kinds whose step never leaves a path half gone (compress.py: the original or its checked copy is always there;
# dedupe.py: every name holds a whole file, one rename replaces a duplicate by its link, and a part is one more name
# of a file; a branch or checkpoint-refs: one atomic git update-ref step, and its repo stays), so the journal of
# deletes in progress does not name them. WORDS: what the engine says of them (plan, run, done) and NOUNS what it
# counts them as. KEEPS_CONTENT: kinds that delete no content (they are not counted as deletes).
UNJOURNALED = ('compress', 'part', 'branch', 'dedupe', 'link-part', 'pack', 'checkpoint-refs')
WORDS = {'compress': ('would compress', 'compressing', 'compressed'), 'dedupe': ('would link', 'linking', 'linked'),
         'pack': ('would pack', 'packing', 'packed')}
NOUNS = {'compress': 'file', 'part': 'part file', 'branch': 'branch', 'dedupe': 'file', 'link-part': 'link part',
         'pack': 'folder', 'checkpoint-refs': 'checkpoint repo'}
KEEPS_CONTENT = ('compress', 'dedupe', 'pack')


def plan(cfg, facts, measure=False, skip=frozenset(), progress=None):
    """What every rule wants gone (items) and what it looked at and keeps (kept). `measure` also sizes the kept.
    `skip`: the paths the journal names half deleted (engine.py)."""
    out = Plan(progress)
    out.skip = frozenset(skip)
    for planner in RULES.values():
        planner(cfg, facts, out, measure)
    out.notes += absent_notes(cfg)
    return out


def recheck(cfg, facts, item):
    """Everything about one item, read again just before its delete: None when it may still go."""
    if item.kind == 'volume':
        return recheck_volume(cfg, facts, item)
    if item.rule == pack.RULE:
        return pack.recheck(cfg, facts, item)
    if item.rule == checkpoints.RULE:
        return checkpoints.recheck(cfg, facts, item)
    if item.rule == 'work-folders':
        from . import work_folders
        return work_folders.recheck(cfg, facts, item)
    if item.kind == 'clone':
        started = clock()
        check = recheck_clone if item.rule == CLONES else recheck_tree
        refusal = check(cfg, facts, item)
        if not refusal:
            item.look.checked = started
        return refusal
    if item.kind == 'worktree':
        return recheck_tree(cfg, facts, item)
    if item.kind == 'branch':
        return recheck_branch(cfg, facts, item)
    if item.kind in ('compress', 'part'):
        return compress.recheck(cfg, facts, item)
    if item.kind in ('dedupe', 'link-part'):
        return dedupe.recheck(cfg, facts, item)
    if item.rule == idle.RULE:
        return idle.recheck(cfg, facts, item)
    if item.kind == 'session':
        if not cfg.session_parent(os.path.dirname(item.path)):
            return Refusal('not a candidate', 'not a session folder of the agent-scratch root of the machine file')
        answer = scratch_answer(cfg, facts, item.path, getattr(item, 'started', None))
        if answer is None:
            return Refusal('not a candidate', 'it changed, or the rule no longer takes it')
        item.look = answer[1]
        return answer[1].refusal
    if os.path.dirname(item.path) != cfg.tmp_root:
        return Refusal('not a candidate', 'not in the temp folder of the machine file')
    answer = tmp_answer(cfg, facts, item.path)
    if answer is None or not answer[2]:
        return Refusal('not a candidate', 'it changed, or the rule no longer takes it')
    item.look = answer[1]
    return answer[1].refusal


def delete(item):
    {'path': delete_path, 'session': delete_path, 'worktree': delete_worktree, 'clone': delete_clone, 'branch': delete_branch,
     'volume': lambda i: remove_volume(i.path), 'compress': compress.compress, 'part': compress.remove_part,
     'dedupe': dedupe.link, 'link-part': dedupe.remove_part, 'pack': pack.pack,
     'checkpoint-refs': checkpoints.delete}[item.kind](item)
