"""How many GitHub-hosted jobs a repository started in the last 10 minutes and the last hour (#2438).

The run caps of slot-filler (writer starts), catch-up-rebase (pushes) and schedule-kick (head dispatches) hold work
while these counts are high. GitHub blocked the fork's Actions on 12-12 for hosted compute (about 400 hosted jobs an
hour); a run is a poor stand-in for that (some start one job for a few seconds, others ten for many minutes), and a
job on a self-hosted runner costs GitHub nothing. So only a job that a GitHub-hosted runner took counts: its
`runner_group_name` is "GitHub Actions" (a self-hosted runner's group is its own, "Default" by default; a skipped job,
or one cancelled before a runner took it, has none). It counts at its `started_at`. Every attempt counts (a re-run
uses runners again).

count(get, repo, now, cache_path, page) -> (jobs started in the last 10 minutes, in the last hour). `get(path)` is
the caller's GET of a REST path (`repos/OWNER/NAME/...`, no leading slash) that returns the parsed JSON answer and
raises on any failure; `page` is the page size its answers allow; `cache_path` None: no cache (a dry run);
save=False: the cache is read, never written (a status). Callers with a thread-safe GET can pass a bounded pool's
ordered map as map_jobs to overlap independent job lists. Calls: the runs created in the last hour (one page of `page`
runs each), then each run's jobs (`filter=all`), except for a run the cache already holds as finished at
the same attempt and a run GitHub skipped. A count younger than COUNT_TTL_S is answered from the cache with no call.

State (the question of every stateful change): the cache is one JSON file the caller names, written to a temporary
file and renamed, so a half-written one is never read. A missing, unreadable, damaged, other-format or other-repository
file, a time in it that cannot be read or is ahead of the clock: everything is read again (it costs calls, never a
wrong count). Only finished runs are kept as final; an unfinished one is read again each count, also when it was
created before the hour (a long run). Any failed read raises CountError: never a partial count, which would read low
and open the cap. What was read before the failure is kept, so the next count is cheaper. A failed write only costs
the cache. A complete refresh renews the count even for an unchanged or empty run list. Callers
can ask last_complete for a bounded fallback. A failed refresh never advances its time or replaces it with
a partial total. Other callers hold work on CountError, with their existing longest-hold escape.
"""
import datetime
import json
import os
import tempfile
import urllib.parse

# The caps' defaults, one source for every caller (#2438). GitHub blocked the fork's Actions on 12-12 after about 2000
# hosted jobs in 5 hours (about 400 an hour); on 12-22 an hour of 352 hosted jobs (109 runs) went through. 320 an
# hour is 80% of the block's rate, and above that hour less the about 60 jobs Fork release no longer starts for a run
# a newer push cancels; 80 in 10 minutes lets a short burst through (a 480 an hour pace) that the hour cap then
# stops. JOBS_PER_RUN: what a start or a push is taken to add before GitHub shows its jobs (a Fork tests run of a
# pull request: 173 hosted jobs in 19 runs, about 9 each).
JOBS_PER_10_MINUTES = 80
JOBS_PER_HOUR = 320
JOBS_PER_RUN = 10
MOST_JOBS = 5000                    # the highest cap a config may set
MOST_JOBS_PER_RUN = 500

FORMAT = 1
HOSTED_GROUP = 'GitHub Actions'     # runner_group_name of a GitHub-hosted runner's job
COUNT_TTL_S = 120                   # a count this young is answered from the cache
MAX_RUNS = 600                      # runs one count reads at most (an hour): more than that is CountError
MAX_JOB_PAGES = 5                   # jobs pages of one run at most
STARTED = ('in_progress', 'completed')


def cache_name(repo):
    """The cache file's name for a repository (callers keep it in their own state folder)."""
    return 'hosted-jobs-' + repo.lower().replace('/', '--') + '.json'


class CountError(Exception):
    """The jobs could not all be read: no count (callers fail closed)."""


def _iso(t):
    return t.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _time(v):
    if not isinstance(v, str):
        return None
    try:
        t = datetime.datetime.fromisoformat(v.replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else None


def hosted_starts(jobs):
    """The start times (ISO text) of the jobs a GitHub-hosted runner took."""
    out = []
    for j in jobs:
        if not isinstance(j, dict) or j.get('runner_group_name') != HOSTED_GROUP:
            continue
        if j.get('status') not in STARTED or j.get('conclusion') == 'skipped':
            continue
        t = _time(j.get('started_at'))
        if t is None:
            raise CountError(f'a hosted job without a start time (job {j.get("id")})')
        out.append(_iso(t))
    return sorted(out)


def _load(path, repo, now):
    if path is None:
        return {}
    try:
        with open(path) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(st, dict) or st.get('format') != FORMAT or st.get('repo') != repo.lower():
        return {}
    at = _time(st.get('at'))
    if at is None or at > now:
        return {}
    runs = st.get('runs')
    good = {}
    for rid, e in (runs.items() if isinstance(runs, dict) else ()):
        if (isinstance(e, dict) and type(e.get('attempt')) is int and type(e.get('done')) is bool
                and isinstance(e.get('starts'), list) and all(_time(s) for s in e['starts'])):
            good[rid] = e
    return dict(st, runs=good)


def _save(path, st):
    if path is None:
        return
    try:
        d = os.path.dirname(path) or '.'
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix='.hosted-jobs-', suffix='.part')
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(st, f, sort_keys=True)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
    except OSError:
        pass        # costs only the cache


