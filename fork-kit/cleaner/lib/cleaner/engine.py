"""`fork-cleaner plan` and `fork-cleaner run`.

`plan` prints what `run` would delete and what it keeps, and changes nothing: no file, no log, no lock. `run`
takes the lock, plans, and for each item reads everything about it once more (the process list, mounts, units,
pull request lists and Docker's list are read anew), then writes "deleting X" to the log and to the journal of
deletes in progress, deletes it, and writes "deleted X" (or FAILED). What could not be read is kept, and makes the
command end with exit code 1.

The journal (`<logFile>.deleting`) names each delete that started and has not ended. A run that was killed, or a
delete that failed part-way, leaves its line there; the next plan or run names that path "half deleted", never
judges or deletes it again, and says what to do. A delete git refused before it removed anything leaves no line.
"""
import fcntl, json, os, re, stat, tempfile, time

import machine_file

from . import config, rules
from .facts import Facts, Unreadable, Untouched

USAGE = ('usage: fork-cleaner plan | run | list-work ROOT [--keep GLOB]... | report [--out FILE] [--no-mark] | compare | daily [--hourly]   '
         '(fork-cleaner --help says more)')
HELP = '''fork-cleaner plan     print what a run would delete and what it keeps; changes nothing. It first checks that
                      this user can use the machine file's alert channel (exit 2 when not, saying what to fix)
fork-cleaner list-work ROOT [--keep GLOB]...   list direct work folders as TSV without changing anything
fork-cleaner run      delete it, one log line per delete
fork-cleaner report   one line: GB per class on this host, and what runs freed since the last report
                      --out FILE: append the line to FILE first; the mark moves only once it is there
                      --no-mark: leave the mark where it is (the next report counts the same deletes again)
fork-cleaner compare  what plan would delete next to what the old tools' dry runs would (cleaner.daily.compare)
fork-cleaner daily    what the timer runs: plan, report and compare (cleaner.daily.mode "compare", the default),
                      or run and report ("run", refused while a timer in cleaner.daily.oldTimers is on or unknown)
                      --hourly (the timer, every hour): in run mode, run all rules on low space, to resume, or once
                      a UTC day inside cleaner.daily.wholeRunWindow; otherwise daily checkpoints or a bounded temp batch.
                      Any failure sends an alert

What may go is decided by rules (worktrees, clones, work-folders, docker, tmp, agent-scratch) and the "cleaner" section of the
machine file; three more delete no content: compress-cold replaces cold files in the folders it names by a checked
zstd copy, dedupe turns files with the same bytes in the folders it names into hard links of one of them, and
pack-backups packs all but the newest backups into a checked .tar.zst each.
What must stay is decided by the code and cannot be turned off. Exit code: 0 done, 1 something could not be read or
deleted (it was kept), 2 wrong command, no usable machine file or (plan) an alert channel this user cannot use
(nothing was done), 3 (compare and daily only) every step worked and the compare found paths only fork-cleaner would
delete.'''
NEW = os.O_CREAT | os.O_NOFOLLOW        # the lock and the log are made when missing, and are never reached by a link
STAMP = re.compile(rb'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ')   # how every line of the cleaner's log starts
HALF = ('an earlier run stopped while deleting it, so it may be partly gone; nothing judges it again until you '
        'remove it by hand, move it away, or (to have it judged again) delete its line from {journal}')


UNREAD = ('could not read', 'half deleted')     # kept codes that make the exit code 1: named again at the end
UNREAD_NAMED = 20
# What only a hidden process keeps (rules.HIDDEN) waits for a later run: no failure, until the same path has waited on
# this many daily runs in a row. HIDDEN_FILE, in outDir, holds since when: {path: {days, last}}.
HIDDEN_DAYS = 3
HIDDEN_FILE = 'hidden-process.json'
HIDDEN_VERSION = 1


