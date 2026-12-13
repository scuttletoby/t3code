#!/usr/bin/env python3
"""Resumable batches (fork-ci resumable-batch; config, result format and usage: README.md next to this file): runs a
long list of checks part by part, keeps every finished part, and after a stop runs only what is missing.

  python3 -I resumable_batch.py run    --config FILE --state DIR [--scratch DIR] [--stop-after MINUTES] \
      [--report FILE] [--summary FILE] [--github-output FILE]
  python3 -I resumable_batch.py status --config FILE --state DIR [--report FILE] [--summary FILE] [--github-output FILE]

The config names the parts, the cases of each part and six versions (KEY_PARTS). A part's key is the hash of those
versions and of the command; a stored result counts only under the part's key of now. `status` runs no case.

Every case is in exactly one group:
- settled, surviving: it has a result under the key of now; the config's `outcomes` says which word is which;
- stale: its only result is for another key, so it is not counted;
- unknown: no usable result (not run yet, the command failed, or a word `outcomes` does not name).

State: DIR/part-<hash of the id>.json, one file per part, written to a temporary name and renamed, so a file is whole
or not there. Only this process writes there. One run at a time holds the state folder and the checkout, with flocks
that a killed run's command keeps (Store.locked); such a command is ended by the next run (take). While commands run,
the checkout has a MARK of what its versions were and of the commit, inside the .git folder where the next
actions/checkout does not clean, so an edit that a stopped command left is never taken for the source (left_changed). An
unreadable file, or one of another format, is no result. Scratch: each part gets an empty folder that is removed when
the part ends; what a killed run left is removed by the next run on the machine (make_scratch). The report holds no
times and nothing about which run did what, so an interrupted batch that was resumed writes the same bytes as one that
never stopped.

Exit: 0 every case is settled or surviving (survivors are a number to read, not a failure); 1 some are stale or
unknown; 2 bad config or use, or a checkout that a stopped command left changed; 75 another run holds the state or the
checkout; 128+N stopped by signal N. After a 2 or 75 there is no report file, also not an earlier one.
"""
import argparse, contextlib, errno, fcntl, glob, hashlib, json, os, re, shutil, signal, stat, subprocess, sys
import tempfile, time

FORMAT = 'fork-ci-resumable-batch/1'
KEY_PARTS = ('source', 'tests', 'inputs', 'runtime', 'tool', 'rubric')
GROUPS = ('settled', 'surviving', 'stale', 'unknown')
CONFIG_KEYS = {'version', 'run', 'key', 'outcomes', 'parts', 'scratch_mb', 'part_minutes'}
SCRATCH_MB = 2048         # the default bound of one part's scratch folder
MAX_RESULT = 64 << 20     # bytes of a result read from the command
TERM_GRACE_S = 2.0        # SIGTERM to SIGKILL: a cancelled GitHub job has 10 s in all
MARK = '.resumable-batch-running.json'   # in the checkout's .git folder (mark_path)
SUMMARY_ROWS = 50         # cases of one group listed in the job summary; the report has all
BUSY = 75


class Bad(Exception):
    """A config or use this cannot run with: exit 2."""


def log(msg):
    print(f'resumable_batch: {line(msg)}', file=sys.stderr, flush=True)


def line(text):
    """One line of printable text: ids and outcomes reach the log and the summary."""
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in str(text)).split())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def need(ok, why):
    if not ok:
        raise Bad(why)


def is_text(v):   # printable: an id is an environment variable, a log line and a row of the summary
    return isinstance(v, str) and v.strip() != '' and v.isprintable()


def is_texts(v):
    return isinstance(v, list) and v != [] and all(is_text(x) for x in v)


def is_command(v):
    return is_texts(v[:1] if isinstance(v, list) else v) and all(isinstance(x, str) and '\0' not in x for x in v)


