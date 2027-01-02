#!/usr/bin/env python3
"""Time and cost per delivered change: one private snapshot per UTC day, from files that exist already.

  python3 -I scorecard.py --config FILE --archive DIR --cache DIR --state DIR [--day DAY] [--json]

It reads exported rows (<archive>/events, releases, agents: *.jsonl, subfolders too) and the job pages ci_demand.py
saved in --cache, joins them by project, change, revision and run id, and writes <state>/<project>/<rollout>/<day>.json
(and <state>/<project>/baseline.json once). It makes no request and never writes to --archive or --cache. The rows,
the counting rules and the config are in README.md ("Scorecard").

A snapshot of a day is made from the rows dated up to the end of that day, so the same files give the same bytes on
every run. What cannot be joined, read or found is in the result: never a zero, never left out.
Without --day it is the command for each event (a merged pull request, a finished CI run, new run records): it makes
today's snapshot so far and every earlier day that is still open (see open_days), so no timer is needed.
One self-contained file like ci_demand.py, so that `pinned.py run` can run it: the few helpers both need are in both.
Exit: 0 complete, 2 bad arguments or an unusable folder, 3 the result has gaps (they are listed as `gaps`).
"""
import argparse, contextlib, datetime as dt, glob, json, os, re, sys, time

FORMAT = 1              # of the snapshot and the baseline
CACHE_FORMAT = 1        # ci_demand.FORMAT: a page of another format is left out and counted
SEARCH_CAP = 1000       # ci_demand.SEARCH_CAP
RESULT_UNKNOWN = 'result_unknown'   # ci_demand.RESULT_UNKNOWN
WINDOW = 7              # active days before and after a rollout, and the days a provider may be silent
PART_AGE = 3600
MILESTONES = ('accepted', 'started', 'first_push', 'green', 'ready', 'merged', 'released', 'verified')
QUALITY = ('missed_failure', 'escaped_defect', 'reverted', 'rolled_back', 'lost_decision')
COUNTED = ('wake', 'review')
EVENTS = {'accepted', 'started', 'pushed', 'green', 'ready', 'unready', 'merged', 'closed', 'reopened', 'held',
          'unheld', 'batched', 'linked', 'released', 'verified', 'release_cancelled', *COUNTED, *QUALITY}
LABELS = ('area', 'risk', 'size')
WEIGHTS = {'input': 1, 'cache_write': 1.25, 'cache_read': 0.1, 'output': 5}
DAY = dt.timedelta(days=1)
now = time.time         # tests replace this


def shown(text):
    """One printable line (names come from other tools)."""
    return ''.join(c if c.isprintable() else ascii(c)[1:-1] for c in str(text))


def when(s):
    """An ISO time with a zone as UTC, else None."""
    try:
        t = dt.datetime.fromisoformat(s.replace('Z', '+00:00')) if isinstance(s, str) else None
        return t.astimezone(dt.timezone.utc) if t is not None and t.tzinfo else None
    except (ValueError, OverflowError):
        return None


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%SZ') if t else None


def day_start(day):
    return dt.datetime.combine(day, dt.time(), dt.timezone.utc)


def name_of(v):
    """An id as text (GitHub's are numbers, agent runs' are text), or None."""
    return str(v) if (isinstance(v, str) and v) or (isinstance(v, int) and not isinstance(v, bool)) else None


def count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


# --- config and folders ---