class Budget:
    """How long a run may go on starting deletes (`fork-cleaner daily`: daily.RUN_SECONDS, below the unit's
    TimeoutStartSec). Once `seconds` have passed on `clock` since it was made (planning counts: the unit's limit
    counts from its start), the run starts no new delete: the one in progress ends, then the totals, the report and
    the status are written. A run that has deleted nothing yet may still start deletes until `first` seconds (a
    slow plan still deletes something; one delete the unit's limit cuts off is finished by the journal). `left`:
    the deletes it did not start (0 when it did not stop early); `deleted`: the deletes it finished; `finished`:
    True once a run went through its whole list (it did not stop early, fail or refuse before it)."""

    def __init__(self, seconds, clock=time.monotonic, first=None):
        self.seconds, self.clock = seconds, clock
        start = clock()
        self.end, self.first_end = start + seconds, start + max(seconds, seconds if first is None else first)
        self.left, self.deleted, self.finished = 0, 0, False

    def over(self):
        now = self.clock()
        return now >= self.end and (self.deleted > 0 or now >= self.first_end)


class Busy(Exception):
    """Another run holds the lock."""


class LogError(Exception):
    """The log or the journal could not be written: the run stops, because no delete may go unlogged."""


class ForeignLog(Exception):
    """`logFile` names a file the cleaner did not make: it is never written to or cut down."""


def log_problem(fd=None, path=None):
    """Why the file at `fd` (or `path`) is not a log of the cleaner's; None when it is, or when it is not there yet
    (path) or empty. The cleaner's log is a regular file of the user's own whose first line starts with a time."""
    try:
        st = os.fstat(fd) if fd is not None else os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as ex:
        return ex.strerror
    if not stat.S_ISREG(st.st_mode):
        return 'not a regular file'
    if st.st_uid != os.getuid():
        return 'another owner'
    if st.st_size == 0:
        return None
    try:
        if fd is not None:
            first = os.pread(fd, 32, 0)
        else:
            rd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                first = os.read(rd, 32)
            finally:
                os.close(rd)
    except OSError as ex:
        return ex.strerror
    return None if STAMP.match(first) else 'its first line is not a line of the cleaner\'s log'


human = rules.human


def sized(things):
    """The sizes of items or kept entries, added up; Docker does not tell the size of a volume."""
    known = [t.size for t in things if t.size is not None]
    if len(known) == len(things):
        return human(sum(known))
    return f'{human(sum(known))} and {len(things) - len(known)} of unknown size' if known else human(None)


def count(n, word):
    return f'{n} {word}' if n == 1 else f'{n} {word}es' if word.endswith(('ch', 'sh', 's', 'x')) else f'{n} {word}s'


def one_line(text):
    return text.replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r') if ('\n' in text or '\r' in text) else text


class Log:
    """The lock that makes `run` one at a time, and the log it appends to. Both are private to the user."""

    def __init__(self, cfg):
        self.cfg = cfg
        problem = log_problem(path=cfg.log_file)        # before anything is made next to a file that is not the log
        if problem is not None:
            raise ForeignLog(problem)
        os.makedirs(os.path.dirname(cfg.log_file), mode=0o700, exist_ok=True)
        self.lock = os.open(cfg.lock_file, os.O_RDWR | NEW, 0o600)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.fd = os.open(cfg.log_file, os.O_RDWR | os.O_APPEND | NEW | os.O_NONBLOCK, 0o600)
        except BlockingIOError:
            os.close(self.lock)
            raise Busy() from None
        except OSError:
            os.close(self.lock)
            raise
        problem = log_problem(fd=self.fd)
        if problem is not None:
            os.close(self.fd)
            os.close(self.lock)
            raise ForeignLog(problem)

    def write(self, line):
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        try:
            os.write(self.fd, f'{stamp} {line}\n'.encode('utf-8', 'surrogateescape'))
        except OSError as ex:
            raise LogError(f'the log {self.cfg.log_file}: {ex.strerror}') from None

    def close(self):
        """Keeps the newest lines when the log grew past its limit, then lets the lock go."""
        try:
            os.lseek(self.fd, 0, os.SEEK_SET)
            with os.fdopen(self.fd, 'rb') as f:
                lines = f.read().splitlines(keepends=True)
            if len(lines) > self.cfg.log_lines:
                fd, new = tempfile.mkstemp(dir=os.path.dirname(self.cfg.log_file), prefix='cleaner.log.')
                with os.fdopen(fd, 'wb') as f:
                    f.writelines(lines[-self.cfg.log_lines:])
                os.replace(new, self.cfg.log_file)
        except OSError:
            pass                        # a log that could not be trimmed is still a log
        finally:
            os.close(self.lock)


