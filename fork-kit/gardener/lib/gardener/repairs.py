"""gardener.repairs: one repair record per project (<stateDir>/<project>/repairs.json, private): what is broken, since
when, who repairs it, and which pull requests wait for that repair (README, Repair record).

A record has one stable key, whoever finds the thing: `test:<file>::<name>` for a test, else
`<check>:<finding id>:<where, without its line>`. The text is part of it only for a finding that names no place, so a
check that words its finding anew keeps its record, its owner and its issue.

Two writers: the daily run (merge, mark_reported) and `gardener repair ask` (ask), which a tool calls before it starts
another try on a red pull request. Every change is one read, change and rename under repairs.lock, held for no GitHub
or T3 call. What cannot be read never holds a retry: an unclear answer is "go"."""
import contextlib, datetime, errno, fcntl, hashlib, json, os, re, shutil, time

from gardener import failures

VERSION = 1
KEEP_FIXED_DAYS = 90        # a fixed record is kept this long, so the same thing coming back is a regression
QUIET_DAYS = 14             # a test no run saw fail for this long counts as fixed (one quiet day proves nothing)
WINDOW_DAYS = 3             # the flakes check still lists a failure of before the fix this long (its `days` + 1)
SIGHTINGS = 20              # failures kept per test
OWNER_MINUTES = 10          # a hold's pull request is read from GitHub at most this often
WAKE_DAYS = 3               # a wake T3 did not take is tried for this long
LOCK_SECONDS = 30
MAX_CHECKS = 20             # failed checks whose annotations one ask reads
HOLDS = 5                   # ended holds kept per record


class Refused(Exception):
    """The record file is there but must not be read as empty: never overwritten; the run fails, `ask` answers go."""


class Newer(Refused):
    """The record file is of a newer gardener."""


class Unreadable(Refused):
    """The record file could not be read for a reason of the system (no permission, a disk error), not its content."""