def _pages(get, path, key, page, most, what):
    """Every row of a paged list answer (`key`: its list), read until total_count; past `most` pages: CountError."""
    rows, n = [], 1
    while True:
        sep = '&' if '?' in path else '?'
        try:
            got = get(f'{path}{sep}per_page={page}&page={n}')
        except Exception as e:  # noqa: BLE001 - any failed read: no count (the caller's error is the cause)
            raise CountError(f'{what}: {" ".join(str(e).split())[:200]}') from e
        total = got.get('total_count') if isinstance(got, dict) else None
        part = got.get(key) if isinstance(got, dict) else None
        if type(total) is not int or not isinstance(part, list):
            raise CountError(f'{what}: an answer without total_count or {key}')
        rows += part
        if len(rows) >= total:
            return rows
        if not part:
            raise CountError(f'{what}: got only {len(rows)} of {total} rows')
        if n >= most:
            raise CountError(f'{what}: more than {most * page} rows ({total}); not counted')
        n += 1


def _totals(st):
    ten, hour = st.get('ten'), st.get('hour')
    if type(ten) is int and type(hour) is int and 0 <= ten <= hour:
        return {'ten': ten, 'hour': hour}


def last_complete(cache_path, repo, now, max_age):
    """The last complete totals and their original timestamp. Partial reads can only increase the reservation."""
    st = _load(cache_path, repo, now)
    at = _time(st.get('at'))
    totals = _totals(st) or (_totals(st['lastGood']) if isinstance(st.get('lastGood'), dict) else None)
    if not totals or at is None or now - at >= max_age:
        return None
    starts = [_time(s) for e in st['runs'].values() for s in e['starts']]
    return (max(totals['ten'], sum(t >= now - datetime.timedelta(minutes=10) for t in starts)),
            max(totals['hour'], sum(t >= now - datetime.timedelta(hours=1) for t in starts)), at)


def count(get, repo, now, cache_path, page=100, ttl=None, save=True, *, map_jobs=map):
    ttl = COUNT_TTL_S if ttl is None else ttl
    st = _load(cache_path, repo, now)
    at = _time(st.get('at'))
    if at is not None and (now - at).total_seconds() < ttl and _totals(st):
        return st['ten'], st['hour']
    hour_ago, ten_ago = now - datetime.timedelta(hours=1), now - datetime.timedelta(minutes=10)
    old = st.get('runs') or {}
    query = urllib.parse.urlencode({'created': f'>={_iso(hour_ago)}'})
    listed = _pages(get, f'repos/{repo}/actions/runs?{query}', 'workflow_runs', page, -(-MAX_RUNS // page),
                    f'runs of {repo}')
    runs, failed = {}, None
    todo, seen = [], set()
    for r in listed:
        if not isinstance(r, dict) or type(r.get('id')) is not int:
            raise CountError(f'runs of {repo}: a run without an id')
        rid, attempt = str(r['id']), r.get('run_attempt') if type(r.get('run_attempt')) is int else 0
        if rid in seen:     # a run that moved to the next page while the pages were read
            continue
        seen.add(rid)
        done = r.get('status') == 'completed'
        e = old.get(rid)
        if e is not None and e['done'] and e['attempt'] == attempt and done:
            runs[rid] = e
        elif done and r.get('conclusion') == 'skipped':
            runs[rid] = {'attempt': attempt, 'done': True, 'starts': []}
        else:
            todo.append((rid, attempt, done))
    for rid, e in old.items():      # created before the hour: a long run still going, or one that started jobs lately
        if rid not in seen:
            if not e['done']:
                todo.append((rid, e['attempt'], None))
            elif any(_time(s) >= hour_ago for s in e['starts']):
                runs[rid] = e

    def read_run(row):
        rid, attempt, done = row
        try:
            jobs = _pages(get, f'repos/{repo}/actions/runs/{rid}/jobs?filter=all', 'jobs', page, MAX_JOB_PAGES,
                          f'jobs of run {rid} of {repo}')
            starts = hosted_starts(jobs)
        except CountError as e:
            return rid, e
        finished = all(isinstance(j, dict) and j.get('status') == 'completed' for j in jobs)
        if done is None:    # not in the list: finished when every job is (GitHub lists them all with filter=all)
            done = bool(jobs) and finished
            attempt = max([attempt] + [j['run_attempt'] for j in jobs
                                       if isinstance(j, dict) and type(j.get('run_attempt')) is int])
        return rid, {'attempt': attempt, 'done': bool(done and finished), 'starts': starts}

    # Keep the first error in list order and publish just one cache, after every read has settled.
    for rid, result in map_jobs(read_run, todo):
        if isinstance(result, CountError):
            failed = failed or result
            if rid in old:   # keep tracking a long run even after it falls out of the list during an outage
                runs[rid] = dict(old[rid], done=False)
        else:
            runs[rid] = result
    starts = [_time(s) for e in runs.values() for s in e['starts']]
    # a start ahead of the clock counts in both windows: a wrong clock must not open the cap
    ten, hour = sum(t >= ten_ago for t in starts), sum(t >= hour_ago for t in starts)
    new = {'format': FORMAT, 'repo': repo.lower(), 'at': _iso(now), 'runs': runs}
    if failed is None:
        new.update(ten=ten, hour=hour)
    else:
        new['at'] = st.get('at') or _iso(now)     # no count: the next call counts again (no ten/hour kept)
        previous = _totals(st) or st.get('lastGood')
        if previous:
            new['lastGood'] = previous
    if save and new != st and (failed is None or runs != old):
        _save(cache_path, new)
    if failed is not None:
        raise failed
    return ten, hour