# --- the journal of deletes in progress ---------------------------------------------------------------------------
def read_journal(cfg):
    """The deletes an earlier run started and did not end, as dicts (kind, path, rule, at). Raises Unreadable when
    the journal is there but cannot be read in full."""
    try:
        fd = os.open(cfg.journal_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    except OSError as ex:
        raise Unreadable(f'{cfg.journal_file}: {ex.strerror}') from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Unreadable(f'{cfg.journal_file}: not a regular file')
        with os.fdopen(fd, 'rb') as f:
            fd = None
            text = f.read().decode('utf-8', 'surrogateescape')
    except OSError as ex:
        raise Unreadable(f'{cfg.journal_file}: {ex.strerror}') from None
    finally:
        if fd is not None:
            os.close(fd)
    entries = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            entry = None
        if not (isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ('kind', 'path', 'rule'))):
            raise Unreadable(f'{cfg.journal_file}: a line it cannot use: {line[:80]!r}')
        entries.append(entry)
    return entries


def write_journal(cfg, entries):
    """Writes the whole journal anew (a new file put in place, so it is never half written); no file when empty.
    Raises LogError when it cannot."""
    try:
        if not entries:
            try:
                os.unlink(cfg.journal_file)
            except FileNotFoundError:
                pass
            return
        fd, new = tempfile.mkstemp(dir=os.path.dirname(cfg.journal_file), prefix='cleaner.journal.')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8', errors='surrogateescape') as f:
                f.writelines(json.dumps(entry) + '\n' for entry in entries)
                f.flush()
                os.fsync(f.fileno())
            os.replace(new, cfg.journal_file)
        except BaseException:
            try:
                os.unlink(new)
            except OSError:
                pass
            raise
    except OSError as ex:
        raise LogError(f'the journal {cfg.journal_file}: {ex.strerror}') from None


def half_deleted(cfg, entries, facts=None):
    """(kept, left, finish): a Kept for each path a delete started on that is still there, the journal lines still
    true, and the items to finish. A volume, or a path that is gone, has nothing left to name. An agent session's
    scratch folder and a temp entry are judged again (rules.finish): when every check passes for what is left, the
    run finishes the delete; otherwise it is kept as half deleted, with the reason."""
    kept, left, finish = [], [], []
    for entry in entries:
        if entry['kind'] == 'volume' or not os.path.lexists(entry['path']):
            continue
        left.append(entry)
        again = rules.finish(cfg, facts, entry) if facts is not None else None
        if isinstance(again, rules.Item):
            finish.append(again)
            continue
        why = f'{again.code}: {again.detail}; ' if again is not None else ''
        if again is not None and again.code == rules.HIDDEN:    # only that stops the finish: it waits, as a whole one
            kept.append(rules.Kept(entry['path'], entry['rule'], rules.HIDDEN,
                                   f'half deleted since {entry.get("at", "?")}, {again.detail}'))
            continue
        kept.append(rules.Kept(entry['path'], entry['rule'], 'half deleted',
                               f'since {entry.get("at", "?")}: {why}' + HALF.format(journal=cfg.journal_file)))
    return kept, left, finish


