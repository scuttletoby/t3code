#!/usr/bin/env python3
"""How much CI did a repository run, per day: read-only numbers from the GitHub Actions API.

For every UTC day of a date range (a run belongs to the day it was created): CI hours (the sum of every job's
started -> completed time, all attempts), runs per workflow file, queue wait (job created -> started; p50, p90, max)
per runner label set, and the share of completed runs that ended cancelled or failed.

  python3 -I ci_demand.py (--repo OWNER/REPO | --config FILE) (--days N | --since DAY --until DAY | --run ID...)
                          --cache DIR [--max-requests N] [--reserve N] [--max-share PCT] [--max-wait S]
                          [--share-file FILE] [--max-skipped-runs N] [--jobs rest|batch] [--json]

A re-run's attempts count on the day the run was created (a re-run of a run created before the range is not
counted), and queue wait includes time a job waits for an environment approval, not only for a runner.

--days N is the N full UTC days before today. --run ID (repeatable) reads only those runs, for a workflow_run event:
each run's own page (saved once the run is completed, keyed by its attempt, so scorecard.py counts it on the day
it was created before that day's list can be saved) and its jobs. --config reads `ciDemand.repo` from a JSON file
of the project.
It only ever sends GET requests (`gh api -X GET`), and with --jobs batch one fixed GraphQL query (a POST, as GraphQL
needs; never a mutation): it never writes to GitHub. --jobs batch reads the jobs of BATCH runs per query, as check runs
without queue time or runner (README "Busy repositories"). Rate limit: it stops before
X-RateLimit-Remaining falls below --reserve (default 20% of X-RateLimit-Limit, so a workflow token's 1000
an hour works too), once it sent --max-share percent of X-RateLimit-Limit in one rate-limit window (default
MAX_SHARE: the limit is shared by every caller of the token, so one run of this never takes a large part of the
hour; --share-file makes it one share for several processes of one run), and after --max-requests requests. Each
of these is read from the answers' own headers (never from GET /rate_limit, which can be wrong). The reserve and
the share wait for the window's reset (X-RateLimit-Reset) and go on when that is at most --max-wait seconds away
(default MAX_WAIT), else they stop; on 403/429 it waits Retry-After or the reset time the same way, else it stops.
An isolated 5xx on one run's jobs page after retries skips that run so the rest can finish (counted in
runs_without_jobs, exit 3); MAX_JOB_ERRORS consecutive live
failures, a failure past --max-skipped-runs skipped runs (default MAX_SKIPPED_RUNS) or every run failing
still aborts (exit 2). A stop prints what it has, marked INCOMPLETE (exit 3):
run it again with the same --cache and it goes on from the pages it already saved. A cache that could not be
written is in the result (`cache_write_failed`), and then a stop does not say to run again: the pages
that failed were not saved.

Cache (--cache, a folder the caller owns): a page is saved only when it cannot change any more: a job page when the
run is completed and all its jobs are final (job_final; keyed by run id and attempt, so a re-run is a new page). A job
GitHub still has not finished UNSETTLED_AGE after its run was completed is final too, as "result unknown"
(close_jobs): it is counted in `jobs_result_unknown`, without a time or result. A run-list page is saved when
every run in it is completed and its window ended over an hour ago, and then reused for LIST_MAX_AGE (a later re-run
changes the run). The same check (saved_ok) decides what is saved and what is read back, so a page it would refuse
is never written: it is fetched and counted live, like an unfinished page. Where the OS has user ids (not Windows),
a folder another user owns is refused and the folder is made 0700 (a filesystem where chmod has no effect is
refused). Writes are a `.part-` file then a rename. A file that is unreadable, half-written, damaged (also nested
too deep, a page field missing or of the wrong type, a run or job in it not final or without a field the
counting reads, or a list emptied while total_count is above 0), saved for another page or in another FORMAT is
fetched again; a failed write only costs the cache; `.part-` files older than an hour go (one that cannot be removed
is reported, also as `cache_cleanup_failed` in --json, and the run goes on).
Exit: 0 complete, 2 bad arguments (a config file of the wrong shape too) or an API error (an answer with a field
missing or of the wrong type too), 3 incomplete (budget, inconsistent pages or isolated run 5xx).
"""
import argparse, contextlib, datetime as dt, hashlib, json, math, os, re, subprocess, sys, time
try:
    import fcntl
except ImportError:   # Windows: no --share-file there
    fcntl = None

MAX_WAIT = 120          # default --max-wait, seconds: a longer rate-limit wait stops the run (INCOMPLETE) instead
MAX_SHARE = 10          # default --max-share: at most this share of X-RateLimit-Limit in one rate-limit window
LIST_MAX_AGE = 12 * 3600
UNSETTLED_AGE = 24 * 3600   # a job GitHub has not finished this long after its run was completed: it never will
RESULT_UNKNOWN = 'result_unknown'   # the status close_jobs saves such a job with (not a status GitHub has)
PART_AGE = 3600
PAGE = 100
SEARCH_CAP = 1000       # the runs list returns at most this many runs for one `created` query
RETRIES = 3
MAX_JOB_ERRORS = 3      # consecutive live runs whose /jobs hit 5xx after retries: treat as an outage and abort
MAX_SKIPPED_RUNS = 10   # default --max-skipped-runs: at most this many 5xx runs skipped in one call, then abort
FORMAT = 1              # cache file format: a file of another format (older or newer tool) is fetched again
RESERVE_PCT = 20        # default --reserve: this share of X-RateLimit-Limit (1000 when the limit is not given)
JOBS = ('rest', 'batch')   # --jobs: how the jobs of a run are read (README "Busy repositories")
BATCH = 50              # --jobs batch: runs per GraphQL query (cost 1 point each, measured)
# --jobs batch: one fixed read-only query. CheckRun has no queue time (created_at) and no runner name or labels.
BATCH_QUERY = ('query($ids: [ID!]!) { rateLimit { cost } nodes(ids: $ids) { ... on WorkflowRun { databaseId runAttempt '
               'checkSuite { checkRuns(first: 100, filterBy: {checkType: ALL}) { totalCount '
               'nodes { databaseId status conclusion startedAt completedAt } } } } } }')
sleep = time.sleep      # tests replace these two
now = time.time


class Budget(Exception):
    """The request cap or the rate-limit reserve is reached: stop and print what is there."""