def is_amount(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1e9


# --- the config and the keys ---

def check_version(where, spec):
    need(isinstance(spec, dict) and len(spec) == 1, f'{where} must be one of {{"files"}}, {{"value"}}, {{"command"}}')
    (kind, v), = spec.items()
    if kind == 'value':
        need(is_text(v), f'{where}: value must be text (write "none" for a version this batch does not have)')
    elif kind == 'command':
        need(is_command(v), f'{where}: command must be a list of texts')
    else:
        need(kind == 'files' and is_texts(v), f'{where}: files must be a list of patterns')
        need(any(not p.startswith('!') for p in v), f'{where}: files has only ! patterns')
        for p in v:
            bare = p.removeprefix('!')
            need(not os.path.isabs(bare) and '..' not in bare.split('/'), f'{where}: {p!r} leaves the working directory')


def load_config(path):
    try:
        with open(path, encoding='utf-8') as f:
            c = json.load(f)
    except (OSError, ValueError) as e:
        raise Bad(f'config {path}: {e}')
    need(isinstance(c, dict) and c.get('version') == 1, 'config: version must be 1')
    need(set(c) <= CONFIG_KEYS, f'config: unknown keys {sorted(set(c) - CONFIG_KEYS)}')
    need(is_command(c.get('run')), 'config: run must be the command as a list of texts')
    need(isinstance(c.get('key'), dict) and set(c['key']) == set(KEY_PARTS),
         f'config: key must name exactly {", ".join(KEY_PARTS)}')
    for name, spec in c['key'].items():
        check_version(f'config: key.{name}', spec)
    words = c.get('outcomes')
    need(isinstance(words, dict) and words and set(words.values()) <= {'settled', 'surviving'},
         'config: outcomes must map each word to "settled" or "surviving" (any other word is unknown)')
    for k in ('scratch_mb', 'part_minutes'):
        need(k not in c or is_amount(c[k]), f'config: {k} must be a number over 0')
    need(isinstance(c.get('parts'), list) and c['parts'], 'config: parts must be a list with at least one part')
    seen = set()
    for p in c['parts']:
        need(isinstance(p, dict) and is_text(p.get('id')) and set(p) <= {'id', 'cases', 'key'},
             'config: a part is {"id", "cases"} and optionally "key"')
        need(p['id'] not in seen, f'config: two parts have the id {p["id"]!r}')
        seen.add(p['id'])
        need(is_texts(p.get('cases')) and len(set(p['cases'])) == len(p['cases']),
             f'config: part {p["id"]!r}: cases must be a list of different ids, at least one')
        own = p.setdefault('key', {})
        need(isinstance(own, dict) and set(own) <= set(KEY_PARTS), f'config: part {p["id"]!r}: unknown names in key')
        for name, spec in own.items():
            check_version(f'config: part {p["id"]!r}: key.{name}', spec)
    return c


class Versions:
    """Turns a version of the config into its hash. A file is read again only when its stat changed, a command runs
    again only after `again`."""

    def __init__(self):
        self.files, self.commands = {}, {}

    def again(self):
        """The next look runs the commands again: their output may have moved like a file."""
        self.commands.clear()

    def file(self, path):
        st = os.stat(path)
        at = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if self.files.get(path, (None,))[0] != at:
            with open(path, 'rb') as f:
                self.files[path] = (at, hashlib.file_digest(f, 'sha256').hexdigest())
        return self.files[path][1]

    def of(self, spec):
        (kind, v), = spec.items()
        if kind == 'value':
            return digest(['value', v])
        if kind == 'command':
            return self.commands.get(tuple(v)) or self.commands.setdefault(tuple(v), self.command(v))
        files = self.matched(v)
        need(files, f'key: the ! patterns leave no file of {v}')
        return digest(['files', [[p, files[p]] for p in sorted(files)]])

    def matched(self, patterns, strict=True):
        """{path: hash} of the files that the patterns name."""
        found = set()
        for pattern in patterns:   # in order, as in .gitignore: a later pattern adds to or takes from the earlier ones
            hits = {os.path.normpath(p) for p in glob.glob(pattern.removeprefix('!'), recursive=True, include_hidden=True)
                    if os.path.isfile(p) and not os.path.basename(p).startswith(MARK)}
            if pattern.startswith('!'):
                found -= hits
            else:
                need(hits or not strict, f'key: no file matches {pattern!r}')   # a renamed folder must not become an empty version
                found |= hits
        try:
            return {p: self.file(p) for p in found}
        except OSError as e:
            raise Bad(f'key: {e}')

    @staticmethod
    def command(argv):
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError as e:
            raise Bad(f'key: {argv[0]}: {e}')
        need(r.returncode == 0 and r.stdout.strip(), f'key: {argv} gave exit {r.returncode} and {len(r.stdout)} bytes')
        return digest(['command', hashlib.sha256(r.stdout).hexdigest()])


def versions_of(config, part, versions):
    """The part's six hashes, and the command as a seventh: another command is another check."""
    return {**{n: versions.of(part['key'].get(n, config['key'][n])) for n in KEY_PARTS}, 'run': digest(config['run'])}


def changed(old, new):
    return [n for n in new if old.get(n) != new[n]]


# --- the stored results ---

def write_atomic(path, text, prefix='.tmp-'):
    """text at path, or what was there before: never a half-written file, also after a power cut."""
    folder = os.path.dirname(path) or '.'
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=prefix)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    d = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(d)
    finally:
        os.close(d)