def stamp(t):
    return t.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def when(text):
    try:
        return datetime.datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def days_between(a, b):
    try:
        return (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days
    except (TypeError, ValueError):
        return None


class Store:
    def __init__(self, folder):
        self.folder, self.path = folder, os.path.join(folder, 'repairs.json')
        self.note = None

    def read(self):
        """{key: record}. A missing file is empty; broken JSON is empty with a note; a newer file raises Newer and one
        the system cannot read (no permission, a disk error) raises Unreadable: neither is ever replaced."""
        self.note = None
        try:
            with open(self.path, encoding='utf-8') as f:
                data = json.load(f)
            v = data.get('version') if isinstance(data, dict) else None
            if type(v) is int and v > VERSION:
                raise Newer(f'the repair record is of a newer gardener (version {v}): upgrade the gardener kit')
            if v != VERSION or not isinstance(data.get('records'), dict):
                raise ValueError('not a repair record')
            records = {k: r for k, r in data['records'].items() if _usable(r)}
            lost, bad = len(data['records']) - len(records), 0
            seen = 0
            for r in records.values():
                good = [h for h in r.get('holds') or [] if _usable_hold(h)]
                if len(good) < len(r.get('holds') or []):
                    bad += len(r['holds']) - len(good)
                    r['holds'] = good
                good = [s for s in r.get('seen') or [] if _usable_sighting(s)]
                if len(good) < len(r.get('seen') or []):
                    seen += len(r['seen']) - len(good)
                    r['seen'] = good
            if lost or bad or seen:
                self.note = ' and '.join(([f'{lost} repair record(s)'] if lost else []) +
                                         ([f'{bad} hold(s)'] if bad else []) +
                                         ([f'{seen} failure(s)'] if seen else [])) + \
                    ' could not be read and were left out'
            return records
        except FileNotFoundError:
            return {}
        except OSError as e:
            raise Unreadable(f'the repair record could not be read ({type(e).__name__}: {e.strerror or e}): refused, '
                             'nothing changed; make it readable for the gardener\'s user') from e
        except (ValueError, RecursionError) as e:
            self.note = f'the repair record could not be read ({type(e).__name__}): started from an empty one'
            return {}

    @contextlib.contextmanager
    def change(self):
        """The records, locked; what the block leaves in them is written when it ends without an error. A file that
        could not be read is first copied beside the new one (repairs.json.broken, then .broken.1, ...: an older copy is
        never replaced); no copy, no write."""
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(self.folder, 'repairs.lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            deadline = time.monotonic() + LOCK_SECONDS
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as e:
                    if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN) or time.monotonic() > deadline:
                        raise
                    time.sleep(0.05)
            records = self.read()
            before = json.dumps(records, sort_keys=True)
            yield records
            after = json.dumps(records, sort_keys=True)
            if after != before or self.note:
                if self.note and os.path.exists(self.path):    # a copy: a stop before the write loses nothing
                    shutil.copy2(self.path, _aside(self.path))
                _write(self.path, json.dumps({'version': VERSION, 'records': records}, indent=1, sort_keys=True))
        finally:
            os.close(fd)


class Empty(Store):
    """A dry run's stand-in for a record it was refused (newer, or the system cannot read it): read as empty with a
    note, never opened and never written."""
    def __init__(self, note):
        self.folder = self.path = None
        self.note = note

    def read(self):
        return {}

    @contextlib.contextmanager
    def change(self):
        yield {}


def _aside(path):
    n = 0
    while os.path.lexists(path + '.broken' + (f'.{n}' if n else '')):
        n += 1
    return path + '.broken' + (f'.{n}' if n else '')


def _usable(r):
    return (isinstance(r, dict) and r.get('state') in ('open', 'fixed') and isinstance(r.get('firstSeen'), str)
            and isinstance(r.get('lastSeen'), str) and isinstance(r.get('check'), str)
            and isinstance(r.get('title'), str) and isinstance(r.get('texts', []), list)
            and isinstance(r.get('where'), str) and r.get('severity') in (None, *RANK)
            and all(isinstance(r.get(k), (dict, type(None))) for k in ('due', 'fixed'))
            and isinstance(r.get('holds', []), list)
            and all(type(n) is int for n in _list(r, 'freed')) and all(isinstance(b, str) for b in _list(r, 'unheld'))
            and isinstance(r.get('seen', []), list) and type(r.get('count', 1)) is int
            and all(isinstance(r.get(k, ''), (str, type(None))) for k in ('detail', 'reopened', 'owner', 'reported')))


def _usable_sighting(s):
    return isinstance(s, dict) and type(s.get('pr')) is int       # the one field `ask` indexes


def _list(r, name):
    got = r.get(name, [])
    return got if isinstance(got, list) else [None]        # no list: its one entry is not usable


def _usable_hold(h):
    return (isinstance(h, dict) and h.get('state') in ('holding', *WAKE) and type(h.get('owner')) is int
            and isinstance(h.get('base'), str) and when(h.get('since')) and when(h.get('until'))
            and isinstance(h.get('waiting'), dict)
            and all(re.fullmatch('[0-9]+', pr) and isinstance(w, dict) and isinstance(w.get('thread', ''), str)
                    and (w.get('wake') != 'due' or (w.get('thread') and h['state'] in WAKE))
                    for pr, w in h['waiting'].items()))


def _write(path, text):
    tmp = f'{path}.tmp-{os.getpid()}'
    try:
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def new_record(check, title, where, day):
    return {'check': check, 'title': title, 'where': where, 'state': 'open', 'firstSeen': day, 'lastSeen': day,
            'owner': '', 'issue': None}


HOLD = 'repairs.hold'
RANK = ('error', 'warn', 'info')


# --- the daily run ---------------------------------------------------------------------------------------------------

def key_of(f):
    """The stable key of a finding (module doc)."""
    k = f.get('key') or ''
    if k.startswith('test:'):
        return k
    place = re.sub(r':[0-9]+$', '', f.get('where') or '')
    return f'{f["check"]}:{f["id"]}:{k or place or failures.steady(f["text"])}'


def _hash(text):
    return hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()[:12]


def merge(records, findings, today, checks, complete, overdue_days, window_days=WINDOW_DAYS):
    """Put the day's findings in the records and return [(finding, why)]: why is 'new', 'regressed' (it was fixed, or is
    more severe now), 'overdue' (still open overdue_days after it was last reported), or None (open and reported
    before). What was due and never reached a report stays due. checks: every check of the project; complete: those
    whose findings are all here, so a record of theirs that is missing is fixed. Any other missing record stays as it
    was. window_days: how long after a fix a failure of before it may still be listed (the flakes check's days + 1)."""
    groups = {}
    for f in findings:
        groups.setdefault(key_of(f), []).append(f)
    out = {}
    for key, group in groups.items():
        info = all(f['severity'] == 'info' for f in group)
        texts = [_hash(f['text'] if info else failures.steady(f['text'])) for f in group]
        r, why, which, fresh, worse = records.get(key), None, set(texts), set(), set()
        if r is None:
            title = key.split('::', 1)[-1] if key.startswith('test:') else group[0]['id']
            r = records[key] = new_record(group[0]['check'], title or group[0]['id'], group[0].get('where') or '', today)
            why = 'new'
        elif r['state'] == 'fixed' and key.startswith('test:') and (r.get('fixed') or {}).get('by') and \
                (days_between(r['fixed'].get('day'), today) or 0) <= window_days:
            out.update((id(f), None) for f in group)
            continue
        elif r['state'] == 'fixed':
            why = 'regressed'
            r.update(state='open', fixed=None, reopened=today, reported=None)
        else:
            old, due = set(r.get('texts') or []), r.get('due') or {}
            if due and (not due.get('sent') or due.get('day') == today):
                why = due.get('why')                   # not reported yet, or the same day again
                which = set(due.get('texts') or []) & which or which
            elif not due and not r.get('reported'):
                why = 'new'                            # `ask` saw it first
            # another finding in the same place is news; the same number of findings in new words is not
            if old and (info or len(texts) > r.get('count', 1) or set(texts) & old):
                fresh = set(texts) - old
            was = r.get('severity')
            worse = {t for t, f in zip(texts, group) if was and RANK.index(f['severity']) < RANK.index(was)}
            if fresh or worse:
                which = (which if why else set()) | fresh | worse
                why = why or ('regressed' if worse else 'new')
        if not why and not info and (days_between(r.get('reported') or r['firstSeen'], today) or 0) >= overdue_days:
            why = 'overdue'
        if group[0]['id'] != HOLD:                     # that one tells of the record, nobody saw the test fail
            r.update(lastSeen=max(today, r['lastSeen']), detail=_detail(group))
        r.update(texts=sorted(set(texts)), count=len(group), where=group[0].get('where') or '', finding=group[0]['id'],
                 severity=min((f['severity'] for f in group), key=RANK.index))
        due = r.get('due') or {}
        if why and (fresh or worse or (due.get('day'), due.get('why')) != (today, why)):
            r['due'] = {'day': today, 'why': why, 'texts': sorted(which), 'sent': False}
        for f, t in zip(group, texts):
            out[id(f)] = why if t in which else None
    for key, r in list(records.items()):
        if key in groups:
            continue
        quiet = days_between(r['lastSeen'], today) or 0
        if r['state'] == 'fixed':
            if (days_between((r.get('fixed') or {}).get('day'), today) or 0) > KEEP_FIXED_DAYS:
                del records[key]
        elif key.startswith('test:'):
            if quiet > QUIET_DAYS and not active(r):
                close(r, today)
        elif r['check'] not in checks:
            del records[key]                           # nobody looks for it any more
        elif r['check'] in complete:
            close(r, today)
    return [(f, out[id(f)]) for f in findings]


def _detail(group):
    """What the record keeps of the findings for a person on this machine (never for an issue)."""
    lines = [f['text'] + (f' ({f["detail"]})' if f.get('detail') else '') for f in group[:3]]
    return ('; '.join(lines) + (f'; and {len(group) - 3} more' if len(group) > 3 else ''))[:600]


def close(r, today, by=None, sha=''):
    r.update(state='fixed', fixed={'day': today, 'by': by, 'sha': sha}, due=None, freed=[], unheld=[])


def listed(findings):
    """{key: why} of the findings a report part lists: what mark_reported may mark once that part is out."""
    return {key_of(f): f['why'] for f in findings if f.get('why')}


def mark_reported(records, today, part):
    """The report of the day today is out. part: its listed(). What was due and is not in it stays due: a finding whose
    check failed that day, or what `ask` learned after the part was made."""
    for key, why in part.items():
        r = records.get(key) or {}
        due = r.get('due') or {}
        if not due.get('sent') and (due.get('day'), due.get('why')) == (today, why):
            due['sent'] = True
            r['reported'] = today


def active(r):
    return [h for h in r.get('holds') or [] if h['state'] == 'holding']


def hold_findings(records, found):
    """A warning per test that still holds pull requests and that no check found today (its record is not touched)."""
    out = []
    for key, r in sorted(records.items()):
        for h in active(r):
            if key not in found:
                out.append({'id': HOLD, 'severity': 'warn', 'check': 'repairs', 'where': r['where'],
                            'key': key, 'text': f'{r["title"]} failed the same way twice on one base: retries of '
                            f'{len(h["waiting"])} pull request(s) wait for #{h["owner"]}', 'fix':
                            f'merge the fix of #{h["owner"]}'})
                break
    return out


# --- before a retry --------------------------------------------------------------------------------------------------

class Unclear(Exception):
    """GitHub did not say enough to hold anything."""


def read_red(gh, repo, pr, head, followers=()):
    """{'base', 'failures': {key: {path, name, sig, line, run}}, 'other': [check names]} of a pull
    request's head. other: failed checks (but followers, which only repeat another check's result) that name no test, or
    a failure whose words GitHub does not give: work of the pull request's own."""
    p = gh.call('GET', f'repos/{repo}/pulls/{pr}')
    base = (p.get('base') or {}) if isinstance(p, dict) else {}
    if not isinstance(p, dict) or p.get('state') != 'open' or (p.get('head') or {}).get('sha') != head:
        raise Unclear(f'#{pr} is closed or its head moved')
    if not base.get('sha'):
        raise Unclear(f'the base of #{pr} is not known')
    runs, page = [], 1
    while True:
        got = gh.call('GET', f'repos/{repo}/commits/{head}/check-runs?filter=latest&per_page=100&page={page}')
        batch = got.get('check_runs') if isinstance(got, dict) else None
        if not isinstance(batch, list):
            raise Unclear('GitHub gave no check runs')
        runs += batch
        if len(batch) < 100:
            break
        page += 1
    red = [r for r in runs if r.get('conclusion') in ('failure', 'timed_out') and r.get('name') not in followers]
    found, other = {}, [r.get('name') or '?' for r in red[MAX_CHECKS:]]
    for run in red[:MAX_CHECKS]:
        notes = gh.call('GET', f'repos/{repo}/check-runs/{run["id"]}/annotations?per_page=100') or []
        named = [(t, a) for a in notes for t in failures.tests_of(a)]
        # GitHub keeps only part of a long list: a full page may hide another failure
        if not named or len(notes) >= 100 or any(not name or not failures.signature(a) for (_, name), a in named):
            other.append(run.get('name') or '?')
        for (path, name), a in named:
            if name and failures.signature(a):
                found.setdefault(failures.test_key(path, name), {
                    'path': path, 'name': name, 'sig': failures.signature(a), 'run': run['id'],
                    'line': (a.get('message') or '').split('\n')[0].strip()[:300]})
    return {'base': base['sha'], 'failures': found, 'other': other}


def pull_state(gh, repo, pr):
    """('open' | 'merged' | 'closed', merge commit)."""
    p = gh.call('GET', f'repos/{repo}/pulls/{pr}')
    if not isinstance(p, dict) or p.get('state') not in ('open', 'closed'):
        raise Unclear(f'GitHub did not say the state of #{pr}')
    if p.get('merged'):
        return 'merged', p.get('merge_commit_sha') or ''
    return p['state'], ''


def has_commit(gh, repo, sha, base):
    """Whether base holds commit sha already."""
    got = gh.call('GET', f'repos/{repo}/compare/{sha}...{base}')
    return isinstance(got, dict) and got.get('status') in ('ahead', 'identical')


def refresh(store, gh, repo, now, errors):
    """End each hold whose pull request merged (the test is fixed), was closed, or took past its time, and queue the
    wakes of what waited. A pull request GitHub does not tell about keeps its hold until that time."""
    ask = {}
    for r in store.read().values():
        for h in active(r):
            checked = when(h.get('checked'))
            if now >= when(h['until']) or not checked or (now - checked).total_seconds() >= OWNER_MINUTES * 60:
                ask[h['owner']] = None
    if not ask:
        return
    for pr in ask:
        try:
            ask[pr] = pull_state(gh, repo, pr)
        except (Unclear, errors):
            pass
    with store.change() as records:
        for key, r in records.items():
            for h in active(r):
                state, sha = ask.get(h['owner']) or (None, '')
                if state:
                    h['checked'] = stamp(now)
                if state == 'merged':
                    release(r, h, 'fixed', now)
                    close(r, now.date().isoformat(), h['owner'], sha)
                elif state == 'closed':
                    release(r, h, 'closed', now)
                elif now >= when(h['until']):
                    release(r, h, 'expired', now)


WAKE = {
    'fixed': 'the fix of {name} is merged (#{owner}). Bring the base branch into #{pr} and let CI run again: that '
             'failure needs no work in #{pr}.',
    'closed': '#{owner}, which was to fix {name}, was closed without a merge. #{pr} may try again.',
    'expired': '#{owner} did not fix {name} in time. #{pr} may try again.',
    'released': 'the hold of {name} was ended by hand. #{pr} may try again.',
}


def release(r, h, how, now):
    """End hold h. Without a fix, what waited is free: until the test is fixed it is not held for it again, on any base,
    so no pull request waits longer than one hold. By hand also means: nobody is held for it on that base any more."""
    h.update(state=how, ended=stamp(now))
    if how != 'fixed':
        r['freed'] = sorted({*(r.get('freed') or []), *map(int, h['waiting'])})
    if how == 'released':
        r['unheld'] = sorted({*(r.get('unheld') or []), h['base']})
    for pr, w in h['waiting'].items():
        if w.get('thread'):
            w['wake'] = 'due'


def deliver(store, notify, now, left=lambda: True):
    """Send each due wake to the thread that asked, while left() says there is time; the others stay due. The
    request id is the hold's and the pull request's, so a stop between T3's answer and the mark sends the same message,
    which T3 takes once. [problem]."""
    problems, late = [], 0
    for key, r in store.read().items():
        for h in r.get('holds') or []:
            for pr, w in h['waiting'].items():
                if w.get('wake') != 'due':
                    continue
                ended = when(h.get('ended'))
                if not ended or (now - ended).total_seconds() > WAKE_DAYS * 86400:
                    got = 'dropped'
                elif not left():
                    late += 1
                    continue
                else:
                    text = '[gardener] ' + WAKE[h['state']].format(name=r['title'], owner=h['owner'], pr=pr)
                    try:
                        got = notify(w['thread'], f'repair:{_hash(key + h["base"] + h["since"])}:{pr}', text)
                    except Exception as e:  # noqa: BLE001 - T3 down: the next look tries again
                        problems.append(f'#{pr}: not woken ({type(e).__name__}); tried again at the next look')
                        continue
                with store.change() as records:
                    for now_h in (records.get(key) or {}).get('holds') or []:
                        if (now_h['base'], now_h['since']) == (h['base'], h['since']) and pr in now_h['waiting']:
                            now_h['waiting'][pr]['wake'] = got
    return problems + ([f'{late} wake(s) had no time left; sent at the next look'] if late else [])


def ask(store, gh, repo, pr, head, now, hold_hours, followers=(), thread='', errors=Exception):
    """May another try on red pull request pr start? {'verdict': 'go' or 'held', 'why', 'advice': [...], 'holds'}.
    'held' only when every failure of this head is one another open pull request already works on: the same test, the
    same words, the same base commit, in another run. The first one seen is the one that fixes it. One that waited for
    the test before, in a hold that ended without a fix, is not held for it again (release). Asked again for the same
    head within OWNER_MINUTES, a held answer is given without a request."""
    refresh(store, gh, repo, now, errors)
    known = store.read()
    again = [(r, h) for r in known.values() for h in active(r) if _waits(h, pr, head)]
    if again and all((now - when(h['waiting'][str(pr)]['at'])).total_seconds() < OWNER_MINUTES * 60 for _, h in again):
        return _answer(pr, again, [])
    red = read_red(gh, repo, pr, head, followers)
    others, old_base = {}, {}
    for key, f in red['failures'].items():
        r = known.get(key) or {}
        for s in _same(r, f, red['base']):
            if s.get('pr') != pr:
                others.setdefault(s.get('pr'), None)
        fixed = r.get('fixed') if r.get('state') == 'fixed' else None
        if fixed and fixed.get('sha'):
            old_base[key] = not has_commit(gh, repo, fixed['sha'], red['base'])
    for n in others:
        others[n] = pull_state(gh, repo, n)[0]
    advice, held, mine = [], [], []
    with store.change() as records:
        day = now.date().isoformat()
        for key, f in red['failures'].items():
            r = records.get(key)
            if r is None:
                r = records[key] = new_record('test', f['name'], f['path'], day)
            if r['state'] == 'fixed' and old_base.get(key):
                advice.append(f'{f["name"]} is fixed by #{r["fixed"].get("by")}: bring the base branch in, do not fix '
                              'it here')
                continue
            if r['state'] == 'fixed':
                r.update(state='open', fixed=None, reopened=day, reported=None,
                         due={'day': day, 'why': 'regressed', 'texts': [], 'sent': False})
            r.update(title=f['name'], lastSeen=max(day, r['lastSeen']), detail=f['line'])
            same = _same(r, f, red['base'])
            if not any(s.get('run') == f['run'] for s in same):
                r['seen'] = (r.get('seen') or [])[1 - SIGHTINGS:] + [
                    {'run': f['run'], 'pr': pr, 'head': head, 'base': red['base'], 'sig': f['sig'], 'at': stamp(now)}]
            before = [s for s in same if s.get('run') != f['run']]
            if not before or red['base'] in (r.get('unheld') or []):
                mine.append(key)
                continue
            freed = pr in (r.get('freed') or [])
            here = [h for h in r.get('holds') or [] if h['base'] == red['base']]
            h = next((h for h in here if h['state'] == 'holding'), None)
            if not h:
                past = {h['owner'] for h in here}      # each had its turn
                owner = pr if freed else next((s['pr'] for s in before if s['pr'] not in past
                                               and (s['pr'] == pr or others.get(s['pr']) == 'open')), pr)
                h = {'base': red['base'], 'owner': owner, 'state': 'holding', 'since': stamp(now), 'waiting': {},
                     'checked': stamp(now), 'until': stamp(now + datetime.timedelta(hours=hold_hours))}
                ended = [x for x in r.get('holds') or [] if x['state'] != 'holding']
                r['holds'] = [x for x in r.get('holds') or [] if x not in ended[:-HOLDS] or _owes(x)] + [h]
            if h['owner'] == pr:
                mine.append(key)
                advice.append(f'{f["name"]} failed the same way before on this base: this pull request is the one that '
                              'fixes it. Fix the cause, do not re-run')
            elif freed:
                mine.append(key)
                advice.append(f'{f["name"]} fails the same way in #{h["owner"]}, which works on it too: look there '
                              'first')
            else:
                held.append((r, h))
        whole = held and not mine and not red['other'] and not advice
        for r in records.values():                     # what it waits for now is put back below
            for h in active(r):
                thread = thread or (h['waiting'].get(str(pr)) or {}).get('thread') or ''
                h['waiting'].pop(str(pr), None)
        for r, h in held:
            if whole:
                h['waiting'][str(pr)] = {'head': head, 'at': stamp(now), 'thread': thread}
            else:
                advice.append(f'#{h["owner"]} fixes {r["title"]}: leave that failure alone')
    return _answer(pr, held if whole else [], advice)


def _same(r, f, base):
    return [s for s in r.get('seen') or [] if s.get('base') == base and s.get('sig') == f['sig']]


def _owes(h):
    return any(w.get('wake') == 'due' for w in h['waiting'].values())


def _waits(h, pr, head):
    w = h['waiting'].get(str(pr))
    return isinstance(w, dict) and w.get('head') == head and when(w.get('at')) is not None


def _answer(pr, holds, advice):
    if not holds:
        return {'verdict': 'go', 'why': 'another try may start', 'advice': advice, 'holds': []}
    return {'verdict': 'held', 'advice': advice,
            'why': '; '.join(f'#{h["owner"]} fixes {r["title"]} (same failure, same base; until {h["until"]})'
                             for r, h in holds),
            'holds': [{'test': r['title'], 'file': r['where'], 'owner': h['owner'], 'issue': r.get('issue'),
                       'until': h['until']} for r, h in holds]}