# --- deleting -----------------------------------------------------------------------------------------------------
def show_planned(item, out):
    would = rules.WORDS[item.kind][0] if item.kind in rules.WORDS else 'would delete'
    out(f'{would} {item.label} ({human(item.size)}, {item.rule}: {item.why})')
    look = item.look
    for name, size in (look.keep_first if look is not None else ()):
        out(f'  would keep first {item.path}/{name} ({human(size)})')
    for name, size in (look.keep_named if look is not None else ()):
        out(f'  would name only {item.path}/{name} ({human(size)}, too large to copy)')


def delete_all(cfg, facts, items, really, out, log=None, journal=None, budget=None):
    """Goes through the plan's items; returns how many deletes failed. Each item gets `done`: deleted, refused or
    failed (None in a plan), or left (a run whose `budget` ran out before it: never started, so nothing of it is
    gone, and the next run plans it again). `journal` is the list of journal lines to keep (a run only). A run that
    gets through the whole list marks the budget `finished`."""
    failed = 0
    for item in sorted(items, key=lambda i: i.label):
        if really and budget is not None and (budget.left or budget.over()):
            item.done = 'left'
            budget.left += 1
            continue
        if not really:
            show_planned(item, out)
            continue
        _, doing, done = rules.WORDS.get(item.kind, ('would delete', 'deleting', 'deleted'))
        journaled = item.kind not in rules.UNJOURNALED
        facts.forget()                  # the last check reads the machine anew, not what the plan saw
        refusal = rules.recheck(cfg, facts, item)
        if refusal is not None:
            item.done, item.refusal = 'refused', refusal
            out(f'REFUSED {item.label} ({item.rule}: {refusal.code}{": " + refusal.detail if refusal.detail else ""})')
            continue
        told = f'{item.label} ({human(item.size)}, {item.rule}: {item.why})'   # as the last check saw it (a branch's commit)
        if item.kind == 'session':
            # Keep first: what is worth keeping is copied out and read back before anything is deleted. A copy
            # that fails keeps the folder whole.
            try:
                kept = rules.keep_first(cfg, item)
            except rules.KeepFirstError as ex:
                failed += 1
                item.done = 'failed'
                out(f'FAILED {item.label} ({item.rule}: keep first: {ex}): nothing deleted')
                continue
            if kept is not None:
                out(f'kept first {item.path}: {kept}')
            # The copy took a while: is the session still gone? Read anew right before the first unlink.
            facts.forget()
            item.look.checked = rules.clock()           # a file changed after this stops the delete (_clear)
            refusal = rules.session_alive(cfg, facts, item.path, item.look)
            if refusal is not None:
                item.done, item.refusal = 'refused', refusal
                out(f'REFUSED {item.label} ({item.rule}: {refusal.code}{": " + refusal.detail if refusal.detail else ""})')
                continue
        log.write(one_line(f'{doing} {told}'))           # a failed write stops the run before the delete
        # A delete an earlier run began (a session folder it finishes now) keeps its first line until it is done.
        prior = [e for e in journal if e['kind'] == item.kind and e['path'] == item.path] if journaled else []
        entry = prior[0] if prior else {'kind': item.kind, 'path': item.path, 'rule': item.rule,
                                        'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        if journaled and not prior:
            journal.append(entry)
            write_journal(cfg, journal)
        try:
            rules.delete(item)
        except (OSError, Unreadable) as ex:
            failed += 1
            item.done = 'failed'
            gone = item.kind != 'volume' and not os.path.lexists(item.path)
            if not journaled:
                pass                    # its step leaves nothing half gone (rules.UNJOURNALED)
            elif gone or (isinstance(ex, Untouched) and not prior):
                journal.remove(entry)   # nothing was removed, or all of it was: nothing is half gone
                write_journal(cfg, journal)
            out(f'FAILED {item.label} ({item.rule}: {ex})' + (' (half deleted: see the next plan)' if entry in journal else ''))
            continue
        if journaled:
            journal.remove(entry)
            write_journal(cfg, journal)
        item.done = 'deleted'
        if budget is not None:
            budget.deleted += 1
        out(f'{done} {getattr(item, "result", None) or told}')
    if really and budget is not None and not budget.left:
        budget.finished = True
    return failed


def _compressed(items, really):
    """What compressing these frees: after a run, what it freed; in a plan, their size and the estimate."""
    if really:
        return f'{sized(items)} freed'
    guesses = [item.estimate for item in items if getattr(item, 'estimate', None) is not None]
    about = human(sum(guesses)) + ('' if len(guesses) == len(items) else ' and more') if guesses else 'size not known'
    return f'{sized(items)}, frees about {about}'


def _groups(things, key):
    groups = {}
    for thing in things:
        groups.setdefault(key(thing), []).append(thing)
    return sorted(groups.items())


def _waiting(cfg, hidden, looked_at, day, keep):
    """{path: on how many daily runs in a row it has now waited for a hidden process} for the paths `hidden`.
    Counted in days, so a second run of the day (the hourly temp batch, a retry) adds nothing. A path seen without a
    hidden process starts again at none; one this run did not look at (`looked_at`) keeps its count. `keep`: writes
    the counts (raises OSError). No file, a broken one or another version's counts as none: the count starts now."""
    from . import daily
    stored = daily.read_status(cfg, HIDDEN_FILE)
    paths = stored.get('paths') if stored.get('version') == HIDDEN_VERSION else None
    before = {path: entry for path, entry in (paths if isinstance(paths, dict) else {}).items()
              if isinstance(entry, dict) and type(entry.get('days')) is int and entry['days'] > 0}
    now = {path: entry for path, entry in before.items() if not looked_at(path)}
    for path in hidden:
        entry = before.get(path)
        days = 1 if entry is None else entry['days'] + (entry.get('last') != day)
        now[path] = {'days': days, 'last': day}
    if keep and now != before:
        os.makedirs(cfg.daily_dir, mode=0o700, exist_ok=True)
        daily.write_json(cfg.daily_dir, HIDDEN_FILE, {'version': HIDDEN_VERSION, 'paths': now})
    return {path: now[path]['days'] for path in hidden}


def _execute(cfg, facts, really, say, log, budget=None, checkpoints_only=False, temp_only=False, day=None):
    def out(line):
        line = one_line(line)
        say(line)
        if log is not None:
            log.write(line)

    printed = set()

    def show_kept(kept):
        shown = f'docker volume {kept.path}' if kept.rule == 'docker' and kept.path != 'docker' else kept.path
        say(one_line(f'kept {shown} ({kept.rule}: {kept.code}{": " + kept.detail if kept.detail else ""})'))

    def progress(result):
        if isinstance(result, rules.Kept):
            show_kept(result)
        else:
            show_planned(result, out)
        printed.add(result)

    try:
        entries = read_journal(cfg)
    except Unreadable as ex:
        if really:
            out(f'stopped: the journal of deletes in progress cannot be read ({ex}): nothing deleted')
            return 1
        say(one_line(f'kept everything an earlier run may have half deleted (could not read: {ex})'))
        entries, unread_journal = [], True
    else:
        unread_journal = False
    if checkpoints_only:
        # Never resume another rule's partial deletes or rewrite its journal on a healthy disk.
        half, journal, finish = [], entries, []
        halves = {entry['path'] for entry in entries}
        plan = rules.Plan()
        rules.checkpoints.plan_checkpoints(cfg, facts, plan, measure=not really)
    else:
        pending = [e for e in entries if not temp_only or e['rule'] in rules.FINISH]
        half, journal, finish = half_deleted(cfg, pending, facts)
        if temp_only:
            journal += [e for e in entries if e['rule'] not in rules.FINISH]
        if really and journal != entries:
            write_journal(cfg, journal)
        halves = {kept.path for kept in half} | {item.path for item in finish}
        if temp_only:
            halves.update(e['path'] for e in journal)
            plan = rules.Plan()
            plan.skip = halves
            # Reserve time for both planners and the fresh checks before deletion.
            plan.temp_deadline = time.monotonic() + budget.seconds / 4
            rules.plan_tmp(cfg, facts, plan, measure=False)
            plan.temp_deadline += budget.seconds / 4
            rules.plan_scratch(cfg, facts, plan, measure=False)
        else:
            plan = rules.plan(cfg, facts, measure=not really, skip=halves,
                              progress=None if really or unread_journal else progress)
        plan.items += finish
    if unread_journal:              # a plan only: anything may be half deleted, so nothing would be deleted
        plan.kept += [rules.Kept(item.label, item.rule, 'could not read', 'the journal of deletes in progress cannot '
                                 'be read, and it may name this as half deleted', item.size)
                      for item in plan.items if item.kind != 'volume']
        plan.items = [item for item in plan.items if item.kind == 'volume']
    plan.items = [item for item in plan.items if item.kind == 'volume' or item.path not in halves or item in finish]
    plan.kept = [kept for kept in plan.kept if kept.rule == 'docker' or kept.path not in halves] + half
    for kept in sorted(plan.kept, key=lambda k: (k.rule, k.path)):
        if kept not in printed:
            show_kept(kept)
    for note in plan.notes:
        say(one_line(note))
    remaining = [i for i in plan.items if i not in printed] if printed else plan.items
    failed = delete_all(cfg, facts, remaining, really, out, log, journal, budget)
    if really:
        for after in plan.after:
            problem = after()
            if problem is not None:
                out(problem)

    refused = [item for item in plan.items if item.done == 'refused']
    done = [item for item in plan.items if item.done == ('deleted' if really else None)]
    gone = [item for item in done if item.kind not in rules.KEEPS_CONTENT]
    packed = [item for item in done if item.kind == 'compress']
    linked = [item for item in done if item.kind == 'dedupe']
    verb = 'deleted' if really else 'would delete'
    for (rule, kind), group in _groups(done, lambda i: (i.rule, i.kind)):
        words = rules.WORDS.get(kind, ('would delete', 'deleting', 'deleted'))
        say(f'  {rule}: {words[2] if really else words[0]} {count(len(group), rules.NOUNS.get(kind, kind))} '
            f'({_compressed(group, really) if kind == "compress" else sized(group)})')
        first = [size for item in group for _, size in (item.look.keep_first if item.look is not None else ())]
        if first:
            say(f'  {rule}: {"kept" if really else "would keep"} first {count(len(first), "file")} ({human(sum(first))}) '
                f'in {cfg.keep_archive}')
    for (rule, kind), group in _groups([i for i in plan.items if i.done == 'failed'], lambda i: (i.rule, i.kind)):
        say(f'  {rule}: failed {count(len(group), rules.NOUNS.get(kind, kind))} ({sized(group)})')
    for (rule, code), group in _groups(plan.kept, lambda k: (k.rule, k.code)):
        say(f'  {rule}: kept {len(group)} ({sized(group)}): {code}')
    for (rule, code), group in _groups(refused, lambda i: (i.rule, i.refusal.code)):
        say(f'  {rule}: kept {len(group)} ({sized(group)}): {code} (at the last check before the delete)')
    left = [item for item in plan.items if item.done == 'left']
    for (rule, kind), group in _groups(left, lambda i: (i.rule, i.kind)):
        say(f'  {rule}: left {count(len(group), rules.NOUNS.get(kind, kind))} ({sized(group)}) for the next run')
    if left:
        out(f'stopped early: the time budget ({budget.seconds / 60:.0f} min) ran out; {count(len(left), "delete")} '
            'not started, left for the next run')
    kept = len(plan.kept) + len(refused)
    out(f'total: {verb} {len(gone)} ({sized(gone)})'
        + (f', {"compressed" if really else "would compress"} {len(packed)} ({_compressed(packed, really)})' if packed else '')
        + (f', {"linked" if really else "would link"} {len(linked)} ({sized(linked)}{" freed" if really else ""})' if linked else '')
        + f', kept {kept}' + (f', failed {failed}' if really else '') + (f', left {len(left)}' if left else ''))

    unread = [k for k in plan.kept if k.code in UNREAD]
    unread += [rules.Kept(item.label, item.rule, item.refusal.code, item.refusal.detail) for item in refused
               if item.refusal.code == 'could not read']
    hidden = {k.path: k for k in plan.kept if k.code == rules.HIDDEN}
    hidden.update((item.path, rules.Kept(item.label, item.rule, item.refusal.code, item.refusal.detail))
                  for item in refused if item.refusal.code == rules.HIDDEN)
    unwritten = False
    if not checkpoints_only:            # that run looks at no folder a process could work in
        seen = {k.path for k in plan.kept} | {item.path for item in plan.items}
        today = day or time.strftime('%Y-%m-%d', time.gmtime(facts.now))
        try:
            waited = _waiting(cfg, hidden, lambda path: not temp_only or path in seen or not os.path.lexists(path),
                              today, keep=really or day is not None)
        except OSError as ex:
            unwritten, waited = True, {}
            out(f'fork-cleaner: could not keep {HIDDEN_FILE} in {cfg.daily_dir} ({ex.strerror}): a process that stays '
                'hidden would not be noticed')
        later = []
        for path, kept in hidden.items():
            days = waited.get(path, 1)
            kept = rules.Kept(kept.path, kept.rule, kept.code, f'{kept.detail}; daily run {days} in a row')
            (unread if days >= HIDDEN_DAYS else later).append(kept)
        if later:
            say(f'left for a later run: {count(len(later), "path")}, a process hides what it works in (a failure '
                f'from daily run {HIDDEN_DAYS} in a row):')
            _name(later, say)
    # The exit code is 1 for these: each one is named here once more, at the end, so a reader of a long plan (or
    # of `fork-cleaner compare`, or the daily alert) does not have to find them among every kept line.
    if unread:
        say(f'exit 1: {count(len(unread), "path")} could not be read or {"is" if len(unread) == 1 else "are"} half deleted:')
        _name(unread, say)
    return 1 if unread_journal or unread or failed or unwritten else 0


def _name(keeps, say):
    """The lines of a list at the end of a plan or run: the first UNREAD_NAMED paths, each with its rule and why."""
    for kept in sorted(keeps, key=lambda k: (k.rule, k.path))[:UNREAD_NAMED]:
        say(one_line(f'  {kept.path} ({kept.rule}: {kept.code}{": " + kept.detail if kept.detail else ""})'))
    if len(keeps) > UNREAD_NAMED:
        say(f'  ... and {len(keeps) - UNREAD_NAMED} more (their kept lines above)')


def execute(cfg, facts, really, say=print, budget=None, *, checkpoints_only=False, day=None, temp_only=False):
    """One plan (really=False) or one run. Returns the exit code. `budget` (a Budget, a run only): when it runs out,
    the run starts no new delete and says what it left (budget.left); stopping early is no failure."""
    if not really:
        problem = log_problem(path=cfg.log_file)
        if problem is not None:
            say(f'fork-cleaner: logFile {cfg.log_file} is not the cleaner\'s log ({problem}): a run would refuse it')
            return 2  # log
    try:
        log = Log(cfg) if really else None
    except Busy:
        say(f'fork-cleaner: another run holds {cfg.lock_file}: nothing deleted')
        return 1
    except ForeignLog as ex:
        say(f'fork-cleaner: logFile {cfg.log_file} is not the cleaner\'s log ({ex}): nothing deleted, nothing written')
        return 2
    except OSError as ex:
        say(f'fork-cleaner: cannot open the log {cfg.log_file} or its lock ({ex.strerror}): nothing deleted')
        return 1
    try:
        if temp_only:
            from . import daily
            try:
                # A crash can drop the number of entries below the trigger before the cursors are saved.
                daily.write_json(cfg.daily_dir, 'temp-batch.json', {'pending': True})
                code = _execute(cfg, facts, really, say, log, budget, temp_only=True, day=day)
                daily.write_json(cfg.daily_dir, 'temp-batch.json', {'pending': bool(budget.left)})
                return code
            except OSError as ex:
                say(f'fork-cleaner: could not record temp progress ({ex.strerror})')
                return 1
        code = _execute(cfg, facts, really, say, log, budget, checkpoints_only, day=day)
        if really and cfg.checkpoint_repos and not code and not (budget and budget.left):
            # Record both full and checkpoint-only runs under the run lock. Plans and partial runs never count.
            from . import daily
            try:
                os.makedirs(cfg.daily_dir, mode=0o700, exist_ok=True)
                day = day or time.strftime('%Y-%m-%d', time.gmtime(facts.now))
                daily.write_json(cfg.daily_dir, daily.CHECKPOINT_FILE, {'day': day})
            except OSError as ex:
                say(f'fork-cleaner: could not record checkpoint retention ({ex.strerror})')
                return 1
        return code
    except LogError as ex:
        say(f'fork-cleaner: stopped, cannot write {ex}: nothing more deleted')
        return 1
    finally:
        if log is not None:
            log.close()


def main(argv, say=print):
    if argv == ['--help']:
        say(HELP)
        return 0
    command, options = (argv[0] if argv else None), list(argv[1:])
    out, mark = None, True
    if command == 'report':
        while options:
            option = options.pop(0)
            if option == '--no-mark':
                mark = False
            elif option == '--out' and options and options[0].startswith('/') and out is None:
                out = os.path.normpath(options.pop(0))
            else:
                say(USAGE)
                return 2
    hourly = command == 'daily' and options == ['--hourly']
    if hourly:
        options = []
    if command == 'list-work' and options and len(options) % 2 and all(o == '--keep' for o in options[1::2]):
        from . import work_folders
        root = config.WorkRoot(options[0], options[2::2])
        options = []
    elif command == 'list-work':
        say(USAGE)
        return 2
    if command not in ('list-work', 'plan', 'run', 'report', 'compare', 'daily') or options:
        say(USAGE)
        return 2
    if os.geteuid() == 0:
        # As root `~` is root's home, so the must-keep paths would not name the user's agent folders.
        say('fork-cleaner: refuses to run as root; run it as the user whose files it cleans')
        return 2  # root
    if command == 'list-work':
        return _with_config(say, lambda cfg: work_folders.listing(cfg, Facts(cfg), root, say))
    if command == 'daily':
        from . import daily         # a failed daily run alerts, a machine file it cannot use too
        if os.environ.get(daily.QUEUED_ENV):
            return _with_config(say, lambda cfg: daily.daily(cfg, say, hourly=hourly))
        memory = daily.Memory()     # outDir, once the machine file is read: one alert per failure, not one an hour
        return daily.alerting(lambda tell: _with_config(tell, lambda cfg: daily.daily(cfg, tell, hourly=hourly,
                                                                                      memory=memory,
                                                                                      queue=daily.queue_run)),
                              say, memory=memory)
    if command == 'plan':
        from . import daily         # the alert channel the daily run needs: said now, not at 3 am
        problems = daily.channel_problems()
        if problems:
            for problem in problems:
                say(f'fork-cleaner: alert channel: {problem}')
            say('fork-cleaner: the machine file\'s alert channel cannot be used by this user, so a failed daily run '
                'would not be heard: fix the above (fork-kit/common/README.md, The alert channel): nothing planned')
            return 2  # alert channel
    return _with_config(say, lambda cfg: _command(cfg, command, out, mark, say))


def _with_config(say, then):
    try:
        cfg = config.load()
    except machine_file.MachineFileError as ex:
        say(f'fork-cleaner: {ex}')
        return 2  # config
    return then(cfg)


def _command(cfg, command, out, mark, say):
    if command == 'report':
        from . import report        # report.py, compare.py and daily.py build on this module
        return report.report(cfg, say, out=out, mark=mark)
    if command == 'compare':
        from . import compare
        return compare.compare(cfg, Facts(cfg), say)
    return execute(cfg, Facts(cfg), command == 'run', say)