def read_json(path, limit=None):
    """(value, None), or (None, why not). A FIFO, a device or a symlink in the result's place is never followed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return None, 'not a file'
            if limit and st.st_size > limit:
                return None, f'over {limit >> 20} MiB'
            return json.loads(f.read()), None
    except FileNotFoundError:
        return None, 'no file'
    except (OSError, ValueError, RecursionError) as e:
        return None, line(e)


def cases_ok(cases):
    return isinstance(cases, dict) and all(isinstance(v, dict) and is_text(v.get('outcome')) for v in cases.values())


class Store:
    def __init__(self, folder):
        self.folder = folder

    def path(self, part_id):
        return os.path.join(self.folder, f'part-{hashlib.sha256(part_id.encode()).hexdigest()[:32]}.json')

    def read(self, part_id):
        """({'versions', 'cases'}, None), (None, None) when there is none, or (None, why it is unusable)."""
        data, why = read_json(self.path(part_id))   # no limit: a result is stored larger than the command wrote it
        if data is None and why == 'no file':
            return None, None
        if why is None and not (isinstance(data, dict) and data.get('format') == FORMAT and data.get('part') == part_id
                                and isinstance(data.get('versions'), dict) and cases_ok(data.get('cases'))):
            why = 'another format'
        return (None, f'its stored result is unusable ({why})') if why else (data, None)

    def write(self, part_id, versions, cases):
        write_atomic(self.path(part_id), json.dumps(
            {'format': FORMAT, 'part': part_id, 'versions': versions, 'cases': cases}, sort_keys=True, indent=1) + '\n')

    def retired(self, config):
        """Stored results of parts the config no longer has: counted in the log, never deleted here (a wrong config
        must not cost finished work)."""
        mine = {self.path(p['id']) for p in config['parts']}
        return len(set(glob.glob(os.path.join(glob.escape(self.folder), 'part-*.json'))) - mine)

    @contextlib.contextmanager
    def locked(self, root, stop):
        """Holds the state folder and the checkout at root; yields the locks' fds, for the commands of this run. The
        checkout has its own lock because the state can be brought to another folder. A SIGKILL ends this process but
        not its command, which may be half-way through an edit: with the fds in the command's hands too, both stay held
        until it has ended as well. The kernel drops a flock with its last holder, so a .lock file that was left behind
        or came from another machine holds nothing, and a folder's own flock leaves no file in the checkout."""
        fds = []
        try:
            try:
                os.makedirs(self.folder, exist_ok=True)
                fds.append(os.open(os.path.join(self.folder, '.lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644))
                fds.append(os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC))
            except OSError as e:
                raise Bad(f'state {self.folder}, checkout {root}: {e}')
            take(fds[0], self.folder, stop)
            take(fds[1], root, stop)
            for tmp in glob.glob(os.path.join(glob.escape(self.folder), '.tmp-*')):   # a run killed inside a write
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            try:
                yield fds
            finally:
                for fd in fds:
                    fcntl.flock(fd, fcntl.LOCK_UN)   # for every holder: this run ended its commands itself
        finally:
            for fd in fds:
                os.close(fd)


# --- what a killed run left ---

def holders(fd):
    """(the pid that took the flock on fd's file, {the pids that have it open now}), or (None, set()) when none is
    seen: no Linux /proc, or processes of another user or container."""
    mine, taker, pids = os.fstat(fd), None, set()
    for info in glob.iglob('/proc/[0-9]*/fdinfo/*'):
        with contextlib.suppress(OSError):   # it ended, or was closed, while we look
            with open(info, encoding='utf-8', errors='replace') as f:
                lock = re.search(r'^lock:.* FLOCK .* WRITE +(\d+) ', f.read(), re.M)
            _, _, pid, _, n = info.split('/')
            if lock and os.path.samestat(os.stat(f'/proc/{pid}/fd/{n}'), mine):
                taker = int(lock[1])
                pids.add(int(pid))
    return taker, pids


def gone(pid):
    """True when the process that took a lock has ended; pid is not among those that hold it. One we may not look into
    counts as alive."""
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            if f.read().rpartition(')')[2].split()[0] in 'ZX':
                return True
        os.listdir(f'/proc/{pid}/fdinfo')
        return True   # another process that got the same pid
    except (FileNotFoundError, ProcessLookupError):
        return True
    except OSError:
        return False


def signal_holder(pid, sig):
    """Signals pid, and its whole group when pid leads one (a command of this tool does)."""
    with contextlib.suppress(ProcessLookupError):
        if os.getpgid(pid) == pid != os.getpgrp():
            os.killpg(pid, sig)
        else:
            os.kill(pid, sig)


def take(fd, what, stop):
    """Takes the flock on fd, or exits BUSY while another run holds it. When the run that took it is dead and only its
    command is left, that command is ended as its own run would have done: nobody can use its result any more, and one
    that hangs would hold the lock for ever. Who is alive decides this, never how long it took."""
    asked, unseen = {}, 0
    while True:
        try:
            return fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                raise
        taker, pids = holders(fd)
        unseen = 0 if pids else unseen + 1
        why = None
        if pids and (taker in pids or not gone(taker)):
            why = f'another run (process {taker}) works on {what}'
        elif unseen >= (20 if os.path.isdir('/proc/self/fdinfo') else 1):   # a process that is ending is unseen briefly
            why = f'another run, or the command a killed run left, works on {what}'
        if stop.signal:
            log(f'stopped by signal {stop.signal} while {what} was held')
            sys.exit(128 + stop.signal)
        for pid in () if why else pids:
            if pid not in asked:
                log(f'ending process {pid}, which a killed run left at work on {what}')
            elif time.monotonic() < asked[pid] + TERM_GRACE_S:
                continue
            try:
                signal_holder(pid, signal.SIGKILL if pid in asked else signal.SIGTERM)
            except PermissionError as e:
                why = f'process {pid}, which a killed run left, works on {what} and cannot be ended ({e})'
            asked.setdefault(pid, time.monotonic())
        if why:
            log(f'{why}: nothing was started')
            sys.exit(BUSY)
        time.sleep(0.05)


def checkout():
    """The root of the git checkout around the working directory, or the working directory when there is none."""
    here = at = os.getcwd()
    while not os.path.lexists(os.path.join(at, '.git')):
        if at == os.path.dirname(at):
            return here
        at = os.path.dirname(at)
    return at


def specs_of(config):
    """Every version of the config and of its parts once; a `value` is in no file."""
    every = [s for own in [config['key']] + [p['key'] for p in config['parts']] for s in own.values() if 'value' not in s]
    return list({json.dumps(s): s for s in every}.values())


def mark_path(root):
    """Where the mark is kept: in the .git folder, which the clean and reset of the next actions/checkout leave alone
    (a mark in the files would go while a killed run's command still edits them). At the root without a .git folder."""
    dot = os.path.join(root, '.git')
    return os.path.join(dot, MARK) if os.path.isdir(dot) and not os.path.islink(dot) else os.path.join(root, MARK)


def marks(root):
    """The mark's places: its own, and the root, where runs before the .git place kept it."""
    return list(dict.fromkeys((mark_path(root), os.path.join(root, MARK))))


def git(root, *args):
    """git's stdout as bytes, or None without git or when it fails."""
    try:
        r = subprocess.run(['git', '--literal-pathspecs', '-C', root, *args], stdin=subprocess.DEVNULL,
                           capture_output=True, env={**os.environ, 'GIT_OPTIONAL_LOCKS': '0'})
    except OSError:
        return None
    return r.stdout if r.returncode == 0 else None


def head(root):
    """The commit that is checked out, or None (no git, or no commit yet)."""
    out = git(root, 'rev-parse', '--verify', '-q', 'HEAD^{commit}')
    return out.decode().strip() if out else None


def mark_of(config, versions, root):
    return {'format': FORMAT, 'folder': os.path.relpath(os.getcwd(), root), 'commit': head(root), 'versions': [
        {'spec': s, 'is': versions.of(s), 'files': versions.matched(s['files']) if 'files' in s else {}}
        for s in specs_of(config)]}


def status(root, paths):
    """{path: git's two-letter status} of those of paths (from root) that are not as in the commit that is checked
    out, '??' or '!!' for one git does not track; None without git."""
    out = {}
    for i in range(0, len(paths), 500):
        rows = git(root, 'status', '--porcelain=v1', '-z', '--ignored', '--untracked-files=all', '--no-renames', '--',
                   *paths[i:i + 500])
        if rows is None:
            return None
        out |= {os.fsdecode(row[3:]): os.fsdecode(row[:2]) for row in rows.split(b'\0') if row}
    return out


def in_commit(root, commit, paths):
    """Those of paths that the commit holds; none when it is not known here."""
    found = set()
    for i in range(0, len(paths), 500) if commit else ():
        rows = git(root, 'ls-tree', '-r', '-z', '--name-only', '--full-tree', commit, '--', *paths[i:i + 500])
        found |= {os.fsdecode(row) for row in (rows or b'').split(b'\0') if row}
    return found


def left_changed(config, root):
    """What a command that was stopped left changed in the checkout, as texts; [] when it put everything back, when the
    files are those of the commit again, or when none was stopped. A file counts as put back when it is as the mark has
    it only while the commit is the one the mark names: at another commit, a file git tracks must be as in it (the old
    commit's text is not), and only one it does not track may be as it was."""
    out = []
    for path in marks(root):
        mark, why = read_json(path)
        if why != 'no file':
            out += [f'{p} ({os.path.relpath(path, root)})' if p.startswith(MARK) else p
                    for p in left_by(config, root, mark, why) if p not in out]
    return out


def left_by(config, root, mark, why):
    versions, files, gone, rest = Versions(), {}, set(), []
    try:
        need(why is None and mark['format'] == FORMAT, why or 'another format')
        moved = mark.get('commit') != head(root)   # a mark of before the commit was kept has moved under git
        folder = os.path.join(root, mark['folder'])
        ours = specs_of(config) if os.path.realpath(folder) == os.path.realpath(os.getcwd()) else []
        for v in mark['versions']:
            check_version('spec', v['spec'])
            (kind, what), = v['spec'].items()
            if kind == 'files':
                now = {}
                with contextlib.suppress(FileNotFoundError), contextlib.chdir(folder):
                    now = versions.matched(what, strict=False)
                for p in set(now) | set(v['files']):
                    at = os.path.normpath(os.path.join(mark['folder'], p))
                    if moved or now.get(p) != v['files'].get(p):
                        files[at] = files.get(at, True) and now.get(p) == v['files'].get(p)
                    if p not in now:
                        gone.add(at)
            elif v['spec'] in ours and versions.of(v['spec']) != v['is']:
                rest.append(f'the output of {what}')
    except (Bad, KeyError, TypeError, ValueError, AttributeError) as e:
        return [f'{MARK} cannot be read ({line(e)})']
    seen = status(root, sorted(files))
    if seen is None:   # without git only "as it was" counts
        return sorted(files) + rest
    left = {p for p, code in seen.items() if p in files and not (code in ('??', '!!') and files[p])}
    # git says nothing of a file it does not track that is gone: it is put back only when a new commit removed it.
    left |= gone - set(seen) - in_commit(root, mark.get('commit'), sorted(gone - set(seen)))
    return sorted(left) + rest


def need_unchanged(config, root):
    if left := left_changed(config, root):
        raise Bad(f'a command that was stopped, or still runs, left the checkout changed: {", ".join(left[:10])}'
                  + (f' and {len(left) - 10} more' if len(left) > 10 else '')
                  + f'. Restore it; if it is right as it is, delete {" and ".join(marks(root))}')


@contextlib.contextmanager
def marked(config, versions, root):
    """Yields what to call before a command starts. The mark stays when the checkout is not as it was, and after a
    SIGKILL; the next run then looks at it (left_changed)."""
    path, mark, there = mark_path(root), mark_of(config, versions, root), []

    def begin():
        if there:
            return
        try:
            write_atomic(path, json.dumps(mark), prefix=f'{MARK}.')
        except OSError as e:
            if e.errno != errno.EROFS:   # nothing can be left changed there
                raise Bad(f'checkout {root}: {e}')
        there.append(path)

    for old in {o for at in marks(root) for o in glob.glob(glob.escape(at) + '*')}:   # looked at by need_unchanged
        os.unlink(old)
    yield begin
    if there:
        versions.again()
        with contextlib.suppress(Bad):
            if mark_of(config, versions, root) == mark:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)
                return
        log(f'WARN: the checkout is not as it was when this run began: the next run needs it restored (see {path})')


# --- scratch ---

def remove_tree(path):
    """True when path is gone. A command may leave folders without write permission."""
    shutil.rmtree(path, ignore_errors=True)
    if os.path.lexists(path):
        for at, folders, _ in os.walk(path):
            for d in [at] + [os.path.join(at, d) for d in folders]:
                if not os.path.islink(d):
                    with contextlib.suppress(OSError):
                        os.chmod(d, 0o700)
        shutil.rmtree(path, ignore_errors=True)
    return not os.path.lexists(path)


def used_bytes(path):
    total = 0
    for at, folders, files in os.walk(path):
        for name in folders + files:
            with contextlib.suppress(OSError):   # removed while we look
                total += os.lstat(os.path.join(at, name)).st_blocks * 512
    return total


@contextlib.contextmanager
def make_scratch(root):
    """This run's scratch folder, root/resumable-batch-<uid>/run-*; yields (folder, lock fd). The run holds a flock on
    the folder's `lock`, and so does every process of its commands (the fd is handed to them). A folder whose flock is
    free belongs to nobody: the run was killed and its processes have ended, so the next run removes it."""
    base = os.path.join(root, f'resumable-batch-{os.getuid()}')
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        st = os.lstat(base)
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid(), f'scratch {base}: not a folder of this user')
        gate = os.open(os.path.join(base, 'lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(gate, fcntl.LOCK_EX)   # one at a time, so nobody sees a new folder before its flock is held
            for old in glob.glob(os.path.join(glob.escape(base), 'run-*')):
                reclaim(old)
            mine = tempfile.mkdtemp(dir=base, prefix='run-')
            held = os.open(os.path.join(mine, 'lock'), os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(held, fcntl.LOCK_EX)
        finally:
            os.close(gate)
    except OSError as e:
        raise Bad(f'scratch {base}: {e}')
    try:
        yield mine, held
    finally:
        os.close(held)
        if not remove_tree(mine):
            log(f'WARN: could not remove all of {mine}; the next run tries again')


def reclaim(old):
    try:
        fd = os.open(os.path.join(old, 'lock'), os.O_RDWR | os.O_CLOEXEC)
    except FileNotFoundError:   # killed between the folder and its lock, or while it was being removed
        fd = None
    try:
        if fd is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return   # still in use
    finally:
        if fd is not None:
            os.close(fd)
    log(f'removing the scratch folder of a killed run: {old}' if remove_tree(old) else f'WARN: could not remove {old}')


# --- running ---

class Stop:
    """The first SIGTERM, SIGINT or SIGHUP: the running part is ended, nothing new starts, the report is still made."""

    def __init__(self):
        self.signal = None
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, self.take)

    def take(self, signum, frame):   # noqa: ARG002 (signal handler signature)
        self.signal = self.signal or signum


def end_group(p):
    """Ends what is left of the command's process group; a process that left the group is not found here."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(TERM_GRACE_S)
        os.killpg(p.pid, signal.SIGKILL)
    p.wait()


def run_command(config, part_id, cases, scratch, locks, stop):
    """({case: {'outcome', ...}}, None), or (None, why the command gave no result)."""
    folder = os.path.join(scratch, 'part')
    limit_mb = config.get('scratch_mb', SCRATCH_MB)
    end = time.monotonic() + config['part_minutes'] * 60 if 'part_minutes' in config else None
    try:
        if os.path.lexists(folder) and not remove_tree(folder):
            return None, 'the scratch folder of the part before it could not be emptied'
        os.mkdir(folder)
        asked, result, tmp = (os.path.join(folder, n) for n in ('cases.json', 'result.json', 'tmp'))
        os.mkdir(tmp)
        with open(asked, 'w', encoding='utf-8') as f:
            json.dump(cases, f)
        p = subprocess.Popen(config['run'], stdin=subprocess.DEVNULL, process_group=0, pass_fds=locks, env={
            **os.environ, 'BATCH_PART': part_id, 'BATCH_CASES': asked, 'BATCH_RESULT': result, 'TMPDIR': tmp})
    except OSError as e:
        return None, f'could not start it: {e}'
    why, look = None, 0.0
    try:
        while why is None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(0.2)
            ended = p.poll() is not None
            if ended or time.monotonic() >= look:
                began = time.monotonic()
                if used_bytes(folder) > limit_mb * 1024 * 1024:
                    why = f'it used more than {limit_mb} MB of scratch'
                look = time.monotonic() + max(1.0, 10 * (time.monotonic() - began))   # a big tree: at most a tenth
            if ended:
                break
            if stop.signal:
                why = f'stopped by signal {stop.signal}'
            elif end and time.monotonic() >= end:
                why = f'it ran longer than {config["part_minutes"]} minutes'
    finally:
        end_group(p)
    if why is None and p.returncode != 0:
        why = f'the command ended with {p.returncode}'
    data = None
    if why is None:
        data, why = read_json(result, MAX_RESULT)
        if why:
            why = f'its result is unusable ({why})'
        elif not isinstance(data, dict) or not cases_ok(data.get('cases')):
            why = 'its result is not {"cases": {"<id>": {"outcome": "<word>"}}}'
        elif set(data['cases']) - set(cases):
            why = f'its result has cases it was not asked for, such as {sorted(set(data["cases"]) - set(cases))[0]!r}'
    if not remove_tree(folder):
        log(f'WARN: part {part_id}: could not empty {folder}')
    return (None, why) if why else (data['cases'], None)


def wanted(config, part, record, now):
    """(the kept cases, the cases to ask for): only a word `outcomes` names is kept as it is."""
    kept = record['cases'] if record and not changed(record['versions'], now) else {}
    kept = {c: v for c, v in kept.items() if c in set(part['cases'])}
    return kept, [c for c in part['cases'] if c not in kept or kept[c]['outcome'] not in config['outcomes']]


def run_batch(config, store, versions, plan, args, stop, locks, begin):
    """Asks for every case without a current result, part by part. {part id: why it has none}."""
    whys, ran, kept_cases = {}, 0, 0
    every = {json.dumps(s): versions.of(s) for s in specs_of(config)}   # as plan saw them: no look in between
    deadline = time.monotonic() + args.stop_after * 60 if args.stop_after else None
    with make_scratch(args.scratch or os.environ.get('RUNNER_TEMP') or tempfile.gettempdir()) as (scratch, lock_fd):
        for part in config['parts']:
            pid, now = part['id'], plan[part['id']]
            kept, ask = wanted(config, part, store.read(pid)[0], now)
            kept_cases += len(part['cases']) - len(ask)
            if not ask:
                continue
            if stop.signal:
                whys[pid] = f'not run: stopped by signal {stop.signal}'
                continue
            if deadline and time.monotonic() >= deadline:
                whys[pid] = f'not run: the {args.stop_after:g} minutes of this run were used up'
                continue

            def moved(also_others=False):
                versions.again()
                try:
                    own = changed(now, versions_of(config, part, versions))
                    return own or [f'the version {next(iter(json.loads(s).values()))} of another part'
                                   for s, was in every.items() if also_others and versions.of(json.loads(s)) != was]
                except Bad as e:
                    return [str(e)]

            # A result must belong to the files it was made from: a part that edits them, or a checkout that moves
            # under the run, is refused rather than stored under the key of the start.
            if now_other := moved():
                whys[pid] = f'not run: {", ".join(now_other)} changed since this run began'
                log(f'part {pid}: {whys[pid]}')
                continue
            log(f'part {pid}: {len(ask)} of {len(part["cases"])} cases to run')
            ran += 1
            begin()
            cases, why = run_command(config, pid, ask, scratch, (lock_fd, *locks), stop)
            if now_other := moved(True):   # also after a stop or a limit: the command may not have put its edit back
                why = (f'{why}; ' if why else '') + f'{", ".join(now_other)} changed while it ran'
            if why:
                whys[pid] = why
                log(f'part {pid}: no result: {why}')
                continue
            try:
                store.write(pid, now, {**kept, **cases})
            except OSError as e:   # a full disk: the parts after it would be lost the same way
                raise Bad(f'state {store.folder}: {e}')
    log(f'{kept_cases} cases had a current result, {ran} parts ran, {len(whys)} parts gave none')
    return whys


# --- the report ---

def judge(config, store, plan, whys):
    groups = {g: [] for g in GROUPS}
    words, parts = {}, {}
    for part in config['parts']:
        pid, now = part['id'], plan[part['id']]
        record, broken = store.read(pid)
        old = changed(record['versions'], now) if record else []
        count = dict.fromkeys(GROUPS, 0)
        for case in part['cases']:
            have = record['cases'].get(case) if record else None
            row = {'part': pid, 'case': case}
            if have is None:
                group, row['why'] = 'unknown', whys.get(pid) or broken or 'it has no result yet'
            elif old:
                group, row['changed'] = 'stale', old
                if pid in whys:
                    row['why'] = whys[pid]
            else:
                word = have['outcome']
                words[word] = words.get(word, 0) + 1
                group = config['outcomes'].get(word, 'unknown')
                row.update(have)
                row.update(part=pid, case=case)   # a detail named `part` or `case` never replaces ours
                if group == 'unknown':
                    row['why'] = f'the outcome {word!r} is not in outcomes'
            count[group] += 1
            groups[group].append(row)
        parts[pid] = {'key': digest(now), **count}
    totals = {g: len(groups[g]) for g in GROUPS}
    return {'format': FORMAT, 'complete': not (groups['stale'] or groups['unknown']),
            'cases': sum(totals.values()), 'totals': totals, 'outcomes': words, 'parts': parts,
            **{g: groups[g] for g in ('surviving', 'stale', 'unknown')}}


def summary(report):
    def code(text):
        return '`' + line(text).replace('`', "'").replace('|', '/')[:200] + '`'

    t = report['totals']
    out = ['### Batch: ' + ('complete' if report['complete'] else 'not complete'), '',
           '| Cases | Settled | Surviving | Stale | Unknown |', '| --- | --- | --- | --- | --- |',
           f'| {report["cases"]} | ' + ' | '.join(str(t[g]) for g in GROUPS) + ' |', '']
    for g in ('surviving', 'stale', 'unknown'):
        if report[g]:
            out += [f'**{g.capitalize()}**', '']
            for r in report[g][:SUMMARY_ROWS]:
                note = ', '.join(r['changed']) + ' changed' if g == 'stale' else r.get('why') or r.get('outcome')
                out.append(f'- {code(r["part"])} {code(r["case"])}: {code(note)}')
            if len(report[g]) > SUMMARY_ROWS:
                out.append(f'- and {len(report[g]) - SUMMARY_ROWS} more (in the report)')
            out.append('')
    return '\n'.join(out) + '\n'


def publish(args, report):
    t = report['totals']
    if args.report:
        write_atomic(args.report, json.dumps(report, sort_keys=True, indent=1) + '\n')
    if args.summary:
        with open(args.summary, 'a', encoding='utf-8') as f:
            f.write(summary(report))
    if args.github_output:
        with open(args.github_output, 'a', encoding='utf-8') as f:
            f.write(f'complete={"true" if report["complete"] else "false"}\n' + ''.join(f'{g}={t[g]}\n' for g in GROUPS))
    print(f'{report["cases"]} cases: ' + ', '.join(f'{t[g]} {g}' for g in GROUPS), flush=True)


def amount(text):
    v = float(text)
    if not is_amount(v):
        raise argparse.ArgumentTypeError('must be a number over 0')
    return v


def main(argv):
    ap = argparse.ArgumentParser(prog='resumable_batch', allow_abbrev=False)
    ap.add_argument('mode', choices=('run', 'status'))
    ap.add_argument('--config', required=True)
    ap.add_argument('--state', required=True)
    ap.add_argument('--scratch')
    ap.add_argument('--stop-after', type=amount)
    for name in ('--report', '--summary', '--github-output'):
        ap.add_argument(name)
    # First of all: whatever ends this run early, a later step must not read the report of an earlier one.
    early = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    early.add_argument('--report')
    old = early.parse_known_args(argv)[0].report
    try:
        if old and (os.path.isfile(old) or os.path.islink(old)):
            os.unlink(old)
    except OSError as e:
        log(f'ERROR: the earlier report: {e}')
        return 2
    args = ap.parse_args(argv)
    stop = Stop() if args.mode == 'run' else None
    try:
        root = checkout()
        config, store, versions = load_config(args.config), Store(args.state), Versions()

        def plan():
            return {p['id']: versions_of(config, p, versions) for p in config['parts']}

        if args.mode == 'run':
            with store.locked(root, stop) as locks:   # read the versions inside: a killed run's command may edit them
                need_unchanged(config, root)
                now = plan()
                with marked(config, versions, root) as begin:
                    whys = run_batch(config, store, versions, now, args, stop, locks, begin)
                report = judge(config, store, now, whys)
        else:
            need_unchanged(config, root)
            report = judge(config, store, plan(), {})
        if store.retired(config):
            log(f'{store.retired(config)} stored parts are not in the config: not counted, kept')
        publish(args, report)
    except (Bad, OSError) as e:
        log(f'ERROR: {e}')
        return 2
    if stop and stop.signal:
        return 128 + stop.signal
    return 0 if report['complete'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
