"""agent_guards.budgeted: budgeted files, files that agents load or rely on, kept under a byte cap by tooling.

The files are listed in the machine file's "agent-guards" section, part "budgetedFiles" (README.md, Budgeted files).
Each has a name, a path, a byte cap (maxBytes) and a kind:

  generated     parts of the file are written by `budgeted-files generate` from their sources (a folder of JSON
                files, such as the slot filler's queue/ and started/; open PRs with a label and their checks; open
                issues with a label). Each part sits between two marker lines; the text outside them is hand-written
                and kept. An agent never edits a part (budgeted-files-guard refuses it and names the source).
  capped-notes  hand-written notes. A write that puts the file over its cap is refused; `budgeted-files roll` moves
                the oldest notes to a dated archive file beside it (never loaded, never deleted by the kit).
  memory-index  listed only: memory-index-guard keeps its own cap (memoryIndex.maxChars); `check` reports it.

The state question, answered for every write of the kit: a file is written whole or not at all (a temporary file
in its folder, fsync, rename), and only when its text changed (two runs give one file); a run takes the file's lock
(a second run at the same time skips it; the first writes the same text); a source that cannot be read keeps the
part's last good text with a stale line, and a source whose freshness file is old gets a note; a part a person edited
by hand is kept as a copy in the state folder (hand-edits/) before the generator writes it again; a file whose
marker lines are broken is left as it is and reported. Plain Python 3 standard library.
"""
import datetime, fcntl, fnmatch, glob, hashlib, json, os, re, subprocess, tempfile, time

from agent_guards import config