def read_config(path):
    with open(path, encoding='utf-8-sig') as f:
        try:
            doc = json.load(f)
        except (ValueError, RecursionError) as e:
            raise ValueError(f'{path}: not JSON ({e})')
    demand = doc.get('ciDemand') if isinstance(doc, dict) else None
    card = demand.get('scorecard') if isinstance(demand, dict) else None
    if not isinstance(card, dict):
        raise ValueError(f'{path}: no ciDemand.scorecard object')
    known = {'project', 'readyLabel', 'greenWorkflow', 'agentProjects', 'providers', 'stages', 'recorded', 'rollouts'}
    if set(card) - known:
        raise ValueError(f'{path}: unknown ciDemand.scorecard key {shown(sorted(set(card) - known)[0])}')

    def texts(key, default, allowed=None):
        v = card.get(key, default)
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v) \
                or (allowed and set(v) - set(allowed)):
            raise ValueError(f'{path}: {key} must be a list of '
                             + (f'names from {", ".join(allowed)}' if allowed else 'texts'))
        return v

    def folder_name(v, what):   # both name a folder under --state
        if not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', v):
            raise ValueError(f'{path}: {what} must be letters, digits, ".", "_" or "-" (at most 80)')
        return v

    repo = demand.get('repo')
    if not isinstance(repo, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise ValueError(f'{path}: no ciDemand.repo (a text "OWNER/REPO")')
    project = folder_name(card.get('project'), 'project')
    for key in ('readyLabel', 'greenWorkflow'):
        if not isinstance(card.get(key, ''), str):
            raise ValueError(f'{path}: {key} must be a text')
    rollouts = card.get('rollouts', [])
    if not isinstance(rollouts, list) or not all(isinstance(r, dict) and when(r.get('at')) for r in rollouts):
        raise ValueError(f'{path}: rollouts must be a list of {{"revision", "at"}} with a time like 2026-11-01T00:00:00Z')
    rollouts = sorted((when(r['at']), folder_name(r.get('revision'), 'a rollout revision')) for r in rollouts)
    names = [r for _, r in rollouts]
    if len(set(names)) < len(names) or 'pre-rollout' in names:
        raise ValueError(f'{path}: every rollout needs its own revision (not "pre-rollout")')
    stages = texts('stages', list(MILESTONES), MILESTONES)
    return {'repo': repo, 'project': project, 'readyLabel': card.get('readyLabel'),
            'greenWorkflow': card.get('greenWorkflow'), 'agentProjects': set(texts('agentProjects', [project])),
            'providers': texts('providers', []), 'recorded': set(texts('recorded', [], COUNTED + QUALITY)),
            'stages': [m for m in MILESTONES if m in stages], 'rollouts': rollouts}


def private_folder(path):
    """Made 0700 (as ci_demand.py's cache); half-written files of a killed run go after an hour."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    getuid = getattr(os, 'getuid', None)   # None on Windows
    if getuid is not None:
        if os.stat(path).st_uid != getuid():
            raise ValueError(f'{path} belongs to another user')
        os.chmod(path, 0o700)
        if os.stat(path).st_mode & 0o077:
            raise ValueError(f'{path} cannot be made private (0700)')
    for part in glob.glob(os.path.join(glob.escape(path), '.part-*')):
        with contextlib.suppress(OSError):
            if now() - os.path.getmtime(part) > PART_AGE:
                os.unlink(part)


def state_folder(state, inputs):
    """--state: apart from the folders it reads (it never writes to them) and outside every git checkout, where a
    later `git add -A` would publish it."""
    real = os.path.realpath(state)
    for name, folder in inputs:
        other, common = os.path.realpath(folder), None
        with contextlib.suppress(ValueError):   # on another drive (Windows): apart
            common = os.path.commonpath([real, other])
        if common in (real, other):
            raise ValueError(f'--state and --{name} must be apart: not one folder, nor one inside the other')
    while True:
        if os.path.lexists(os.path.join(real, '.git')):
            raise ValueError(f'--state is inside the git checkout {shown(real)}: use a private folder outside it')
        if os.path.dirname(real) == real:
            return
        real = os.path.dirname(real)


def write(path, doc):
    """Atomic. True when the file changed."""
    body = json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + '\n'
    with contextlib.suppress(OSError, ValueError), open(path, encoding='utf-8') as f:
        if f.read() == body:
            return False
    part = os.path.join(os.path.dirname(path), f'.part-{os.getpid()}-{os.path.basename(path)}')
    try:
        with open(part, 'w', encoding='utf-8') as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(part)
        raise
    return True


# --- reading ---

class Source:
    """What one input gave: `missing` (no folder), `empty`, or `read`, with its rows, its last date and bad rows."""

    def __init__(self, folder):
        self.folder, self.rows, self.last, self.bad, self.where = folder, 0, None, 0, []
        self.found = os.path.isdir(folder)

    def took(self, at):
        self.rows += 1
        self.last = max(self.last or at, at)

    def refuse(self, where, why):
        self.bad += 1
        if len(self.where) < 10:
            self.where.append(f'{shown(where)}: {why}')

    def lines(self):
        """(where, object) of every JSONL row, files in name order. A blank line is nothing."""
        for path in sorted(os.path.join(d, n) for d, _, names in os.walk(self.folder) for n in names   # hidden too
                           if n.endswith('.jsonl')):
            rel = os.path.relpath(path, self.folder)
            try:
                with open(path, encoding='utf-8-sig', errors='replace') as f:
                    for n, line in enumerate(f, 1):
                        if not line.strip():
                            continue
                        try:
                            row = json.loads(line)
                        except (ValueError, RecursionError):
                            row = None
                        if isinstance(row, dict):
                            yield f'{rel}:{n}', row
                        else:
                            self.refuse(f'{rel}:{n}', 'not a JSON object (a cut line?)')
            except OSError as e:
                self.refuse(rel, f'not readable ({type(e).__name__})')

    def report(self):
        state = 'missing' if not self.found else 'read' if self.rows else 'empty'
        return {'state': state, 'rows': self.rows, 'last_at': iso(self.last), 'bad_rows': self.bad,
                'bad_examples': self.where}


def timeline_rows(row, ready_label):
    """Plain rows of one change's GitHub issue timeline (`{"project", "change", "timeline": [...]}`)."""
    for e in row['timeline']:
        if not isinstance(e, dict):
            continue
        kind, at, rev = e.get('event'), e.get('created_at'), e.get('commit_id')
        if kind in ('labeled', 'unlabeled'):
            label = e.get('label')
            if not ready_label or not isinstance(label, dict) or label.get('name') != ready_label:
                continue
            kind = 'ready' if kind == 'labeled' else 'unready'
        elif kind == 'reviewed':
            kind, at = 'review', e.get('submitted_at')
        elif kind == 'committed':
            by = e.get('committer')
            kind, at, rev = 'pushed', by.get('date') if isinstance(by, dict) else None, e.get('sha')
        elif kind == 'head_ref_force_pushed':
            kind = 'pushed'
        elif kind not in ('merged', 'closed', 'reopened'):
            continue
        yield {'project': row.get('project'), 'change': row.get('change'), 'event': kind, 'at': at, 'revision': rev,
               'id': e.get('id')}


def read_events(source, cfg, end, other, ignored):
    """Rows of this project dated before `end`, each once, oldest first. A copy of a row (an export made twice) is the
    same row; two real events of one kind in one second need an `id`."""
    seen = {}
    for where, raw in source.lines():
        for row in timeline_rows(raw, cfg['readyLabel']) if isinstance(raw.get('timeline'), list) else (raw,):
            at, kind = when(row.get('at')), row.get('event')
            changes = row['changes'] if isinstance(row.get('changes'), list) else [row.get('change')]
            if at is None or not isinstance(kind, str) or not name_of(row.get('project')):
                source.refuse(where, 'no project, event or time')
                continue
            if row['project'] != cfg['project']:
                other['events'] += 1
                continue
            if at >= end:
                continue
            if kind not in EVENTS:
                ignored[shown(kind)] = ignored.get(shown(kind), 0) + 1
                continue
            e = {'event': kind, 'at': at, 'changes': sorted({c for c in map(name_of, changes) if c}),
                 **{k: name_of(row.get(k)) for k in ('revision', 'run', 'release', 'id', *LABELS)}}
            key = (iso(at), kind, e['id'] or '', json.dumps({k: v for k, v in e.items() if k != 'at'}, sort_keys=True))
            if key not in seen:
                seen[key] = e
                source.took(at)
    return [seen[k] for k in sorted(seen)]


def maybe_queued(j):
    """ci_demand.maybe_queued: a cancelled check run of a batch, whose time may all be waiting for a runner."""
    start, done = when(j.get('started_at')), when(j.get('completed_at'))
    return 'runner_name' not in j and j.get('conclusion') == 'cancelled' and bool(start and done and done > start)


def read_ci(source, cfg, end, over=True):
    """({run id: run}, runs on list pages that were not saved, days without a list, parts of days without a list) from
    the pages ci_demand.py saved: every job of every attempt once. A run's own page (`ci_demand.py --run`, saved for a
    finished run) counts like its row on a list page. A day that is not `over` has no list yet (ci_demand.py saves a
    list page only once its day is over): its runs are the ones whose own page was saved, and it is not a gap.
    ci_demand.py does not save a list page while a run on it goes on. A run whose newest attempt has not all its jobs saved (ci_demand.py stopped half-way) is `no_jobs`: its
    minutes and its result are not known. So is a run with a saved job or jobs page of a newer attempt than its saved
    list page: ci_demand.py keys a jobs page by the attempt its list page named, but GitHub answers with every attempt
    that exists when it is asked (a re-run between the two), so the conclusion on the list page is of an older attempt
    and the newest attempt may not be over. A job GitHub never finished (ci_demand.close_jobs) is on its page, so it is no
    gap; it is counted in `unknown`, without minutes, unless another page of the run has its end. A cancelled check run
    on a batch page may never have run (ci_demand.maybe_queued): until a REST page has it, its run is `no_jobs`."""
    runs, newest, windows, pages, later, seen, unknown, ended, queued = {}, {}, {}, {}, {}, {}, {}, {}, {}
    prefix = f'repos/{cfg["repo"]}/actions/runs'

    def run(rid):
        return runs.setdefault(rid, {'id': rid, 'revision': None, 'at': None, 'workflow': None, 'conclusion': None,
                                     'attempts': 1, 'jobs': {}})
    history = getattr(source, 'history', None)
    gaps = history.read_gaps() if history else {}
    if history:
        source.found = True
    docs = history.pages() if history else ((path, None) for path in sorted(
        glob.glob(os.path.join(glob.escape(source.folder), '*.json'))))
    for path, doc in docs:
        try:
            if doc is None:
                with open(path, encoding='utf-8') as f:
                    doc = json.load(f)
            key, body = doc['key'], doc['body']
            if doc['v'] != CACHE_FORMAT or not isinstance(body, dict):
                raise ValueError
            if not key.startswith((prefix + '?', prefix + '/')):
                continue   # another repository's page
            m = re.match(re.escape(prefix) + r'\?created=([0-9-]{10}T[0-9:]{8}Z)\.\.([0-9-]{10}T[0-9:]{8}Z)&', key)
            if m and when(m.group(1)) < end:
                got = windows.setdefault((when(m.group(1)), when(m.group(2))), [0, set(), set()])
                page = re.search(r'&page=(\d+)$', key)
                if page:
                    got[2].add(int(page.group(1)))
                got[0] = max(got[0], body['total_count'], body.get('expected', 0))
                got[1].update(r['id'] for r in body['workflow_runs'])
            one = re.match(re.escape(prefix) + r'/[0-9]+#attempt=[0-9]+$', key)
            for r in [body] if one else body.get('workflow_runs', []):
                at, rid, attempt = when(r['created_at']), name_of(r['id']), count(r.get('run_attempt')) or 1
                if at is None or rid is None:
                    raise ValueError
                if at >= end or attempt < newest.get(rid, 0):
                    continue   # the list page of a later re-run is the newer copy
                if attempt == newest.get(rid) and run(rid)['conclusion'] and not r.get('conclusion'):
                    continue
                newest[rid] = attempt
                run(rid).update(revision=name_of(r.get('head_sha')), at=at, attempts=attempt,
                                workflow=os.path.basename(r.get('path') or ''), conclusion=r.get('conclusion'))
            m = re.match(re.escape(prefix) + r'/([0-9]+)/jobs\?.*?(?:#attempt=([0-9]+))?$', key)
            if m:   # saved jobs per attempt: (the most total_count said, the jobs on its pages)
                got = pages.setdefault(m.group(1), {}).setdefault(int(m.group(2) or 1), [0, set()])
                got[0] = max(got[0], body['total_count'])
                got[1].update(name_of(j.get('id')) for j in body['jobs']
                              if name_of(j.get('id')) and not maybe_queued(j))
                seen[m.group(1)] = max(seen.get(m.group(1), 0), int(m.group(2) or 1))
            for j in body.get('jobs', []) if m else []:
                done, made = when(j.get('completed_at')), when(j.get('created_at')) or when(j.get('started_at'))
                if made is None and 'runner_name' not in j:   # a batch check run that never started: only its end
                    made = done
                attempt = count(j.get('run_attempt')) or 1
                seen[m.group(1)] = max(seen[m.group(1)], attempt)
                if j.get('status') == RESULT_UNKNOWN:
                    unknown.setdefault(m.group(1), set()).add(name_of(j.get('id')))
                    continue
                ended.setdefault(m.group(1), set()).add(name_of(j.get('id')))
                if done is None and history and j.get('status') == 'completed' and not j.get('runner_name'):
                    done = made   # a job cancelled in queue can have only its creation time
                if done is None or made is None:
                    continue
                if done >= end:   # this snapshot's day is older: the run was not over by its end
                    later[m.group(1)] = min(later.get(m.group(1), attempt), attempt)
                    continue
                r = run(m.group(1))
                # A check run of a batch page (ci_demand.py --jobs batch) names no runner: it ran when it started.
                ran = j.get('runner_name') if 'runner_name' in j else j.get('started_at')
                jid = name_of(j.get('id')) or f'{made}'
                r['revision'] = r['revision'] or name_of(j.get('head_sha'))
                r['at'] = min(r['at'] or made, made)
                if maybe_queued(j):
                    queued.setdefault(m.group(1), set()).add(jid)
                    continue
                if jid in r['jobs'] and 'runner_name' not in j:
                    continue
                r['jobs'][jid] = {
                    'made': when(j.get('created_at')), 'result': j.get('conclusion'),
                    'pool': j.get('labels'),
                    'done': done, 'start': when(j.get('started_at')), 'attempt': attempt,
                    'ran': bool(ran) and j.get('conclusion') != 'skipped'}
        except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError):
            source.refuse(os.path.basename(path), 'not a page of this ci-demand version')
    for r in runs.values():
        r['maybe_queued'] = len(queued.get(r['id'], set()) - set(r['jobs']))
        jobs = (r['jobs'] if history else r.pop('jobs')).values()
        r['minutes'] = sum(max(0, (j['done'] - j['start']).total_seconds()) for j in jobs if j['ran'] and j['start']) / 60
        saved = pages.get(r['id'], {})
        last = max([r['attempts'], *saved])   # a page of attempt N holds the jobs of attempts 1..N
        total, got = saved.get(last, (1, set()))
        stale = r['id'] in newest and seen.get(r['id'], 0) > newest[r['id']]   # re-run after its list page was saved
        r['no_jobs'] = len(got) != total and r['conclusion'] != 'skipped' or stale
        if history:
            r['refresh'] = stale or not r['conclusion']
            r['observed_attempt'] = seen.get(r['id'], 0)
            r['no_jobs'] |= r['refresh'] or int(r['id']) in gaps
        r['attempts'] = max([r['attempts'], *(j['attempt'] for j in jobs)])
        r['unknown'] = len(unknown.get(r['id'], set()) - ended.get(r['id'], set()))
        r['rerun_later'] = False
        if r['id'] in later:   # its result on this day is not known: the attempts it had made by then, no conclusion
            r['attempts'], r['conclusion'] = max([1, *(j['attempt'] for j in jobs)]), None
            # An attempt over by the end of the day and re-run after it: its result on that day (a green) is lost.
            r['rerun_later'] = later[r['id']] > max([0, *(j['attempt'] for j in jobs)]) > 0
        r['done'] = max((j['done'] for j in jobs), default=None)
        source.took(r['at'])
    unlisted, holes, days, last = 0, 0, {s.date() for s, _ in windows}, end.date() - DAY * (1 if over else 2)
    first = min(days) if days else last
    if history:
        first = history.first_day(first)
    source.intervals = {}
    no_list = [str(first + n * DAY) for n in range((last - first).days + 1) if first + n * DAY not in days]

    def walk(start, stop):
        """(runs listed in [start, stop], runs known to be missing, parts with no saved list): the window and the
        halves ci_demand.py asks for when its total is over the cap."""
        w = windows.get((start, stop))
        if w and (w[0] <= SEARCH_CAP or stop == start):
            # Count absent pages even if an extra page or a duplicate cache entry supplied enough rows.
            required = set(range(1, max(1, (min(SEARCH_CAP, w[0]) + 99) // 100) + 1))
            return len(w[1]), max(0, w[0] - len(w[1])), int(
                w[0] > SEARCH_CAP or len(w[1]) > w[0] or not required <= w[2])
        if not w and (start == stop or not any(start <= s and e <= stop for s, e in windows)):
            return 0, 0, 1
        mid = (start + (stop - start) / 2).replace(microsecond=0)
        parts = [walk(start, mid), walk(mid + dt.timedelta(seconds=1), stop)]
        n, missing, empty = (sum(x) for x in zip(*parts))
        if w:   # its total says how many runs the parts that were not saved hold
            return n, max(missing, w[0] - n), empty
        return n, missing, empty
    for d in sorted(days):
        if d <= last:
            listed, missing, empty = walk(day_start(d), day_start(d) + DAY - dt.timedelta(seconds=1))
            if str(d) in gaps and not missing and not empty:
                empty = 1   # the saved list predates a failed refresh
            source.intervals[str(d)] = dict(listed=listed, missing=missing, holes=empty)
            unlisted, holes = unlisted + missing, holes + empty
    if source.found:
        for d in no_list:
            source.intervals[d] = dict(listed=0, missing=0, holes=1)
    return runs, unlisted, no_list if source.found else [], holes


def read_agents(source, cfg, end, other):
    """Agent runs: the server's run records (docs/fork/run-records.md), or Claude Code transcripts (one per session)."""
    runs, messages = {}, {}
    for where, row in source.lines():
        usage = row.get('usage')
        if name_of(row.get('runId')) and isinstance(usage, dict):
            at, begun = when(row.get('endedAt')), when(row.get('startedAt'))
            if at is None:
                source.refuse(where, 'no endedAt')
            elif at < end and row['runId'] not in runs:
                got = [count(usage.get(k)) for k in ('inputTokens', 'cachedInputTokens', 'cacheCreationTokens',
                                                     'outputTokens')]
                more = [count(usage.get(k)) or 0 for k in ('otherInputTokens', 'otherOutputTokens')]
                known = usage.get('status') in ('complete', 'partial') and None not in got
                runs[row['runId']] = {
                    'id': row['runId'], 'ids': [row['runId'], name_of(row.get('threadId'))], 'at': at, 'start': begun,
                    'provider': name_of(row.get('providerInstanceId')) or 'unknown', 'kind': 'record',
                    'projects': {row.get('projectId'), row.get('projectTitle')},
                    'gap': not known or usage['status'] == 'partial',
                    'tokens': (got[0] + more[0], got[1], got[2], got[3] + more[1]) if known else None}
        elif row.get('type') == 'assistant' and isinstance(row.get('message'), dict):
            m, at, sid = row['message'], when(row.get('timestamp')), name_of(row.get('sessionId'))
            u = m.get('usage')
            if at is None or sid is None or not isinstance(u, dict):
                source.refuse(where, 'an assistant message without session, time or usage')
            elif at < end:
                i, r, w, o = (count(u.get(k)) or 0 for k in ('input_tokens', 'cache_read_input_tokens',
                                                             'cache_creation_input_tokens', 'output_tokens'))
                # One message is written several times while it streams: the copy with the most output is the whole one.
                key = (sid, name_of(m.get('id')) or where)
                if key not in messages or o > messages[key]['tokens'][3]:
                    messages[key] = {'at': at, 'tokens': (i + r + w, r, w, o),
                                     'project': re.split(r'[/\\]', str(row.get('cwd') or '').rstrip('/\\'))[-1]}
        elif not isinstance(row.get('type'), str):   # the other lines of a transcript have a type
            source.refuse(where, 'neither a run record nor a transcript line')
    for (sid, _), m in sorted(messages.items()):
        s = runs.setdefault(sid, {'id': sid, 'ids': [sid], 'at': m['at'], 'start': m['at'], 'provider': 'claude-transcript',
                                  'kind': 'transcript', 'projects': set(), 'gap': False, 'tokens': (0, 0, 0, 0)})
        s['at'], s['start'] = max(s['at'], m['at']), min(s['start'], m['at'])
        s['projects'].add(m['project'])
        s['tokens'] = tuple(a + b for a, b in zip(s['tokens'], m['tokens']))
    return runs


def weighted(tokens):
    total, read, made, out = tokens   # total: every prompt token, cache included
    return (max(0, total - read - made) * WEIGHTS['input'] + made * WEIGHTS['cache_write']
            + read * WEIGHTS['cache_read'] + out * WEIGHTS['output'])


# --- joining ---

class Joined:
    """Every row joined to its changes: by the change it names, else its run id, release or revision."""

    def __init__(self, cfg, events, ci, agents, other, sources):
        self.cfg, self.changes, self.unmatched, self.gaps = cfg, {}, [], []
        self.runs, self.revisions, self.releases = {}, {}, {}
        frozen = {}
        for e in events:   # oldest first: a batch's first list of changes is its list
            if not e['changes']:
                continue
            batch = ('release', e['release']) if e['release'] else \
                ('revision', e['revision']) if e['event'] == 'batched' else None
            if batch and batch[1]:
                first = frozen.setdefault(batch, e['changes'])
                if set(e['changes']) - set(first):   # a part of the batch is fine: one change of it verified
                    self.gap('batch_changed', f'{batch[0]} {shown(batch[1])}: a later row names changes that are not '
                                              'in its first list; they are left out')
                    e['changes'] = [c for c in e['changes'] if c in first]
                    if not e['changes']:
                        e['run'] = e['release'] = e['revision'] = None   # joined to nothing: an unmatched row
                        continue
            for table, key in ((self.runs, e['run']), (self.revisions, e['revision']), (self.releases, e['release'])):
                if key:
                    table.setdefault(key, set()).update(e['changes'])
        for e in events:   # a release that names only its revision
            if e['release'] and e['release'] not in self.releases and e['revision'] in self.revisions:
                self.releases[e['release']] = set(self.revisions[e['revision']])
        marks = {}   # release id: its released and cancelled rows by time (an id can be cancelled and released again)
        for e in events:
            if e['event'] in ('released', 'release_cancelled') and e['release']:
                marks.setdefault(e['release'], []).append((e['at'], e['event'] == 'released'))

        def gone(e):
            """A `released` row with a later cancel of its id (also after another `released` row of it), or a `verified`
            row of a release whose last release before it was cancelled."""
            rows = sorted(marks.get(e['release'], ()))
            if e['event'] == 'released':
                return any(t >= e['at'] and not up for t, up in rows)
            before = [up for t, up in rows if t <= e['at']]
            return bool(before) and not before[-1]
        self.seen = {e['event'] for e in events} | cfg['recorded']
        self.quality = []
        for e in events:
            ids = set(e['changes']) or self.runs.get(e['run']) or self.releases.get(e['release']) \
                or self.revisions.get(e['revision']) or ()
            if e['event'] in QUALITY:
                self.quality.append((e['at'], e['event']))
            if not ids:
                self.lost('releases' if e['release'] else 'events', e['at'], event=e['event'], revision=e['revision'],
                          run=e['run'], release=e['release'])
            if e['event'] in ('released', 'verified') and e['release'] and gone(e):
                continue   # its changes wait for the next release
            for c in sorted(ids):
                self.change(c)['events'].append(e)
        self.ci, self.agents = [], []
        for r in sorted(ci.values(), key=lambda r: (r['at'], r['id'])):
            ids = sorted(self.runs.get(r['id']) or self.revisions.get(r['revision']) or ())
            self.ci.append((r, ids))
            if not ids:
                self.lost('ci_runs', r['at'], run=r['id'], revision=r['revision'], workflow=r['workflow'],
                          minutes=round(r['minutes'], 2))
            for c in ids:   # a shared run counts once: each change carries its part
                cost = self.change(c)
                cost['minutes'] += r['minutes'] / len(ids)
                cost['runs'] += 1 / len(ids)
                cost['attempts'] += r['attempts'] / len(ids)
                cost['no_jobs'] += r['no_jobs']
                if cfg['greenWorkflow'] and r['workflow'] == cfg['greenWorkflow'] and r['conclusion'] == 'success' \
                        and r['done'] and not r['no_jobs'] and not r['unknown']:   # else its green time is not known
                    cost['events'].append({'event': 'green', 'at': r['done'], 'revision': r['revision']})
        for a in sorted(agents.values(), key=lambda a: (a['at'], a['id'])):
            ids = sorted(next((self.runs[i] for i in a['ids'] if i in self.runs), ()))
            if not ids and not a['projects'] & cfg['agentProjects']:
                other['agents'] += 1
                continue
            sources['agents'].took(a['at'])
            self.agents.append((a, ids))
            if not ids:
                self.lost('agent_runs', a['at'], run=a['id'], provider=a['provider'],
                          raw_tokens=a['tokens'] and a['tokens'][0] + a['tokens'][3])
            for c in ids:
                ch = self.change(c)
                ch['events'].append({'event': 'started', 'at': a['start'] or a['at'], 'revision': None})
                add_tokens(ch['tokens'], a, len(ids))
        if len({a['kind'] for a, _ in self.agents}) > 1:
            self.gap('agents_twice', 'agents/ holds run records and transcripts: the same work may be counted twice')

    def gap(self, kind, text):
        if (kind, text) not in self.gaps:
            self.gaps.append((kind, text))

    def lost(self, kind, at, **row):
        self.unmatched.append((kind, at, {**row, 'at': iso(at)}))

    def change(self, c):
        return self.changes.setdefault(c, {'id': c, 'events': [], 'minutes': 0, 'runs': 0, 'attempts': 0, 'no_jobs': 0,
                                           'tokens': {}})


def add_tokens(table, agent, parts=1):
    t = table.setdefault(agent['provider'], {'runs': 0, 'gaps': 0, 'raw': None, 'weighted': None})
    t['runs'] += 1 / parts
    t['gaps'] += agent['gap']
    if agent['tokens']:
        t['raw'] = (t['raw'] or 0) + (agent['tokens'][0] + agent['tokens'][3]) / parts
        t['weighted'] = (t['weighted'] or 0) + weighted(agent['tokens']) / parts


def tidy(v):
    """Rounded for the file: whole numbers where they are whole."""
    if isinstance(v, float):
        v = round(v, 2)
        return int(v) if v == int(v) else v
    if isinstance(v, dict):
        return {k: tidy(x) for k, x in v.items()}
    return [tidy(x) for x in v] if isinstance(v, list) else v


def row_of(ch, joined, sources, end):
    """One change: its state, milestones, the time of each stage, its holds and its cost."""
    cfg, events = joined.cfg, sorted(ch['events'], key=lambda e: e['at'])
    at = lambda *kinds: [e['at'] for e in events if e['event'] in kinds]
    merged, verified = min(at('merged'), default=None), min(at('verified'), default=None)
    # The release that was verified first, when several releases hold the change.
    first = next((e.get('release') for e in events if e['event'] == 'verified'), None)
    released = min((e['at'] for e in events if e['event'] == 'released' and (not first or e['release'] == first)),
                   default=None)
    greens = [t for t in at('green') if not merged or t <= merged]
    m = {'accepted': min(at('accepted'), default=None), 'started': min(at('started'), default=None),
         'first_push': min(at('pushed'), default=None), 'green': max(greens, default=None),
         'ready': min(at('ready'), default=None), 'merged': merged, 'released': released, 'verified': verified}
    if m['accepted'] and m['started'] and m['started'] < m['accepted']:
        m['started'] = m['accepted']   # the run that took the work up began before it was accepted: no queue
    stages, complete = {}, True
    order = [s for _, _, s in sorted((m[s], i, s) for i, s in enumerate(cfg['stages']) if m[s])]
    for stage in cfg['stages']:   # from the latest earlier milestone, so stages add up to the whole also out of order
        complete = complete and m[stage] is not None
        if complete and stage != 'accepted':
            i = order.index(stage)
            stages[stage] = (m[stage] - m[order[i - 1]]).total_seconds() if i else 0
    closing = [e['event'] for e in events if e['event'] in ('closed', 'reopened')]
    stop, held, since = verified or end, 0, None
    for e in events:
        if e['event'] == 'held' and since is None:
            since = e['at']
        elif e['event'] == 'unheld' and since is not None:
            held, since = held + max(0, (min(e['at'], stop) - since).total_seconds()), None
    if since is not None:
        held += max(0, (stop - since).total_seconds())
    state = 'delivered' if verified else 'dropped' if not merged and closing[-1:] == ['closed'] else \
        'held' if since is not None else 'released_not_verified' if released else 'merged_not_released' if merged else 'open'
    labels = {k: next((e[k] for e in reversed(events) if e.get(k)), None) for k in LABELS}
    reviews = [e for e in events if e['event'] == 'review']
    rounds = len({e['revision'] for e in reviews if e['revision']}) + sum(not e['revision'] for e in reviews)
    has_ci, has_agents = sources['ci'].rows > 0, sources['agents'].rows > 0
    elapsed = (verified - m['accepted']).total_seconds() if verified and m['accepted'] else None
    if elapsed is not None and elapsed < 0:
        joined.gap('time_order', f'change {shown(ch["id"])}: verified before it was accepted; its elapsed time is left out')
        elapsed = None
    return {'change': ch['id'], 'state': state, **labels, 'milestones': {k: iso(v) for k, v in m.items()},
            'missing': [s for s in cfg['stages'] if m[s] is None], 'stages_s': stages,
            'elapsed_s': elapsed,
            'age_s': (end - m['accepted']).total_seconds() if m['accepted'] and state not in ('delivered', 'dropped') else None,
            'held_s': held, 'closed_at': iso(max(at('closed'), default=None)) if state == 'dropped' else None,
            'runner_minutes': ch['minutes'] if has_ci and not ch['no_jobs'] else None, 'ci_runs': ch['runs'] if has_ci else None,
            'ci_attempts': ch['attempts'] if has_ci else None, 'ci_runs_without_jobs': ch['no_jobs'],
            'wakes': len(at('wake')) if 'wake' in joined.seen else None,
            'review_rounds': rounds if 'review' in joined.seen else None,
            'tokens': ch['tokens'] if has_agents else None}


# --- numbers ---

def pct(pairs, p):
    """Nearest-rank percentile of (value, weight) pairs, or None."""
    pairs, total = sorted(pairs), sum(w for _, w in pairs)
    run = 0
    for v, w in pairs:
        run += w
        if run >= total * p / 100 - 1e-9:
            return v
    return None


def stats(values):
    got = [(v, 1) for v in values if v is not None]
    return {'n': len(got), 'missing': len(values) - len(got), 'p50': pct(got, 50), 'p90': pct(got, 90)}


def window(days, rows, joined, backlog):
    """The changes delivered on `days`, and what went wrong on them."""
    names = {str(d) for d in days}
    got = [r for r in rows if r['state'] == 'delivered' and r['milestones']['verified'][:10] in names]
    return {'days': sorted(names), 'changes': got, 'open_at_end': backlog(max(days)) if days else None,
            'quality': {q: sum(k == q and str(t.date()) in names for t, k in joined.quality) if q in joined.seen else None
                        for q in QUALITY}}


def numbers(w, stages):
    """A window's numbers per delivered change. None: not recorded, or nothing delivered."""
    rows, n = w['changes'], len(w['changes'])

    def each(key):
        got = [r[key] for r in rows if r[key] is not None]
        return sum(got) / len(got) if got else None
    tokens = {}
    for r in rows:
        for p, t in (r['tokens'] or {}).items():
            s = tokens.setdefault(p, {'changes': 0, 'gaps': 0, 'raw': None, 'weighted': None})
            s['changes'] += 1
            s['gaps'] += t['gaps']
            for k in ('raw', 'weighted'):
                if t[k] is not None:
                    s[k] = (s[k] or 0) + t[k] / n   # per delivered change, also one this provider did not work on
    return {'days': len(w['days']), 'delivered': n, 'open_at_end': w['open_at_end'],
            'elapsed_s': stats([r['elapsed_s'] for r in rows]), 'held_s': stats([r['held_s'] for r in rows]),
            'stages_s': {s: stats([r['stages_s'].get(s) for r in rows]) for s in stages if s != 'accepted'},
            'per_change': {k: each(k) for k in ('runner_minutes', 'ci_runs', 'ci_attempts', 'wakes', 'review_rounds')},
            'tokens_per_change': tokens,
            'quality_per_100': {q: 100 * v / n if n and v is not None else None for q, v in w['quality'].items()}}


def compare(before, after, stages):
    """1 - after/before median elapsed time over changes of the same area, risk and size, and why it is no claim yet."""
    strata = lambda w: {} if not w else {
        s: [r['elapsed_s'] for r in w['changes'] if r['elapsed_s'] is not None and tuple(r[k] for k in LABELS) == s]
        for s in {tuple(r[k] for k in LABELS) for r in w['changes']} if None not in s}
    b, a = strata(before), strata(after)
    both = sorted(s for s in b if b[s] and a.get(s))
    old = [(v, len(a[s]) / len(b[s])) for s in both for v in b[s]]   # before, in the mix of kinds that after has
    new = [(v, 1) for s in both for v in a[s]]
    out = {'matched_before': len(old), 'matched_after': len(new),
           'unmatched_before': len(before['changes']) - len(old), 'unmatched_after': len(after['changes']) - len(new)}
    for p in (50, 90):
        out[f'before_p{p}_s'], out[f'after_p{p}_s'] = pct(old, p), pct(new, p)
    out['improvement_pct'] = 100 * (1 - out['after_p50_s'] / out['before_p50_s']) if new and out['before_p50_s'] else None
    why = [f'{name}: {len(w["days"])} of {WINDOW} active days' for name, w in (('before', before), ('after', after))
           if len(w['days']) < WINDOW]
    if out['improvement_pct'] is None:
        why.append('no changes of the same area, risk and size on both sides')
    elif out['improvement_pct'] <= 0:
        why.append('the median did not fall')
    if new and out['after_p90_s'] > out['before_p90_s']:
        why.append('p90 rose')
    if before['open_at_end'] is not None and after['open_at_end'] is not None \
            and after['open_at_end'] > before['open_at_end']:
        why.append('the backlog grew')
    qb, qa = (numbers(w, stages)['quality_per_100'] for w in (before, after))
    for q in QUALITY:
        if qb[q] is None or qa[q] is None:
            why.append(f'{q}: not recorded')
        elif qa[q] > qb[q]:
            why.append(f'{q}: rose')
    return {**out, 'savings_shown': not why, 'why_not': why}


def backlog_at(rows):
    def count_at(day):
        end = iso(day_start(day + DAY))
        gone = lambda r: r['milestones']['verified'] or r['closed_at']
        return sum(bool(r['milestones']['accepted']) and r['milestones']['accepted'] < end
                   and not (gone(r) and gone(r) < end) for r in rows)
    return count_at


def over(day):
    return day_start(day + DAY).timestamp() <= now()


def build(cfg, args, day, is_over):
    """(the snapshot without its comparisons, the windows per rollout, gaps)."""
    end = day_start(day + DAY)
    sources = {k: Source(os.path.join(args.archive, k)) for k in ('events', 'releases', 'agents')}
    sources['ci'] = Source(args.cache)
    sources['ci'].history = getattr(args, 'history', None)
    other, ignored = {'events': 0, 'agents': 0}, {}
    events = sorted(read_events(sources['events'], cfg, end, other, ignored)
                    + read_events(sources['releases'], cfg, end, other, ignored), key=lambda e: e['at'])
    ci, unlisted, no_list, holes = read_ci(sources['ci'], cfg, end, over=is_over)
    joined = Joined(cfg, events, ci, read_agents(sources['agents'], cfg, end, other),
                    other, sources)
    rows = [row_of(ch, joined, sources, end) for _, ch in sorted(joined.changes.items())]
    rows = json.loads(json.dumps(tidy(rows)))   # as a frozen baseline reads back
    today, recent = str(day), end - WINDOW * DAY
    for name, s in sources.items():
        if not s.found or not s.rows:
            joined.gap('source_' + ('empty' if s.found else 'missing'), f'{name}: no row of this project, its numbers are null')
        if s.bad:
            joined.gap('bad_rows', f'{name}: {s.bad} not read, first {s.where[0]}')
    providers = {}
    for a, _ in joined.agents:
        if a['at'] >= recent:
            add_tokens(providers, a)
    for p in cfg['providers']:
        if p not in providers:
            providers[p] = {'runs': 0, 'gaps': 0, 'raw': None, 'weighted': None}
            joined.gap('provider_missing', f'{shown(p)}: no run in the last {WINDOW} days')
    no_jobs = sum(r['no_jobs'] for r, _ in joined.ci)
    if no_jobs:
        joined.gap('runs_without_jobs', f'{no_jobs} CI runs have not all their jobs saved, or jobs of a newer attempt '
                   'than their saved list page: run ci_demand.py again')
    delivered = [r for r in rows if r['state'] == 'delivered']
    never = [s for s in cfg['stages'] if delivered and not any(r['milestones'][s] for r in delivered)]
    if never:   # #2740: one milestone the project does not record leaves every stage from it on without a number
        joined.gap('stage_never_recorded', f'no delivered change has {", ".join(never)}: no stage from there on has a '
                   'number; name in `stages` only the milestones this project records')
    rerun = sum(r['rerun_later'] for r, _ in joined.ci)
    if rerun:
        joined.gap('runs_rerun_later', f'{rerun} CI runs were over by the end of this day and re-run after it: their '
                   'result on this day is not known, so none of them is green on it')
    if unlisted or no_list or holes:
        joined.gap('runs_not_listed', f'{unlisted} CI runs are on list pages that were not saved, {len(no_list)} days '
                   f'have no list{f" (first {no_list[0]})" if no_list else ""}, {holes} parts of busy days have no '
                   'list: run ci_demand.py again for them')
    active = sorted({e['at'].date() for ch in joined.changes.values() for e in ch['events']}
                    | {t.date() for t, _ in joined.quality})   # a miss that joins to no change still counts
    backlog = backlog_at(rows)
    windows, starts = {}, [t for t, _ in cfg['rollouts']] + [end]
    for i, (t, name) in enumerate(cfg['rollouts']):
        if t < end:   # a day with the rollout in its middle is on neither side
            windows[name] = tuple(window(days, rows, joined, backlog) for days in (
                [d for d in active if day_start(d + DAY) <= t][-WINDOW:],
                [d for d in active if t <= day_start(d) and day_start(d + DAY) <= starts[i + 1]][:WINDOW]))
    unmatched = {}
    for kind, at, row in joined.unmatched:
        u = unmatched.setdefault(kind, {'total': 0, 'today': []})
        u['total'] += 1
        if str(at.date()) == today:   # each row is listed in the snapshot of its own day
            u['today'].append(row)
    changed = {ch['id'] for ch in joined.changes.values() if any(str(e['at'].date()) == today for e in ch['events'])}
    going = [r for r in rows if r['state'] not in ('delivered', 'dropped')]
    total = sum(r['minutes'] for r, _ in joined.ci)
    doc = {'v': FORMAT, 'project': cfg['project'], 'day': today,
           'rollout': next((n for t, n in reversed(cfg['rollouts']) if t < end), 'pre-rollout'),
           'coverage': {k: s.report() for k, s in sources.items()}, 'ignored_events': ignored,
           'other_projects_rows': other, 'unmatched': unmatched,
           'ci': {'runs': len(joined.ci), 'runner_minutes': total if joined.ci and not no_jobs else None,
                  'unmatched_minutes': sum(r['minutes'] for r, ids in joined.ci if not ids)
                  if joined.ci and not any(r['no_jobs'] for r, ids in joined.ci if not ids) else None,
                  'jobs_result_unknown': sum(r['unknown'] for r, _ in joined.ci)},
           'providers_last_days': providers,
           'states': {s: sum(r['state'] == s for r in rows) for s in sorted({r['state'] for r in rows})},
           'undelivered': {s: stats([r['age_s'] for r in going if r['state'] == s]) for s in sorted({r['state'] for r in going})},
           'last_days': numbers(window(active[-WINDOW:], rows, joined, backlog), cfg['stages']),
           'changes': [r for r in rows if r['change'] in changed or r['state'] not in ('delivered', 'dropped')]}
    if unlisted or no_list or holes:
        doc['ci']['intervals'] = {d: w for d, w in sources['ci'].intervals.items() if w['missing'] or w['holes']}
    if sources['ci'].history and day == args.publish_day:
        args.history.publish(sources['ci'].intervals, joined.ci, rows, sources['ci'].bad)
    return tidy(doc), tidy_windows(windows), joined


def tidy_windows(windows):
    return {k: tuple(json.loads(json.dumps(tidy(w))) for w in v) for k, v in windows.items()}


def load(path, part):
    """A file this tool wrote (with its `part`), or None when there is none. A baseline nobody can read is an error, not a new start."""
    try:
        with open(path, encoding='utf-8') as f:
            doc = json.load(f)
        if doc['v'] == FORMAT and isinstance(doc[part], dict):
            return doc
    except FileNotFoundError:
        return None
    except (ValueError, RecursionError, KeyError, TypeError):
        pass
    raise ValueError(f'{path} is damaged or of another version: move it away to start a new one')


def settled(w):
    """What a frozen window is checked by: its days, backlog, misses and each change's kind and elapsed time (later
    rows of a delivered change, such as one more review, do not change it)."""
    return {'days': w['days'], 'open_at_end': w['open_at_end'], 'quality': w['quality'],
            'changes': sorted((r['change'], *(str(r[k]) for k in LABELS), str(r['elapsed_s']),
                               r['milestones']['verified']) for r in w['changes'])}


def baseline(cfg, folder, windows, joined, hold=None):
    """The window before the first rollout, frozen the first time it holds a delivered change (not by a run whose
    files hold fewer rows than before or miss CI pages: `hold` says why)."""
    if not windows:
        return None
    path = os.path.join(folder, 'baseline.json')
    at, name = cfg['rollouts'][0]
    new = {'v': FORMAT, 'project': cfg['project'], 'before_rollout': name, 'at': iso(at), 'window': windows[name][0]}
    old = load(path, 'window')
    if old is None:
        if not new['window']['changes'] or hold:
            joined.gap(*('baseline_not_frozen', hold) if hold
                       else ('baseline_empty', f'no delivered change before {name}: nothing to compare with yet'))
            return None
        write(path, new)
        return new
    if {k: v for k, v in old.items() if k != 'window'} != {k: v for k, v in new.items() if k != 'window'} \
            or settled(old['window']) != settled(new['window']):
        joined.gap('baseline_differs', 'the files now give another baseline than the frozen one; the frozen one is used')
    return old


def snapshot(cfg, args, day):
    """(document, path, what happened to the file)"""
    is_over = over(day)   # once: a day that ends during the run is judged one way throughout
    doc, windows, joined = build(cfg, args, day, is_over)
    top = os.path.join(args.state, cfg['project'])
    folder = os.path.join(top, doc['rollout'])
    for d in (args.state, top, folder):
        private_folder(d)
    path = os.path.join(folder, f'{day}.json')
    # The saved snapshots of this day, also under another rollout (the config's rollouts changed since), and those of
    # the newest day before it: rows only add up, so fewer than there means rows were lost.
    saved = sorted(glob.glob(os.path.join(glob.escape(top), '*', f'{day}.json')))
    days = {}
    for p in glob.glob(os.path.join(glob.escape(top), '*', '*.json')):
        with contextlib.suppress(ValueError):
            if dt.date.fromisoformat(os.path.basename(p)[:-5]) < day:
                days.setdefault(os.path.basename(p)[:-5], []).append(p)

    def lost(paths):
        """(what has fewer rows now, the snapshots that hold more)"""
        rows, fuller = set(), []
        for p in sorted(paths):
            with contextlib.suppress(ValueError, AttributeError, TypeError, KeyError):   # damaged: not compared
                old = load(p, 'coverage')['coverage']
                got = {f'{k} {old[k]["rows"]} -> {s["rows"]}' for k, s in doc['coverage'].items()
                       if k in old and s['rows'] < old[k]['rows']}
                rows, fuller = rows | got, fuller + [p] * bool(got)
        return ', '.join(sorted(rows)), fuller
    fewer, fuller = lost(saved)
    before = max(days, default=None)
    shrunk = lost(days[before])[0] if before else ''
    if shrunk:
        joined.gap('coverage_lost', f'fewer rows than the snapshot of {before} ({shrunk}): rows were lost')
    ci_gaps = sorted({k for k, _ in joined.gaps} & {'runs_without_jobs', 'runs_not_listed'})
    hold = 'files that hold fewer rows than a saved snapshot freeze nothing' if fewer or shrunk else \
        f'CI pages are missing ({", ".join(ci_gaps)}): it is frozen once they are saved' if ci_gaps else None
    base = baseline(cfg, top, windows, joined, hold=hold)
    doc['rollouts'] = {name: {
        'before': numbers(before, cfg['stages']), 'after': numbers(after, cfg['stages']),
        'against_before': compare(before, after, cfg['stages']),
        'against_baseline': compare(base['window'], after, cfg['stages']) if base else None}
        for name, (before, after) in windows.items()}
    doc['gaps'] = [{'kind': k, 'text': t} for k, t in joined.gaps]
    doc['final'] = is_over and not ci_gaps   # else open: the next run without --day makes it again
    doc = tidy(doc)
    if fewer:
        doc['gaps'].append({'kind': 'coverage_lost', 'text': f'fewer rows than the saved snapshot of this day ({fewer}): '
                            'the saved one is kept'})
        return doc, fuller[0], 'kept'
    what = 'written' if write(path, doc) else 'unchanged'
    for p in saved:   # one snapshot per day: the one under the rollout the config names now
        with contextlib.suppress(FileNotFoundError):
            if not os.path.samefile(p, path):   # not by name: a rollout renamed by letter case is the same folder
                os.unlink(p)
    return doc, path, what


def open_days(cfg, state, today):
    """The days a run without --day makes: today so far, every day after the newest saved snapshot (none were made
    while no event came), and every earlier day whose saved snapshot is open: made before its day was over or while
    CI pages of it were missing (`final` false), or damaged. Snapshots of older versions (no `final`) were made after
    their day: final unless they explicitly recorded missing CI pages. A day still open is finished by the
    next run, and a day once final is made again only with --day."""
    top, final = os.path.join(state, cfg['project']), {}
    for p in glob.glob(os.path.join(glob.escape(top), '*', '*.json')):
        try:
            day = dt.date.fromisoformat(os.path.basename(p)[:-5])
        except ValueError:
            continue
        try:
            doc = load(p, 'coverage')
        except ValueError:
            doc = {'final': False}   # damaged: made again
        if doc is not None:   # None: gone since the listing (another run tidied it)
            gaps = doc.get('gaps', [])
            known_gap = not isinstance(gaps, list) or any(
                isinstance(g, dict) and g.get('kind') in ('runs_not_listed', 'runs_without_jobs') for g in gaps)
            final[day] = final.get(day, True) and doc.get('final', not known_gap) is True
    newest = max([d for d in final if d <= today], default=today)
    return sorted({d for d, ok in final.items() if not ok and d <= today}
                  | {newest + n * DAY for n in range(1, (today - newest).days + 1)} | {today})


def span(s):
    if s is None:
        return '-'
    s = int(s)
    return f'{s // 86400}d{s % 86400 // 3600:02d}h' if s >= 86400 else f'{s // 3600}h{s % 3600 // 60:02d}m'


def text(doc, path, what):
    w = doc['last_days']
    val = lambda v: '-' if v is None else v
    out = [f'{doc["project"]} {doc["day"]} (rollout {doc["rollout"]}): {what} {path}'
           + ('' if doc.get('final', True) else ' (open: the next run makes it again)'),
           f'last {w["days"]} active days: {w["delivered"]} delivered, accepted to verified p50 '
           f'{span(w["elapsed_s"]["p50"])}, p90 {span(w["elapsed_s"]["p90"])} (n {w["elapsed_s"]["n"]})',
           '  stages p50/p90: ' + ', '.join(f'{k} {span(v["p50"])}/{span(v["p90"])} (n {v["n"]})'
                                            for k, v in w['stages_s'].items()),
           '  per delivered change: ' + ', '.join(f'{k} {val(v)}' for k, v in w['per_change'].items())]
    out += [f'  tokens {shown(p)}: raw {val(t["raw"])}, weighted {val(t["weighted"])}, {t["gaps"]} runs with gaps'
            for p, t in w['tokens_per_change'].items()]
    out += [f'not delivered, {s}: {v["n"] + v["missing"]}, age p50 {span(v["p50"])}, p90 {span(v["p90"])}'
            for s, v in doc['undelivered'].items()]
    if doc['ci']['jobs_result_unknown']:
        out.append(f'CI jobs GitHub never finished (result unknown, no minutes counted): {doc["ci"]["jobs_result_unknown"]}')
    out += [f'unmatched {k}: {u["total"]}, {len(u["today"])} on this day' for k, u in doc['unmatched'].items()]
    for name, r in doc['rollouts'].items():
        for against in ('against_before', 'against_baseline'):
            c = r[against]
            if c:
                got = '-' if c['improvement_pct'] is None else f'{c["improvement_pct"]}%'
                out.append(f'{name} {against.replace("_", " ")}: {got} (n {c["matched_before"]} and {c["matched_after"]}); '
                           + ('savings shown' if c['savings_shown'] else 'no claim: ' + '; '.join(c['why_not'])))
    return '\n'.join(out + [f'GAP {g["kind"]}: {g["text"]}' for g in doc['gaps']])


def main(argv=None, history=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    for name, what in (('config', "the project's JSON file"), ('archive', 'the folder of exported rows'),
                       ('cache', 'the --cache folder of ci_demand.py'), ('state', 'the private folder for snapshots')):
        ap.add_argument(f'--{name}', required=True, help=what)
    ap.add_argument('--day', help='make this UTC day only (default: today so far and every day still open)')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    try:
        today = dt.datetime.fromtimestamp(now(), dt.timezone.utc).date()
        day = dt.date.fromisoformat(args.day) if args.day else None
        if day is not None and day > today:
            raise ValueError(f'--day {day} has not begun yet (UTC)')
        state_folder(args.state, (('archive', args.archive), ('cache', args.cache)))
        cfg = read_config(args.config)
        args.history, args.publish_day = history, today
        if history:
            history.begin(cfg['repo'])
        made = [snapshot(cfg, args, d) for d in ([day] if day else open_days(cfg, args.state, today))]
    except (ValueError, OSError) as e:
        print(f'scorecard: {shown(e)}', file=sys.stderr)
        return 2
    doc, path, what = made[-1]   # the newest day in full; the earlier ones made by this run in one line each
    others = [{'day': d['day'], 'file': p, 'result': w, 'final': d['final'], 'gaps': len(d['gaps'])}
              for d, p, w in made[:-1]]
    if args.json:
        print(json.dumps({**doc, 'file': path, 'result': what, 'also_made': others}, indent=1))
    else:
        print('\n'.join([f'{cfg["project"]} {o["day"]}: {o["result"]} {o["file"]}, {o["gaps"]} gaps'
                         + ('' if o['final'] else ' (open)') for o in others] + [text(doc, path, what)]))
    return 3 if any(d['gaps'] for d, _, _ in made) else 0


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    sys.exit(main())