class Gap(Exception):
    """One day or run could not be verified. Other items can still be read."""


class Inconsistent(Gap):
    """Page counts or identities disagree, possibly because a cached page is stale."""


class ApiError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def shown(text):
    """One printable line (names come from the API)."""
    return ''.join(c if c.isprintable() else ascii(c)[1:-1] for c in str(text))


def parse_include(out):
    """(status, headers, body) of `gh api --include` stdout; None when it is not an HTTP answer."""
    head, sep, body = out.partition('\r\n\r\n') if '\r\n\r\n' in out else out.partition('\n\n')
    lines = head.splitlines()
    m = re.match(r'HTTP/\S+ (\d{3})', lines[0]) if lines else None
    if not sep or not m:
        return None
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(':')
        headers[k.strip().lower()] = v.strip()
    return int(m.group(1)), headers, body


class Api:
    """GET-only `gh api` with a request cap, a rate-limit reserve, back-off and a page cache."""

    history = None

    def __init__(self, cache, max_requests, reserve, gh='gh', max_share=MAX_SHARE, max_wait=MAX_WAIT, share_file=None):
        self.cache, self.max_requests, self.reserve, self.gh = cache, max_requests, reserve, gh
        self.max_share, self.max_wait, self.share_file = max_share, max_wait, share_file
        if share_file:
            if fcntl is None:
                raise ValueError('--share-file needs file locks (not on Windows)')
            os.close(os.open(share_file + '.lock', os.O_RDWR | os.O_CREAT, 0o600))   # a folder that is not there: now
        self.requests = self.hits = 0
        self.stop = self.save_failed = self.cleanup_failed = None
        self.windows, self.resume_at = {}, None   # per resource (core, graphql): [window's reset, spent in it, answers]
        os.makedirs(cache, mode=0o700, exist_ok=True)   # pages of a private repository: kept private
        getuid = getattr(os, 'getuid', None)   # None on Windows: no owner or mode bits to check there
        if getuid is not None:
            if os.stat(cache).st_uid != getuid():
                raise ValueError(f'--cache {cache} belongs to another user')
            if os.stat(cache).st_mode & 0o077:   # made earlier by someone with a wider umask
                os.chmod(cache, 0o700)
                if os.stat(cache).st_mode & 0o077:
                    raise ValueError(f'--cache {cache} cannot be made private (0700)')
        for name in os.listdir(cache):   # a killed write leaves a .part- file; it is never read
            p = os.path.join(cache, name)
            try:
                if name.startswith('.part-') and now() - os.path.getmtime(p) > PART_AGE:
                    os.unlink(p)
            except FileNotFoundError:
                pass   # another run removed it first
            except OSError as e:   # a read-only folder or a directory: only the clean-up failed (a save says its own)
                self.cleanup_failed = self.cleanup_failed or str(e)
        if self.cleanup_failed:   # also in --json (cache_cleanup_failed)
            print(f'ci-demand: old .part- file not removed ({shown(self.cleanup_failed)}); going on', file=sys.stderr)

    def _path(self, key):
        return os.path.join(self.cache, hashlib.sha256(key.encode()).hexdigest()[:40] + '.json')

    def cached(self, key, kind, max_age=None, count=True):
        body = self._cached(key, kind, max_age, count)
        if self.history:
            if body is None:
                body = self.history.cached(key, kind, max_age, now())
                self.hits += int(count and body is not None)
            else:
                self.history.keep(key, body, self.saved_at)
        return body

    def _cached(self, key, kind, max_age=None, count=True):
        try:
            with open(self._path(key), encoding='utf-8') as f:
                doc = json.load(f)
        except (OSError, ValueError, RecursionError):   # RecursionError: nested too deep
            return None
        if not (isinstance(doc, dict) and doc.get('v') == FORMAT and doc.get('key') == key
                and page_ok(doc.get('body'), kind) and saved_ok(doc['body'], kind)):   # damaged: fetched again
            return None
        if not full_page(key, doc['body'], kind):
            return None
        saved = doc.get('saved')
        try:   # float(): json.load reads NaN, Infinity and any-size integers; a huge one raises OverflowError
            date_ok = not isinstance(saved, bool) and isinstance(saved, (int, float)) and math.isfinite(float(saved)) \
                and 0 <= saved <= now() + 60
        except OverflowError:
            date_ok = False
        if not date_ok:
            return None   # a damaged date (NaN, infinite, huge, before 1970 or in the future): fetched again
        if max_age is not None and now() - saved > max_age:
            return None
        self.saved_at = saved
        self.hits += count
        return doc['body']

    def save(self, key, body):
        """Atomic: a `.part-` file, then a rename. A failed write is reported once and only costs the cache."""
        if self.history:
            self.history.keep(key, body, now())
        part = os.path.join(self.cache, f'.part-{os.getpid()}-{hashlib.sha256(key.encode()).hexdigest()[:12]}')
        try:
            with open(part, 'w', encoding='utf-8') as f:
                json.dump({'v': FORMAT, 'key': key, 'saved': now(), 'body': body}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(part, self._path(key))
        except OSError as e:
            with contextlib.suppress(OSError):
                os.unlink(part)
            self.write_failed(e)

    def write_failed(self, e):
        """Reported once; the run goes on without saving."""
        if not self.save_failed:
            self.save_failed = str(e)
            print(f'ci-demand: cache not written ({shown(e)}); going on without it', file=sys.stderr)

    def get(self, endpoint, kind):
        """The decoded JSON of one GET (a `kind` page, see page_ok); Budget when the cap or reserve would be crossed."""
        doc = self.send(['api', '-X', 'GET', '--include', endpoint], endpoint)
        if not page_ok(doc, kind):
            raise ApiError(f'{endpoint}: unexpected answer (a field missing or of the wrong type)')
        return doc

    def graphql(self, query, variables):
        """The `data` of one GraphQL read. GraphQL takes only POST, so this is the one request that is not a GET: the
        body is BATCH_QUERY, a query (never a mutation), on stdin. Its own limit (X-RateLimit-Resource: graphql) gets
        the same reserve and share, counted in points (`rateLimit.cost`)."""
        doc = self.send(['api', '--include', '--input', '-', 'graphql'], 'graphql',
                        json.dumps({'query': query, 'variables': variables}))
        if not isinstance(doc, dict) or not isinstance(doc.get('data'), dict):   # a node not found is only null in it
            raise ApiError(f'graphql: {shown(json.dumps(doc.get("errors") if isinstance(doc, dict) else doc)[:300])}')
        return doc['data']

    def send(self, argv, endpoint, stdin=None):
        """The decoded JSON object of one answer 200, with retries, waits and the budget (see get)."""
        for attempt in range(RETRIES + 1):
            if self.requests >= self.max_requests:
                raise Budget(f'--max-requests {self.max_requests} reached')
            if self.resume_at is not None:   # the reserve or the share was reached: the window has reset now
                sleep(max(self.resume_at - now(), 1))
                self.resume_at = None
            self.requests += 1
            if self.history:
                self.history.charge("requests")
            r = subprocess.run([self.gh, *argv], input=stdin, capture_output=True, text=True,
                               encoding='utf-8', errors='replace')   # not the locale's code page (Windows)
            got = parse_include(r.stdout)
            if got is None:   # network or gh trouble: no HTTP answer
                if attempt == RETRIES:
                    raise ApiError(f'gh api {endpoint}: {shown(r.stderr.strip()[:300])}')
                sleep(2 ** (attempt + 1))
                continue
            status, h, body = got
            remaining = int(h['x-ratelimit-remaining']) if h.get('x-ratelimit-remaining', '').isdigit() else None
            if status == 200:
                try:
                    doc = json.loads(body)
                except (ValueError, RecursionError):
                    self.pace(h, remaining)
                    raise ApiError(f'{endpoint}: not JSON')
                errors = doc.get('errors') if isinstance(doc, dict) else None
                # GraphQL says a used-up limit in a 200 answer
                limited = isinstance(errors, list) and any(isinstance(e, dict) and e.get('type') == 'RATE_LIMITED'
                                                           for e in errors)
                if not limited:
                    data = doc.get('data') if isinstance(doc, dict) else None
                    rate = data.get('rateLimit') if isinstance(data, dict) else None
                    cost = rate.get('cost') if isinstance(rate, dict) else None
                    self.pace(h, remaining, cost if is_count(cost) and cost > 0 else 1)
                    return doc
                status, remaining = 403, 0
            secondary = status in (403, 429) and 'rate limit' in body.lower()
            if status in (403, 429) and (h.get('retry-after') or remaining == 0 or secondary):
                if h.get('retry-after', '').isdigit():
                    wait = int(h['retry-after'])
                elif remaining == 0 and h.get('x-ratelimit-reset', '').isdigit():
                    wait = int(h['x-ratelimit-reset']) - int(now()) + 1
                else:
                    wait = 60   # GitHub's advice for a secondary limit without Retry-After
                if wait > self.max_wait or attempt == RETRIES:
                    raise Budget(f'rate limited ({status}), wait {wait}s')
                sleep(max(wait, 1))
                continue
            if status >= 500:
                reserve = self.reserve_for(h)
                if remaining is not None and remaining < reserve:
                    self.stop = f'rate limit: {remaining} left, reserve {reserve}'
                    raise Budget(self.stop)
                if attempt < RETRIES:
                    sleep(2 ** (attempt + 1))
                    continue
            raise ApiError(f'{endpoint}: HTTP {status} {shown(body[:200])}', status=status)
        raise ApiError(f'{endpoint}: gave up')   # not reached

    def pace(self, h, remaining, cost=1):
        """After an answer: the reserve or this run's share of the window reached means wait for the window's reset
        before the next request (when that is at most --max-wait away), else stop. The share counts this run's answers
        (GraphQL: their points, `cost`) in the window the answer names (X-RateLimit-Reset), per limit
        (X-RateLimit-Resource: REST's core and GraphQL's are two); a new window starts it again. A window already below
        the reserve at this run's first answer in it stops the run: waiting would only meet the next busy window."""
        reset = int(h['x-ratelimit-reset']) if h.get('x-ratelimit-reset', '').isdigit() else None
        resource = h.get('x-ratelimit-resource', '')
        resource = resource if re.fullmatch(r'[a-z_]{1,40}', resource) else 'core'
        if self.history:
            self.history.charge(resource, cost)
        w = self.windows.setdefault(resource, [None, 0, 0])
        if reset != w[0]:
            w[:] = [reset, 0, 0]
        w[1], w[2] = w[1] + cost, w[2] + 1
        reserve = self.reserve_for(h)
        limit = int(h['x-ratelimit-limit']) if h.get('x-ratelimit-limit', '').isdigit() else None
        share = limit * self.max_share // 100 if limit and reset is not None and self.max_share < 100 else None
        spent = self.charge(reset, share, resource, cost) if self.share_file and reset is not None else w[1]
        if remaining is not None and remaining < reserve:
            why = f'rate limit: {remaining} left, reserve {reserve}'
        elif share is not None and spent >= max(share, 1):
            why = f'rate limit: {spent} sent in this window, share {self.max_share}% of {limit}'
        else:
            return
        if resource != 'core':
            why = f'{resource} {why}'
        wait = reset - int(now()) + 1 if reset is not None else None
        # Below the reserve on its first answer of a window, the others are using the window: no waiting for the next.
        others = remaining is not None and remaining < reserve and w[2] == 1
        if wait is not None and 0 < wait <= self.max_wait and not others:
            self.resume_at = max(self.resume_at or 0, reset + 1)
        else:
            self.stop = why

    def charge(self, window, share, resource='core', cost=1):
        """One answer more (`cost` points) in the window `window` (its X-RateLimit-Reset) for the whole run: every
        process of the run (and the caller's own tools, same format) counts in one --share-file, under a lock; another
        limit than REST's core (GraphQL's) in a file of its own, `<file>.<resource>`. The run's count in that
        window after it. A file of another window counts from 0; a damaged one counts as the whole share, so the run
        waits for the next window; one that cannot be written stops the run (INCOMPLETE): its share would be unknown.
        Each process can send one answer more than the share: it learns the window from that answer."""
        path = self.share_file if resource == 'core' else f'{self.share_file}.{resource}'
        fd = os.open(path + '.lock', os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                with open(path, encoding='utf-8') as f:
                    doc = json.load(f)
                good = isinstance(doc, dict) and doc.get('v') == FORMAT and is_count(doc.get('window')) \
                    and is_count(doc.get('spent'))
            except FileNotFoundError:
                doc, good = {}, True
            except (OSError, ValueError, RecursionError):
                doc, good = {}, False
            spent = (doc['spent'] if good and doc.get('window') == window else 0) + cost
            if not good:
                spent = max(spent, share or 0)
            part = f'{path}.part-{os.getpid()}'
            try:
                with open(part, 'w', encoding='utf-8') as f:
                    json.dump({'v': FORMAT, 'window': window, 'spent': spent}, f)
                os.replace(part, path)
            except OSError as e:
                with contextlib.suppress(OSError):
                    os.unlink(part)
                self.stop = f'--share-file not written ({shown(e)})'
            return spent
        finally:
            os.close(fd)

    def reserve_for(self, headers):
        """--reserve, or by default RESERVE_PCT of the answer's limit (a workflow token has only 1000 an hour)."""
        if self.reserve is not None:
            return self.reserve
        limit = headers.get('x-ratelimit-limit', '')
        return int(limit) * RESERVE_PCT // 100 if limit.isdigit() else 1000

    def check(self):
        """Budget once the last answer said the reserve is reached (the answer itself was still used)."""
        if self.stop:
            raise Budget(self.stop)


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def ts(s):
    if not s:
        return None
    t = dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def is_count(n):
    return isinstance(n, int) and not isinstance(n, bool) and n >= 0


def is_date(s, needed=False):
    """A date as GitHub writes it (2026-11-01T12:00:00Z; not the other ISO 8601 forms fromisoformat reads, as the day
    is its first 10 characters); or, when not needed, empty (ts() gives None)."""
    if not s:
        return not needed
    if not (isinstance(s, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', s)):
        return False
    try:
        return ts(s) is not None
    except ValueError:   # a month 13 or a day 32
        return False


def run_ok(r):
    return isinstance(r, dict) and is_count(r.get('id')) and is_date(r.get('created_at'), needed=True) \
        and isinstance(r.get('path') or '', str)


def job_ok(j):
    if not isinstance(j, dict) or ("id" in j and not is_count(j["id"])):
        return False
    labels = j.get('labels') or []
    return isinstance(labels, list) and all(isinstance(x, str) for x in labels) \
        and all(is_date(j.get(k)) for k in ('created_at', 'started_at', 'completed_at'))


def page_ok(body, kind):
    """A runs-list (`kind` 'workflow_runs'), one run ('run') or jobs ('jobs') page that has the fields the counting
    uses, of their types (a saved file can hold anything; a missing field would count as no runs or no jobs)."""
    if kind == 'run':
        return run_ok(body)
    if kind == 'list':   # any list page, for a caller's own reads through Api.get (never saved: no saved_ok kind)
        return isinstance(body, list)
    field = 'jobs' if kind == 'checkruns' else kind   # a run's check runs from a batch: a jobs page (batch_jobs)
    if not (isinstance(body, dict) and is_count(body.get('total_count')) and isinstance(body.get(field), list)):
        return False
    return all(map(run_ok if kind == 'workflow_runs' else job_ok, body[field]))


SAVED_FIELDS = {'workflow_runs': ('status', 'conclusion'),
                'jobs': ('status', 'conclusion', 'runner_name', 'created_at', 'started_at', 'completed_at', 'labels'),
                'checkruns': ('id', 'status', 'conclusion', 'started_at', 'completed_at')}


def full_page(key, body, kind):
    """Old caches could hold a nonempty but truncated interior page indefinitely."""
    match = re.search(r'&page=(\d+)(?:#|$)', key)
    if kind not in ('jobs', 'workflow_runs') or not match:
        return True
    left = body['total_count'] - (int(match.group(1)) - 1) * PAGE
    return (kind == 'workflow_runs' and body['total_count'] > SEARCH_CAP
            or len(body[kind]) == min(PAGE, left))


def job_final(j):
    """The one rule for "this job cannot change any more", for a REST job and for a check run of a batch: closed by
    close_jobs, or finished, which is `completed` or a conclusion with an end time (GitHub can leave the `status` of a
    finished job behind for good). A job that ran (reached a runner; a check run: started) and was not skipped also
    needs its start and end, else it would count as 0 seconds."""
    if j.get('status') == RESULT_UNKNOWN:
        return True
    ended = is_date(j.get('completed_at'), needed=True)
    if j.get('status') != 'completed' and not (j.get('conclusion') and ended):
        return False
    ran = j['runner_name'] if 'runner_name' in j else j.get('started_at')
    return j.get('conclusion') == 'skipped' or not ran or ended and is_date(j.get('started_at'), needed=True)


def maybe_queued(j):
    """A cancelled check run of a batch with time between its start and its end. GitHub gives a job that was cancelled
    while it waited for a runner a start too, so this time may all be waiting: only the REST job (its runner) tells."""
    return 'runner_name' not in j and j.get('conclusion') == 'cancelled' and bool(
        j.get('started_at') and j.get('completed_at')) and ts(j['completed_at']) > ts(j['started_at'])


def close_jobs(body, run):
    """The jobs page `body` of `run` as it is counted and saved. Once the run has been completed for UNSETTLED_AGE
    (`updated_at`: never before its end), a job that is still not final gets the status RESULT_UNKNOWN and keeps
    what GitHub did say. Not a job of a newer attempt than `run`: that re-run is not over."""
    over = run.get('updated_at')
    if run.get('status') != 'completed' or not is_date(over, needed=True) \
            or now() - ts(over).timestamp() <= UNSETTLED_AGE:
        return body
    newest = run.get('run_attempt') or 1
    return dict(body, jobs=[j if job_final(j) or (j.get('run_attempt') or 1) > newest
                            else dict(j, status=RESULT_UNKNOWN) for j in body['jobs']])


def saved_ok(body, kind):
    """The rule a page is saved by, and checked again when it is read back (page_ok already): every run in it
    completed and every job final (job_final), with every field the counting reads (the API always sends them, null
    where empty); a job's `created_at` a date (else its queue wait is dropped); and a list that is empty only when
    `total_count` is 0 (the paging never asks for a page past the end, so an emptied list would count as no runs or no
    jobs; should GitHub's count ever run ahead of its list, that empty last page is fetched again each run: a request
    more, numbers right)."""
    if kind == 'run':
        return body.get('status') == 'completed' and all(k in body for k in SAVED_FIELDS['workflow_runs'])
    field = 'jobs' if kind == 'checkruns' else kind
    if kind == 'checkruns' and (len(body[field]) < body['total_count'] or any(map(maybe_queued, body[field]))):
        return False   # a batch page is one page: every check run of the run, each known to have run or not
    if not body[field] and body['total_count'] > 0:
        return False
    for x in body[field]:
        if not all(k in x for k in SAVED_FIELDS[kind]):
            return False
        if not (x['status'] == 'completed' if kind == 'workflow_runs' else job_final(x)):
            return False
        if kind == 'jobs' and not is_date(x['created_at'], needed=True):
            return False
    return True


# What the counting and the jobs reads take from a run. A run in the API's list is about 13 KB of JSON; a busy week has
# thousands, so nothing else of it is kept.
RUN_FIELDS = ('head_sha', 'run_started_at', 'updated_at', 'id', 'node_id', 'status', 'run_attempt', 'conclusion', 'created_at', 'path', 'name')


def kept(run):
    """The run with its RUN_FIELDS only (one it does not have stays missing)."""
    return {k: run[k] for k in RUN_FIELDS if k in run}


def read_pages(api, item, read):
    """Retry a conflicting set once, bypassing both caches but reusing every live answer."""
    fresh, cached = {}, False

    def load(key, kind, max_age=None, cacheable=True):
        nonlocal cached
        if key in fresh:
            return fresh[key]
        if cacheable and not refresh:
            body = api.cached(key, kind, max_age)
            if body is not None:
                cached = True
                return body, False
        body = api.get(key.split('#')[0], kind)
        fresh[key] = body, True
        return body, True

    def accepted(key, body):
        # Keep only the counting fields of a live list for replay, and never save it twice.
        if 'workflow_runs' in body:
            body = dict(body, workflow_runs=[kept(r) for r in body['workflow_runs']])
        fresh[key] = body, False

    for refresh in (False, True):
        try:
            result = read(load, accepted)
        except Gap as e:
            # Commit before the retry. A budget stop partway through it must leave the gap open.
            if api.history:
                api.history.gap(item, str(e))
            if refresh or not cached or not isinstance(e, Inconsistent) or api.stop:
                raise
        else:
            if api.history:
                api.history.gap(item, None)
            return result


def list_runs(api, repo, start, end, out):
    rows = {}

    def read(load, accepted):
        rows.clear()
        _list_runs(api, repo, start, end, rows, load, accepted)

    try:
        read_pages(api, str(start.date()), read)
    except Budget:
        out.update(rows)   # retain the verified prefix for the partial report
        raise
    out.update(rows)


def _list_runs(api, repo, start, end, out, load, accepted):
    """Every run created in [start, end] into `out` (by id, see kept). A window over the API's 1000-run cap is split in
    two."""
    base = f'repos/{repo}/actions/runs?created={iso(start)}..{iso(end)}&per_page={PAGE}'
    settled = end < dt.datetime.fromtimestamp(now(), dt.timezone.utc) - dt.timedelta(hours=1)
    seen, page, total = set(), 1, None
    while True:
        ep = f'{base}&page={page}'
        body, live = load(ep, 'workflow_runs', LIST_MAX_AGE, settled)
        n, runs = body['total_count'], body['workflow_runs']
        split = n > SEARCH_CAP
        ids = {r['id'] for r in runs}
        if (total is not None and total != n or len(ids) != len(runs) or ids & seen
                or not split and len(runs) != min(PAGE, n - len(seen))):
            raise Inconsistent(f'inconsistent runs page {page} for {iso(start)}..{iso(end)}')
        if split and start == end:
            raise Gap(f'run search cap at {iso(start)}')
        if settled and live:
            if saved_ok(body, 'workflow_runs'):
                api.save(ep, body)
            elif api.history:   # retain the list receipt even while a neighbour is still running
                api.history.keep(ep, body, now())
        if live:
            accepted(ep, body)
        if split:
            mid = (start + (end - start) / 2).replace(microsecond=0)
            api.check()
            before = len(out)
            _list_runs(api, repo, start, mid, out, load, accepted)
            _list_runs(api, repo, mid + dt.timedelta(seconds=1), end, out, load, accepted)
            if len(out) - before < n:
                raise Inconsistent(f'split lists short for {iso(start)}..{iso(end)}')
            return
        total = n
        for r in runs:
            out[r['id']] = kept(r)
        seen.update(ids)
        api.check()
        if len(seen) == total:
            return
        page += 1


def one_run(api, repo, rid, out):
    """The run `rid` into `out`, asked for every time (a re-run changes it); saved once it is completed."""
    ep = f'repos/{repo}/actions/runs/{rid}'
    body = api.get(ep, 'run')
    if body['id'] != int(rid):
        raise ApiError(f'{ep}: the answer is run {body["id"]}')
    if saved_ok(body, 'run'):
        api.save(f'{ep}#attempt={body.get("run_attempt") or 1}', body)
    elif api.history:
        api.history.keep(f'{ep}#attempt={body.get("run_attempt") or 1}', body, now())
    out[body['id']] = kept(body)
    api.check()


def run_jobs(api, repo, run):
    """Every job of every attempt of one run."""
    return read_pages(api, run['id'], lambda load, accepted: _run_jobs(api, repo, run, load, accepted))


def _run_jobs(api, repo, run, load, accepted):
    jobs, page, total, seen = [], 1, None, set()
    while True:
        ep = f'repos/{repo}/actions/runs/{run["id"]}/jobs?filter=all&per_page={PAGE}&page={page}'
        key = f'{ep}#attempt={run.get("run_attempt", 1)}'
        body, live = load(key, 'jobs')
        body = close_jobs(body, run) if live else body
        rows, n = body['jobs'], body['total_count']
        ids = [j['id'] for j in rows if 'id' in j]
        if (total is not None and n != total or len(rows) != min(PAGE, n - len(jobs))
                or len(set(ids)) != len(ids) or seen.intersection(ids)):
            raise Inconsistent(f'inconsistent jobs page {page} for run {run["id"]}')
        total = n
        seen.update(ids)
        if live and run.get('status') == 'completed':
            if saved_ok(body, 'jobs'):
                api.save(key, body)
            elif api.history:
                raise Gap(f'unsettled jobs for completed run {run["id"]}')
        if live:
            accepted(key, body)
        jobs.extend(rows)
        api.check()
        if len(jobs) == total:
            return jobs
        page += 1


def batch_jobs(api, repo, runs, out):
    """--jobs batch: the jobs of many runs per GraphQL query (BATCH runs) into `out` (their tally), as check runs: their
    times and results, without queue time or runner. A run whose jobs page run_jobs saved is read from there. The runs
    it leaves for run_jobs: a re-run (a check run does not say its attempt), a run without `node_id`, one GraphQL does
    not find, one with more than PAGE jobs, and one with a cancelled job that may never have run (maybe_queued)."""
    rest, todo = [], []
    for r in runs:
        if api.history and r['id'] in api.history.gaps:
            rest.append(r)
            continue
        if api.cached(f'repos/{repo}/actions/runs/{r["id"]}/jobs?filter=all&per_page={PAGE}&page=1'
                      f'#attempt={r.get("run_attempt", 1)}', 'jobs', count=False) is not None \
                or (r.get('run_attempt') or 1) != 1 or not isinstance(r.get('node_id'), str):
            rest.append(r)
            continue
        body = api.cached(batch_key(repo, r['id']), 'checkruns')
        if body is not None:
            out[r['id']] = tally(body['jobs'])
        else:
            todo.append(r)
    for i in range(0, len(todo), BATCH):
        part = todo[i:i + BATCH]
        nodes = api.graphql(BATCH_QUERY, {'ids': [r['node_id'] for r in part]}).get('nodes')
        if not (isinstance(nodes, list) and len(nodes) == len(part)):
            raise ApiError('graphql: unexpected answer (not one node per run)')
        for r, node in zip(part, nodes):
            page = checkruns_page(node, r['id'])
            page = page and close_jobs(page, r)
            if page is None or api.history and r.get('status') == 'completed' and not saved_ok(page, 'checkruns'):
                rest.append(r)
                continue
            out[r['id']] = tally(page['jobs'])
            if r.get('status') == 'completed' and saved_ok(page, 'checkruns'):
                api.save(batch_key(repo, r['id']), page)
        api.check()
    return sorted(rest, key=lambda r: r['id'])


def batch_key(repo, rid):
    """The cache key of a run's batch page: a jobs page to scorecard.py, of attempt 1 (batch_jobs reads no re-run)."""
    return f'repos/{repo}/actions/runs/{rid}/jobs?via=graphql#attempt=1'


def checkruns_page(node, rid):
    """One run's GraphQL node as a jobs page ({total_count, jobs}; a job without runner_name, labels and created_at),
    or None when run_jobs must read it: not found, re-run since it was listed, more check runs than one page, or a
    cancelled one that may never have run (maybe_queued)."""
    if node is None:
        return None
    suite = node.get('checkSuite') if isinstance(node, dict) else None
    runs = suite.get('checkRuns') if isinstance(suite, dict) else None
    if not (isinstance(runs, dict) and node.get('databaseId') == rid and is_count(node.get('runAttempt'))
            and is_count(runs.get('totalCount')) and isinstance(runs.get('nodes'), list)):
        raise ApiError(f'graphql: unexpected answer for run {rid} (a field missing or of the wrong type)')
    if node['runAttempt'] != 1 or runs['totalCount'] > len(runs['nodes']):
        return None
    jobs = []
    for c in runs['nodes']:
        if not (isinstance(c, dict) and is_count(c.get('databaseId')) and isinstance(c.get('status'), str)
                and isinstance(c.get('conclusion') or '', str) and is_date(c.get('startedAt'))
                and is_date(c.get('completedAt'))):
            raise ApiError(f'graphql: unexpected check run in run {rid} (a field missing or of the wrong type)')
        jobs.append({'id': c['databaseId'], 'run_attempt': 1, 'status': c['status'].lower(),
                     'conclusion': c['conclusion'].lower() if c.get('conclusion') else None,
                     'started_at': c.get('startedAt'), 'completed_at': c.get('completedAt')})
    return None if any(map(maybe_queued, jobs)) else {'total_count': runs['totalCount'], 'jobs': jobs}


def pct(values, p):
    """Nearest-rank percentile of a non-empty list."""
    s = sorted(values)
    return s[max(0, -(-len(s) * p // 100) - 1)]


def label_key(job):
    return ','.join(job.get('labels') or []) or '(none)'


def tally(jobs):
    """The numbers one run's jobs add to its day. Taken as soon as the jobs are read, so that the pages of only one run
    (one query with --jobs batch) are in memory at a time, not those of the whole range."""
    t = {'seconds': 0, 'waits': {}, 'never_started': 0, 'still_queued': 0, 'no_queue_time': 0, 'result_unknown': 0}
    for j in jobs:
        if j.get('conclusion') == 'skipped':
            continue
        created, started, completed = ts(j.get('created_at')), ts(j.get('started_at')), ts(j.get('completed_at'))
        batched = 'runner_name' not in j   # a check run of batch_jobs: no runner and no queue time
        if j.get('status') == RESULT_UNKNOWN:
            t['result_unknown'] += 1
            if not j.get('runner_name'):   # nor does a check run say it ran: GitHub gives a queued one a start too
                continue
        if batched and started:
            t['no_queue_time'] += 1
        # Never reached a runner: cancelled while queued, or queued now.
        if not (started if batched else j.get('runner_name')):
            if job_final(j):
                t['never_started'] += 1
            else:
                t['still_queued'] += 1
            continue
        if created and started:
            t['waits'].setdefault(label_key(j), []).append(max(0, (started - created).total_seconds()))
        if started and completed and j.get('status') != RESULT_UNKNOWN:
            t['seconds'] += max(0, (completed - started).total_seconds())
    return t


def summarize(runs, tallies):
    """{day: {...}} from runs and the tally of the runs whose jobs were read (a run without one is counted as
    missing)."""
    days = {}
    for r in runs.values():
        day = r['created_at'][:10]
        d = days.setdefault(day, {'runs': 0, 'workflows': {}, 'completed': 0, 'cancelled': 0, 'failed': 0,
                                  'seconds': 0, 'waits': {}, 'never_started': 0, 'still_queued': 0,
                                  'jobs_missing': 0, 'jobs_read': 0, 'no_queue_time': 0, 'result_unknown': 0})
        d['runs'] += 1
        wf = os.path.basename(r.get('path') or '') or shown(r.get('name', '?'))
        d['workflows'][wf] = d['workflows'].get(wf, 0) + 1
        if r.get('status') == 'completed':
            d['completed'] += 1
            d['cancelled'] += r.get('conclusion') == 'cancelled'
            d['failed'] += r.get('conclusion') in ('failure', 'timed_out', 'startup_failure')
        t = tallies.get(r['id'])
        if t is None:
            d['jobs_missing'] += r.get('conclusion') != 'skipped'
            continue
        d['jobs_read'] += 1
        for k in ('seconds', 'never_started', 'still_queued', 'no_queue_time', 'result_unknown'):
            d[k] += t[k]
        for lab, values in t['waits'].items():
            d['waits'].setdefault(lab, []).extend(values)
    return days


def runs_needing_jobs(runs):
    """Skipped runs ran no job: no request for them."""
    return [r for r in sorted(runs.values(), key=lambda r: r['id']) if r.get('conclusion') != 'skipped']


def wait_stats(values):
    return {'n': len(values), 'p50': pct(values, 50), 'p90': pct(values, 90), 'max': max(values)}


def report(days):
    """JSON-ready numbers per day, plus 'total'."""
    out, total = {}, None
    for day in sorted(days):
        d = days[day]
        out[day] = row(d)
        if total is None:
            total = {k: (dict(v) if isinstance(v, dict) else v) for k, v in d.items()}
            total['waits'] = {k: list(v) for k, v in d['waits'].items()}
        else:
            for k, v in d.items():
                if k == 'workflows':
                    for w, n in v.items():
                        total[k][w] = total[k].get(w, 0) + n
                elif k == 'waits':
                    for lab, vals in v.items():
                        total[k].setdefault(lab, []).extend(vals)
                else:
                    total[k] += v
    if total is not None:
        out['total'] = row(total)
    return out


def row(d):
    share = lambda n: round(100 * n / d['completed'], 1) if d['completed'] else None
    hours = None if d['jobs_missing'] and not d['jobs_read'] else round(d['seconds'] / 3600, 2)   # None: not known
    return {'ci_hours': hours, 'runs': d['runs'], 'workflows': dict(sorted(d['workflows'].items())),
            'cancelled_pct': share(d['cancelled']), 'failed_pct': share(d['failed']),
            'queue_wait_s': {lab: wait_stats(v) for lab, v in sorted(d['waits'].items())},
            'never_started_jobs': d['never_started'], 'still_queued_jobs': d['still_queued'],
            'runs_without_jobs': d['jobs_missing'], 'jobs_without_queue_time': d['no_queue_time'],
            'jobs_result_unknown': d['result_unknown']}


def fmt_s(s):
    s = int(s)
    return f'{s // 3600}h{s % 3600 // 60:02d}m' if s >= 3600 else f'{s // 60}m{s % 60:02d}s'


def text(out):
    lines = []
    for day, r in out.items():
        hours = 'unknown' if r['ci_hours'] is None else r['ci_hours']
        lines.append(f'{day}: {hours} CI hours, {r["runs"]} runs, cancelled {r["cancelled_pct"]}%, '
                     f'failed {r["failed_pct"]}%' + (f', {r["runs_without_jobs"]} runs without jobs (INCOMPLETE)'
                                                     if r['runs_without_jobs'] else ''))
        lines.append('  runs: ' + ', '.join(f'{shown(w)} {n}' for w, n in r['workflows'].items()))
        for lab, w in r['queue_wait_s'].items():
            lines.append(f'  wait {shown(lab)}: n {w["n"]}, p50 {fmt_s(w["p50"])}, p90 {fmt_s(w["p90"])}, '
                         f'max {fmt_s(w["max"])}')
        if r['jobs_without_queue_time']:
            lines.append(f'  queue wait not known for {r["jobs_without_queue_time"]} jobs (read in batches)')
        if r['jobs_result_unknown']:
            lines.append(f'  jobs GitHub never finished (result unknown): {r["jobs_result_unknown"]}')
        if r['never_started_jobs'] or r['still_queued_jobs']:
            lines.append(f'  jobs that never reached a runner: {r["never_started_jobs"]} (cancelled in queue), '
                         f'{r["still_queued_jobs"]} still queued')
    return '\n'.join(lines)


def day_range(args, today):
    if args.run:
        if args.days is not None or args.since or args.until:
            raise ValueError('--run or a day range, not both')
        bad = [x for x in args.run if not re.fullmatch(r'[0-9]+', x)]
        if bad:
            raise ValueError(f'--run takes a run id: {shown(bad[0])}')
        return None, None
    if args.days is not None:
        if args.since or args.until:
            raise ValueError('--days or --since/--until, not both')
        if args.days < 1:
            raise ValueError('--days must be at least 1')
        return today - dt.timedelta(days=args.days), today - dt.timedelta(days=1)
    if not (args.since and args.until):
        raise ValueError('give --days N, or --since DAY and --until DAY')
    since, until = (dt.date.fromisoformat(x) for x in (args.since, args.until))
    if until < since:
        raise ValueError('--until is before --since')
    return since, until


def repo_of(args):
    if bool(args.repo) == bool(args.config):
        raise ValueError('give --repo or --config, one of them')
    repo = args.repo
    if args.config:
        with open(args.config, encoding='utf-8-sig') as f:   # utf-8-sig: a BOM (some Windows editors) is fine
            try:
                doc = json.load(f)
            except (ValueError, RecursionError) as e:
                raise ValueError(f'{args.config}: not JSON ({e})')
        section = doc.get('ciDemand') if isinstance(doc, dict) else None
        repo = section.get('repo') if isinstance(section, dict) else None
        if not repo or not isinstance(repo, str):
            raise ValueError(f'{args.config}: no ciDemand.repo (a text "OWNER/REPO" in a "ciDemand" object)')
        if section.get('jobs', 'rest') not in JOBS:
            raise ValueError(f'{args.config}: ciDemand.jobs must be one of {", ".join(JOBS)}')
        args.jobs = args.jobs or section.get('jobs')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise ValueError(f'not OWNER/REPO: {shown(repo)}')
    return repo


def main(argv=None, history=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--repo')
    ap.add_argument('--config')
    ap.add_argument('--days', type=int)
    ap.add_argument('--since')
    ap.add_argument('--until')
    ap.add_argument('--run', action='append', default=[], help='only this run (repeatable), for a workflow_run event')
    ap.add_argument('--cache', required=True)
    ap.add_argument('--max-requests', type=int, default=2000)
    ap.add_argument('--reserve', type=int, help=f'leave this much of the rate limit to others '
                    f'(default {RESERVE_PCT}%% of X-RateLimit-Limit)')
    ap.add_argument('--max-share', type=int, default=MAX_SHARE,
                    help='send at most this percent of X-RateLimit-Limit in one rate-limit window (100: no cap)')
    ap.add_argument('--max-wait', type=int, default=MAX_WAIT,
                    help='wait at most this many seconds for a rate-limit window to reset, else stop (INCOMPLETE)')
    ap.add_argument('--share-file', help='one --max-share for every process of a run that names this file '
                    '(the processes count their answers in it)')
    ap.add_argument('--max-skipped-runs', type=int, default=MAX_SKIPPED_RUNS,
                    help='skip at most this many runs failing with a server error in one call; one more aborts (exit 2)')
    ap.add_argument('--jobs', choices=JOBS, help='rest (default): one jobs page per run, with queue times; batch: '
                    f'{BATCH} runs per GraphQL query, without queue times (default: ciDemand.jobs of --config)')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    try:
        if args.max_skipped_runs < 0:
            raise ValueError('--max-skipped-runs must be 0 or more')
        if not 1 <= args.max_share <= 100:
            raise ValueError('--max-share must be 1 to 100')
        if args.max_wait < 0:
            raise ValueError('--max-wait must be 0 or more')
        repo = repo_of(args)
        since, until = day_range(args, dt.datetime.fromtimestamp(now(), dt.timezone.utc).date())
    except (ValueError, OSError) as e:
        print(f'ci-demand: {shown(e)}', file=sys.stderr)
        return 2
    try:
        api = Api(args.cache, args.max_requests, args.reserve, max_share=args.max_share, max_wait=args.max_wait,
                  share_file=args.share_file)
    except (ValueError, OSError) as e:
        print(f'ci-demand: {shown(e)}', file=sys.stderr)
        return 2
    api.history = history
    if history:
        history.begin(repo, since, until)
    runs, jobs, reasons, listed = {}, {}, [], False
    job_errors, consecutive_errors = [], 0

    def collect(group, days):
        nonlocal consecutive_errors, listed
        for day in days:
            start = dt.datetime.combine(day, dt.time(), dt.timezone.utc)
            try:
                list_runs(api, repo, start, start + dt.timedelta(seconds=86399), group)
            except Gap as e:
                reasons.append(str(e))
                api.check()
        if history:
            for rid in history.stale(group):
                one_run(api, repo, rid, group)
        if group is runs:
            listed = not reasons
        if history and any(r.get('status') != 'completed' or not r.get('conclusion') for r in group.values()):
            reasons.append('unfinished runs retained for repair')
        need = runs_needing_jobs(group)
        if args.jobs == 'batch':
            need = batch_jobs(api, repo, need, jobs)
        for r in need:
            before = api.requests
            try:
                jobs[r['id']] = tally(run_jobs(api, repo, r))
            except Gap as e:
                reasons.append(str(e))
                api.check()
            except ApiError as e:
                if e.status is None or e.status < 500:
                    raise
                consecutive_errors += 1
                if consecutive_errors >= MAX_JOB_ERRORS:
                    raise
                if len(job_errors) >= args.max_skipped_runs:
                    print(f'ci-demand: more than --max-skipped-runs {args.max_skipped_runs} runs failed '
                          'with a server error', file=sys.stderr)
                    raise
                job_errors.append((r['id'], e))
                print(f'ci-demand: skipping run {r["id"]} ({e})', file=sys.stderr)
                continue
            if api.requests > before:   # only a live success clears an outage streak, not a cache hit
                consecutive_errors = 0

    try:
        for rid in dict.fromkeys(args.run):
            one_run(api, repo, rid, runs)
        days = [since + dt.timedelta(days=i) for i in range((until - since).days + 1)] if since else []
        collect(runs, days)
        if history and args.days:
            for day in history.repairs(since):
                history.advance('repair', str(day))
                collect({}, [day])
        if job_errors and not jobs:   # every run needing jobs failed with 5xx: treat as an API error
            raise job_errors[0][1]
    except Budget as e:
        reasons.append(str(e))
    except ApiError as e:
        print(f'ci-demand: {e}', file=sys.stderr)
        return 2
    if job_errors:
        n = len(job_errors)
        first_id, first_err = job_errors[0]
        reasons.append(f'{n} {"run" if n == 1 else "runs"} failed with a server error '
                       f'(first {first_id}: HTTP {first_err.status})')
    incomplete = '; '.join(reasons) or None
    out = report(summarize(runs, jobs))
    missing = sum(r['runs_without_jobs'] for k, r in out.items() if k != 'total')
    what = f'runs {", ".join(dict.fromkeys(args.run))}' if args.run else f'{since}..{until}'
    head = f'{repo} {what} (UTC days, by run creation): {api.requests} requests, {api.hits} cached pages'
    if incomplete:
        head += (f'; INCOMPLETE: {incomplete}, ' + ('' if listed else 'run list not finished, ') + f'{missing} runs without jobs'
                 + ('' if api.save_failed else '; run again with the same --cache'))
    if api.save_failed:   # the pages that failed were not saved: a run again would fetch them again
        head += f'; cache not written ({shown(api.save_failed)})' + (
            ', so a run again asks for the same pages: fix --cache first' if incomplete else '')
    if incomplete:   # also on stderr: a caller that keeps only the log (or reads --json) still sees the stop
        print(f'ci-demand: {repo} INCOMPLETE (exit 3): {incomplete}; {missing} runs without jobs', file=sys.stderr)
    if args.json:
        print(json.dumps({'repo': repo, 'since': since and str(since), 'until': until and str(until),
                          'runs': sorted(map(int, set(args.run))), 'jobs': args.jobs or 'rest', 'requests': api.requests,
                          'cached': api.hits, 'incomplete': incomplete, 'run_list_complete': listed,
                          'cache_write_failed': api.save_failed, 'cache_cleanup_failed': api.cleanup_failed,
                          'days': out}, indent=1))
    else:
        print(head)
        print(text(out))
    return 3 if incomplete else 0


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):   # a Windows console's code page cannot show every run name
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    sys.exit(main())