PART = 'budgeted-files'
BEGIN_RE = re.compile(r'^<!-- budgeted-files:([A-Za-z0-9_-]+) begin\b.*-->$')
END_RE = re.compile(r'^<!-- budgeted-files:([A-Za-z0-9_-]+) end -->$')
STALE = '> stale: '
SINCE_RE = re.compile(r' since (\d{4}-\d\d-\d\d \d\d:\d\d) UTC')
FIELD_RE = re.compile(r'\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*)\}')
MAX_LINE = 200
GH_TIMEOUT = 30
GH_CACHE = None        # {gh argv: answer} while generate() runs
GOOD = {'SUCCESS', 'NEUTRAL', 'SKIPPED'}
BAD = {'FAILURE', 'ERROR', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE'}


class SourceError(Exception):
    pass


def settings():
    """(budgetedFiles settings with stateDir expanded, problem or None). A row whose name, or whose file (after
    links), an earlier row already has is left out and named."""
    c, problem = config.load('budgetedFiles')
    c['stateDir'] = config.expand(c['stateDir'])
    names, paths, files, dups = set(), set(), [], []
    for f in c['files']:
        real = resolve(f['path']) if f.get('path') else None
        if f['name'] in names or (real and real in paths):
            dups.append(f['name'])
            continue
        names.add(f['name'])
        paths.add(real)
        files.append(f)
    c['files'] = files
    if dups:
        dup = (f'{config.KIT}.budgetedFiles.files: {", ".join(dups)}: the same name or file as an earlier row '
               '(that entry is left out)')
        problem = f'{problem}; {dup}' if problem else dup
    return c, problem


def resolve(path):
    """The file a configured path stands for, links followed: the generator, roll and the hook all read, write
    and compare this path, so a budgeted file that is a link stays a link and its target is the file kept."""
    return os.path.realpath(config.expand(path))


def now():
    """The time; BUDGETED_FILES_NOW (seconds since 1970) sets it, for tests."""
    try:
        return float(os.environ['BUDGETED_FILES_NOW'])
    except (KeyError, ValueError):
        return time.time()


def stamp(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M')


def age(seconds):
    s = max(0, int(seconds))
    return f'{s // 86400}d' if s >= 86400 else f'{s // 3600}h' if s >= 3600 else f'{s // 60}m'


# --- the file's parts --------------------------------------------------------------------------------------------
def begin_line(name):
    return (f'<!-- budgeted-files:{name} begin: written by `budgeted-files generate` from its sources; '
            'do not edit it here, change the source -->')


def end_line(name):
    return f'<!-- budgeted-files:{name} end -->'


def parse(text):
    """([('text', str) | ('part', name, body)], problem or None): the file cut at its marker lines."""
    out, cur, name, body, seen, start = [], [], None, [], set(), 0
    for no, line in enumerate(text.splitlines(keepends=True), 1):
        s = line.rstrip('\r\n')
        b, e = BEGIN_RE.match(s), END_RE.match(s)
        if b:
            if name is not None:
                return None, f'line {no}: part {name!r} has no end line before part {b[1]!r} begins'
            if b[1] in seen:
                return None, f'line {no}: part {b[1]!r} is there twice'
            out.append(('text', ''.join(cur)))
            cur, name, body, start = [], b[1], [], no
        elif e:
            if name != e[1]:
                return None, f'line {no}: an end line of part {e[1]!r} without its begin line'
            out.append(('part', name, ''.join(body)))
            seen.add(name)
            name = None
        elif name is None:
            cur.append(line)
        else:
            body.append(line)
    if name is not None:
        return None, f'part {name!r} (line {start}) has no end line'
    out.append(('text', ''.join(cur)))
    return out, None


def parts_of(text):
    """({part name: body}, problem or None)."""
    segs, problem = parse(text)
    return ({s[1]: s[2] for s in segs if s[0] == 'part'} if segs is not None else None), problem


def join(segs):
    return ''.join(s[1] if s[0] == 'text' else begin_line(s[1]) + '\n' + s[2] + end_line(s[1]) + '\n' for s in segs)


def digest(text):
    return hashlib.sha256(text.encode('utf-8', 'surrogateescape')).hexdigest()


def size(text):
    return len(text.encode('utf-8', 'surrogateescape'))


# --- files on disk -------------------------------------------------------------------------------------------------
def read(path):
    """(text, signature): '' and None for a file that is not there; OSError for one that cannot be read."""
    try:
        with open(path, encoding='utf-8', errors='surrogateescape') as f:
            text = f.read()
            st = os.fstat(f.fileno())
    except FileNotFoundError:
        return '', None
    return text, (st.st_mtime_ns, st.st_size, st.st_ino)


def signature(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def write(path, text, expect=False, mode=None, sync=True):
    """Whole or not at all: a temporary file in the same folder, fsync, rename. With `expect` (a signature, or None
    for "not there"), only when the file is still as it was read; False when it changed meanwhile."""
    folder = os.path.dirname(path) or '.'
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', suffix='.tmp', dir=folder)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', errors='surrogateescape') as f:
            f.write(text)
            f.flush()
            if sync:
                os.fsync(f.fileno())
        try:
            old = os.stat(path).st_mode & 0o7777
        except OSError:
            old = 0o644
        os.chmod(tmp, mode if mode is not None else old)
        if expect is not False and signature(path) != expect:
            return False
        os.replace(tmp, path)
        tmp = None
        return True
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


class Lock:
    """The file's lock in the state folder (flock): `wait` seconds at most; `held` False when another run has it."""

    def __init__(self, state_dir, name, wait=0.0, retry=0.1):
        os.makedirs(state_dir, exist_ok=True)
        self.f = open(os.path.join(state_dir, name + '.lock'), 'a')
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.held = True
                return
            except BlockingIOError:
                if time.monotonic() >= end:
                    self.held = False
                    return
                time.sleep(retry)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.f.close()


def load_state(state_dir, name):
    try:
        with open(os.path.join(state_dir, name + '.json'), encoding='utf-8') as f:
            s = json.load(f)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state_dir, name, s):
    write(os.path.join(state_dir, name + '.json'), json.dumps(s, indent=1, sort_keys=True) + '\n', mode=0o600)


# --- sources -------------------------------------------------------------------------------------------------------
def describe(src):
    if src['type'] == 'dir':
        return f'the folder {src["path"]}'
    what = 'PRs' if src['type'] == 'prs' else 'issues'
    return f'open {what} of {src["repo"]} labelled {src["label"]}'


def checks(rollup, name=''):
    """green, red, pending or no checks: the PR's checks (only the one named `name`, when given)."""
    runs = [c for c in rollup or [] if isinstance(c, dict) and (not name or (c.get('name') or c.get('context')) == name)]
    if not runs:
        return 'no checks'
    states = [str(c.get('conclusion') or c.get('state') or c.get('status') or '').upper() for c in runs]
    if any(s in BAD for s in states):
        return 'red'
    return 'green' if all(s in GOOD for s in states) else 'pending'


def items_of(src, t):
    """([item], [note]) of one source; SourceError when it cannot be read."""
    notes = []
    if src['type'] == 'dir':
        folder = config.expand(src['path'])
        try:
            names = sorted(os.listdir(folder))
        except OSError as e:
            raise SourceError(f'{describe(src)}: {e.strerror or e}') from None
        items, bad = [], []
        for n in names:
            p = os.path.join(folder, n)
            if not fnmatch.fnmatch(n, src.get('glob', '*.json')) or not os.path.isfile(p):
                continue
            try:
                with open(p, encoding='utf-8') as f:
                    it = json.load(f)
                mtime = os.stat(p).st_mtime
            except (OSError, ValueError):
                it = None
            if not isinstance(it, dict):
                bad.append(n)
                continue
            items.append(dict(it, _file=os.path.splitext(n)[0], _age=age(t - mtime)))
        if bad:
            notes.append(f'{len(bad)} file(s) of {src["path"]} cannot be read, left out: {", ".join(bad[:5])}')
        fresh = src.get('freshFile')
        if fresh:
            sig = signature(config.expand(fresh))
            limit = src.get('staleAfterMinutes', 10) * 60
            if sig is None or t - sig[0] / 1e9 > limit:
                when = 'is not there' if sig is None else f'last changed {age(t - sig[0] / 1e9)} ago'
                notes.append(f'{describe(src)} may be old: {fresh} {when}')
        return items, notes
    sub, fields = (('pr', 'number,title,url,headRefName,isDraft,labels,statusCheckRollup') if src['type'] == 'prs'
                   else ('issue', 'number,title,url,labels,assignees'))
    argv = ['gh', sub, 'list', '-R', src['repo'], '--state', 'open', '--label', src['label'], '--json', fields,
            '--limit', str(src.get('limit', 100))]
    key = tuple(argv)
    if GH_CACHE is not None and key in GH_CACHE:
        data = GH_CACHE[key]
    else:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=GH_TIMEOUT, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            data = SourceError(f'{describe(src)}: {type(e).__name__}')
        else:
            try:
                data = (json.loads(r.stdout) if not r.returncode
                        else SourceError(f'{describe(src)}: gh exit {r.returncode}'))
            except ValueError:
                data = SourceError(f'{describe(src)}: gh gave no JSON')
        if not isinstance(data, (list, SourceError)):
            data = SourceError(f'{describe(src)}: gh gave no list')
        if GH_CACHE is not None:
            GH_CACHE[key] = data
    if isinstance(data, SourceError):
        raise data
    items = [dict(d) for d in data if isinstance(d, dict)]
    for d in items:
        if src['type'] == 'prs':
            d['checks'] = checks(d.get('statusCheckRollup'), src.get('check', ''))
    return items, notes


def value(item, path):
    v = item
    for k in path.split('.'):
        v = v.get(k) if isinstance(v, dict) else None
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'yes' if v else 'no'
    if isinstance(v, list):
        return ', '.join(str(x.get('name') or x.get('login') or '') if isinstance(x, dict) else str(x) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, sort_keys=True)
    return str(v)


def inert(text):
    """Text a source gave, made unable to form a marker line (or any HTML comment) in the file."""
    return text.replace('<!--', '&lt;!--')


def line(template, item):
    s = ' '.join(FIELD_RE.sub(lambda m: value(item, m[1]), template).split())
    return s if len(s) <= MAX_LINE else s[:MAX_LINE - 3] + '...'


def wanted(item, where):
    return all(value(item, k) in [value({'v': x}, 'v') for x in vals] for k, vals in (where or {}).items())


def sort_key(field):
    def key(item):
        v = item
        for k in field.split('.'):
            v = v.get(k) if isinstance(v, dict) else None
        return (0, v, '') if isinstance(v, (int, float)) and not isinstance(v, bool) else (1, 0, value(item, field))
    return key


# --- generate ------------------------------------------------------------------------------------------------------
def part_lines(part, t):
    """([line], [note]) of a part from its sources; SourceError names the first source that cannot be read."""
    lines, notes, failed = [], [], []
    for src in part['sources']:
        try:
            items, n = items_of(src, t)
        except SourceError as e:
            failed.append(str(e))
            continue
        notes += n
        items = [i for i in items if wanted(i, src.get('where'))]
        field = src.get('sort', '')
        if field.lstrip('-'):
            items.sort(key=sort_key(field.lstrip('-')), reverse=field.startswith('-'))
        lines += [line(src['line'], i) for i in items]
    if failed:
        raise SourceError('; '.join(failed))
    return lines, notes


def body(part, lines, notes, limit):
    out = [part['heading']] if part.get('heading') else []
    out += [f'> note: {n}' for n in notes]
    shown = lines[:limit]
    out += shown or ['- (none)']
    if len(lines) > len(shown):
        out.append(f'- +{len(lines) - len(shown)} more (budgeted-files lists them all with `generate --print`)')
    return ''.join(inert(x) + '\n' for x in out)


def stale_body(part, old, error, t):
    """The last good text of a part with one stale line (the time it first failed is kept)."""
    since = None
    keep = []
    for x in (old or '').splitlines(keepends=True):
        if x.startswith(STALE):
            m = SINCE_RE.search(x)
            since = since or (m[1] if m else None)
        else:
            keep.append(x)
    mark = inert(f'{STALE}{error}; this part is its last good text, since {since or stamp(t)} UTC\n')
    if not keep:
        return (inert(part['heading'] + '\n') if part.get('heading') else '') + mark + '- (no data yet)\n'
    at = 1 if part.get('heading') and keep[0].rstrip('\n') == inert(part['heading']) else 0
    return ''.join(keep[:at] + [mark] + keep[at:])


def generate_one(entry, state_dir, t, log):
    """'written', 'unchanged', 'busy' or 'error: ...' for one generated file."""
    path = resolve(entry['path'])
    with Lock(state_dir, entry['name']) as lock:
        if not lock.held:
            return 'busy'
        rendered = {}
        for part in entry['parts']:
            try:
                rendered[part['name']] = part_lines(part, t)
            except SourceError as e:
                rendered[part['name']] = e
        st = load_state(state_dir, entry['name'])
        last, prev = st.get('parts') or {}, st.get('prevParts') or {}
        configured = [p['name'] for p in entry['parts']]
        copied, copied_text = None, None
        for _try in range(3):
            try:
                text, sig = read(path)
            except OSError as e:
                return f'error: cannot read {entry["path"]}: {e.strerror or e}'
            segs, problem = parse(text)
            if problem:
                return f'error: {problem}: the file is left as it is; put its marker lines back by hand'
            old = {s[1]: s[2] for s in segs if s[0] == 'part'}
            dropped = sorted(p for p in old if p not in configured)   # no longer in the config: removed
            segs = [s for s in segs if not (s[0] == 'part' and s[1] in dropped)]
            limits = {p: next(x for x in entry['parts'] if x['name'] == p).get('maxLines', 30) for p in configured}

            def build():
                bodies = {}
                for part in entry['parts']:
                    r = rendered[part['name']]
                    bodies[part['name']] = (stale_body(part, old.get(part['name']), str(r), t)
                                            if isinstance(r, SourceError) else body(part, *r, limits[part['name']]))
                new = [(s[0], s[1], bodies[s[1]]) if s[0] == 'part' else s for s in segs]
                for part in entry['parts']:
                    if part['name'] not in old:
                        tail = new[-1][1]
                        new[-1] = ('text', tail + ('\n' if tail and not tail.endswith('\n') else ''))
                        new += [('part', part['name'], bodies[part['name']]), ('text', '')]
                return join(new), bodies
            new_text, bodies = build()
            while size(new_text) > entry['maxBytes']:
                cut = [p for p in limits if not isinstance(rendered[p], SourceError)
                       and min(limits[p], len(rendered[p][0])) > 1]
                if not cut:
                    break
                p = max(cut, key=lambda n: min(limits[n], len(rendered[n][0])))
                limits[p] = min(limits[p], len(rendered[p][0])) - 1
                new_text, bodies = build()
            # text in a part that this generator did not write (edited by hand, or put between marker lines with
            # no state yet), or a part the config dropped: the file is kept as it was, once per run
            # a part whose source is down keeps its text as it is (body == old), so only the digests can tell an
            # edit made after its stale line was written; its stale text is saved as the generator's from now on
            hand = [p for p in configured if p in old and old[p].strip()
                    and (old[p] != bodies[p] or isinstance(rendered[p], SourceError))
                    and digest(old[p]) not in (last.get(p), prev.get(p))]
            lost = [p for p in dropped if old[p].strip()]
            if (hand or lost) and text != copied_text:   # a retry after another edit: that text is copied too
                when = time.strftime('%Y%m%dT%H%M%S', time.gmtime(t)) + (f'-{_try}' if _try else '')
                copied = os.path.join(state_dir, 'hand-edits', f'{entry["name"]}-{when}.md')
                try:
                    write(copied, text, mode=0o600)
                except OSError as e:   # no copy: nothing is written, and the state stays, so the next run sees it too
                    return (f'error: cannot keep the file as it was at {copied} ({e.strerror or e}); the file is left '
                            'as it is')
                copied_text = text
                down = [p for p in hand if isinstance(rendered[p], SourceError)]
                if len(down) < len(hand):
                    log(f'{entry["name"]}: part(s) {", ".join(p for p in hand if p not in down)} hold text the '
                        f'generator did not write; written again from the sources (the file as it was is kept at '
                        f'{copied})')
                if down:
                    log(f'{entry["name"]}: part(s) {", ".join(down)} hold text the generator did not write; kept as '
                        f'its last good text while its source cannot be read, then written again from the sources '
                        f'(the file as it was is kept at {copied})')
                if lost:
                    log(f'{entry["name"]}: part(s) {", ".join(lost)} are no longer in the config; removed (the file '
                        f'as it was is kept at {copied})')
            # the new digests are saved before the file is replaced, with the ones of the text there now beside
            # them, so a check between the two never takes the generator's own text for a hand edit
            st.update(parts={p: digest(b) for p, b in bodies.items()},
                      prevParts={p: digest(b) for p, b in old.items() if p in configured},
                      stale=sorted(p for p, r in rendered.items() if isinstance(r, SourceError)))
            if not any(isinstance(r, SourceError) for r in rendered.values()):
                st['lastGood'] = stamp(t)
            save_state(state_dir, entry['name'], st)
            if new_text == text:
                return 'unchanged'
            if write(path, new_text, expect=sig):
                over = size(new_text) > entry['maxBytes']
                return 'written' + (f' (over its cap: {size(new_text)} > {entry["maxBytes"]} bytes; cut its '
                                    'hand-written text)' if over else '')
        return 'error: the file kept changing while it was written; left as it is (the next run tries again)'


def generate(names=(), if_older=None, log=print):
    """Exit code: 0 when every file is written, unchanged or busy (another run has it)."""
    c, problem = settings()
    if problem:
        log(f'budgeted-files: {problem}')
    t = now()
    mark = os.path.join(c['stateDir'], 'last-run')
    if if_older is not None:
        sig = signature(mark)
        if sig and 0 <= t - sig[0] / 1e9 < if_older:   # a mark in the future (a clock jump) counts as old
            return 0
    os.makedirs(c['stateDir'], exist_ok=True)
    with open(mark, 'a'):
        os.utime(mark, (t, t))
    files = [f for f in c['files'] if f['kind'] == 'generated' and (not names or f['name'] in names)]
    unknown = set(names) - {f['name'] for f in files}
    bad = 0
    for n in sorted(unknown):
        log(f'{n}: not a generated file of budgetedFiles')
        bad += 1
    global GH_CACHE
    GH_CACHE = {}          # one gh call per repo, label and kind in a run, whichever files and parts use it
    try:
        for f in files:
            try:
                r = generate_one(f, c['stateDir'], t, log)
            except OSError as e:
                r = f'error: {e.strerror or e}'
            log(f'{f["name"]}: {r}')
            bad += r.startswith('error')
    finally:
        GH_CACHE = None
    return 1 if bad else 0


def print_parts(names=(), log=print):
    """Every line of each part, uncut (what `+N more` stands for). Reads the sources; writes nothing."""
    c, _ = settings()
    for f in c['files']:
        if f['kind'] != 'generated' or (names and f['name'] not in names):
            continue
        for part in f['parts']:
            try:
                lines, notes = part_lines(part, now())
            except SourceError as e:
                lines, notes = [], [f'cannot read: {e}']
            log(f'# {f["name"]}: {part["name"]}')
            for x in [f'> note: {n}' for n in notes] + lines:
                log(x)
    return 0


# --- capped notes --------------------------------------------------------------------------------------------------
def split_notes(text, start):
    """(head, [note]) in file order: a note runs from a line matching `start` to the next one."""
    rx = re.compile(start)
    head, notes = [], []
    for x in text.splitlines(keepends=True):
        if rx.match(x):
            notes.append([x])
        elif notes:
            notes[-1].append(x)
        else:
            head.append(x)
    return ''.join(head), [''.join(n) for n in notes]


def archive_dir(entry):
    return os.path.realpath(config.expand(entry['archiveDir'])) if entry.get('archiveDir') else \
        os.path.join(os.path.dirname(resolve(entry['path'])), 'archive')


def archive_glob(entry):
    stem, ext = os.path.splitext(os.path.basename(resolve(entry['path'])))
    return os.path.join(archive_dir(entry), f'{stem}.archive-*{ext}')


def roll(name, log=print):
    """Moves the oldest notes of a capped-notes file to its dated archive, keeping the newest under keepBytes.
    0: under the cap after it; 1: still over (one note alone is bigger), or an error.

    A roll is written down (state "pending") before the archive is written and cleared after the notes file is: a
    roll that stopped between the two, run again on the same notes file, does not append its notes again. Notes are
    never compared by text, so a note that repeats an archived one is archived again, never dropped. Rolls that write
    one archive (two files of one stem and folder) take the archive's lock too."""
    c, _ = settings()
    entry = next((f for f in c['files'] if f['name'] == name and f['kind'] == 'capped-notes'), None)
    if entry is None:
        log(f'{name}: not a capped-notes file of budgetedFiles')
        return 1
    path, t = resolve(entry['path']), now()
    keep_to = entry.get('keepBytes') or entry['maxBytes'] * 3 // 4
    last = entry.get('newest', 'last') == 'last'
    with Lock(c['stateDir'], name, wait=10) as lock, \
            Lock(c['stateDir'], 'archive-' + digest(archive_glob(entry))[:16], wait=10) as alock:
        if not (lock.held and alock.held):
            log(f'{name}: another run holds its lock; try again')
            return 1
        st = load_state(c['stateDir'], name)
        for _try in range(3):
            text, sig = read(path)
            head, notes = split_notes(text, entry.get('noteStart', '^## '))
            order = notes if last else notes[::-1]          # oldest first
            keep, used = [], size(head)
            for n in reversed(order):
                if keep and used + size(n) > keep_to:
                    break
                keep.insert(0, n)
                used += size(n)
            move = [n if n.endswith('\n') else n + '\n' for n in order[:len(order) - len(keep)]]
            if not move:
                over = size(text) > entry['maxBytes']
                log(f'{name}: nothing to roll ({size(text)} of {entry["maxBytes"]} bytes)' +
                    ('; one note alone is over the cap: split or cut it' if over else ''))
                return 1 if over else 0
            pend = st.get('pending') or {}
            if pend.get('notesBefore') == digest(text) and isinstance(pend.get('archive'), str) \
                    and filesize(pend['archive']) > pend.get('archiveBefore', 0):
                arch = pend['archive']      # this roll's archive write happened before it stopped: not again
            else:
                stem, ext = os.path.splitext(os.path.basename(path))
                arch = os.path.join(archive_dir(entry),
                                    f'{stem}.archive-{time.strftime("%Y-%m-%d", time.gmtime(t))}{ext}')
                cur = read(arch)[0]
                st['pending'] = {'archive': arch, 'archiveBefore': filesize(arch), 'notesBefore': digest(text)}
                st['archives'] = sorted(set(st.get('archives', [])) | {arch})
                save_state(c['stateDir'], name, st)
                cur = cur or (f'# Archive of {os.path.basename(path)}: notes rolled out of it (never loaded by '
                              'agents; never deleted)\n\n')
                write(arch, cur + ('' if cur.endswith('\n') else '\n') + ''.join(move), mode=0o444)
            kept = ''.join(keep if last else keep[::-1])
            if kept and not kept.endswith('\n'):
                kept += '\n'
            if write(path, head + kept, expect=sig):
                st.pop('pending', None)
                save_state(c['stateDir'], name, st)
                log(f'{name}: {len(move)} note(s) moved to {arch}; {size(head + kept)} of {entry["maxBytes"]} bytes')
                return 0
            st.pop('pending', None)  # changed meanwhile: its notes are in the archive; at worst they go there twice
        log(f'{name}: the file kept changing while it was rolled; try again')
        return 1


def filesize(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


# --- check ---------------------------------------------------------------------------------------------------------
def check(log=print):
    """One line per budgeted file: size against its cap and what is wrong. 1 when a file is over, broken, stale,
    or an archive the kit wrote is gone."""
    c, problem = settings()
    bad = 0
    if problem:
        log(f'budgeted-files: {problem}')
        bad += 1
    mem = config.load('memoryIndex')[0]['maxChars']
    for f in c['files']:
        if f['kind'] == 'memory-index':
            paths = f.get('paths') or ['~/.claude/projects/*/memory/MEMORY.md']
            for p in sorted({x for g in paths for x in glob.glob(config.expand(g))}):
                try:
                    with open(p, encoding='utf-8', errors='replace') as fh:
                        n = len(fh.read())
                except OSError:
                    continue
                bad += n > mem
                log(f'{f["name"]}: {p}: {n} of {mem} characters (memory-index-guard keeps its cap)'
                    + (' OVER' if n > mem else ''))
            continue
        path = resolve(f['path'])
        try:
            text, sig = read(path)
        except OSError as e:
            log(f'{f["name"]}: {f["path"]}: cannot be read ({e.strerror or e})')
            bad += 1
            continue
        wrong, info = [], []
        if sig is None:
            info.append('not there yet' + (' (budgeted-files generate writes it)' if f['kind'] == 'generated' else ''))
        if size(text) > f['maxBytes']:
            wrong.append('OVER' + (f': budgeted-files roll {f["name"]}' if f['kind'] == 'capped-notes' else ''))
        st = load_state(c['stateDir'], f['name'])
        if f['kind'] == 'generated':
            p = parse(text)[1]
            if p:
                wrong.append(f'BROKEN: {p}')
            if st.get('stale'):
                wrong.append(f'STALE: {", ".join(st["stale"])} (last good run {st.get("lastGood", "never")} UTC)')
        else:
            gone = [a for a in st.get('archives', []) if not os.path.exists(a)]
            if gone:
                wrong.append(f'ARCHIVE GONE: {", ".join(gone)} (never deleted: put it back from a backup)')
        bad += bool(wrong)
        log(f'{f["name"]} ({f["kind"]}): {f["path"]}: {size(text)} of {f["maxBytes"]} bytes'
            + ''.join(f'; {w}' for w in wrong + info))
    if not c['files']:
        log('budgeted-files: no files listed (machine file, agent-guards.budgetedFiles.files)')
    return 1 if bad else 0
