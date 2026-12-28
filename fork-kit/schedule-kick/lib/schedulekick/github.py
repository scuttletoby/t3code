"""The two ways schedule-kick talks to GitHub, both narrow on purpose (fork-kit/schedule-kick/README.md, Token):

- TokenApi: the REST API with a token read from a file the config names (actions:write on the listed repositories
  only). No redirect is followed, so the token never goes to another host.
- GhAsApi: `gh-as --repo OWNER/NAME gh ...` of the gh-apps kit (a GitHub App token for that one repository).

Neither reads GH_TOKEN, GITHUB_TOKEN or gh's own login: a person's login is never used.
Each has runs_since(repo, workflow, ref, since) -> [{'created', 'event', 'branch'}, ...] (runs of that workflow
created at or after `since`; the caller picks the ones that count), dispatch(repo, workflow, ref, inputs),
graphql(repo, query, variables) -> the answer's data (heads.py: one call a pass), get_json(repo, path) -> the parsed
answer of one REST GET of `path` (`repos/OWNER/NAME/...`; heads.py's run cap, common/hosted_jobs.py: the runs list and
each run's jobs), workflows(repo, etag=None) ->
(rows [{'id', 'path', 'state'}, ...] or None, etag), enable(repo, workflow_id) (keepon.py), branch_exists(repo, branch)
(keepon.py: True or False, GitHub's 404 being False), and latest_run(repo) -> the created time of the newest run of any
workflow in the repository, or None (heads.py: the "no run for N minutes" alert). TokenApi alone also has
actions_enabled(repo, etag=None) -> (True, False or None, etag, policy) and turn_actions_on(repo, policy=None): the
repository's own Actions setting, which needs Administration: read and write. `policy` is the part of the setting that
says which actions may run (actions_policy(): `allowed_actions`, `sha_pinning_required`); turn_actions_on() sends it
back with `enabled`, so turning Actions on does not widen it. There is no call that switches a workflow or Actions
off: keep-on only ever turns things back on.

actions_blocked(e) tells a dispatch refusal that is about the whole repository: GitHub's HTTP 422 "Actions has been
disabled for this repository", which GitHub can answer while the repository's Actions setting still reads enabled (a
block on GitHub's side). Every dispatch of that repository gets it, whatever the workflow, commit or ref.

workflows() is a conditional request when given the ETag of an earlier answer (TokenApi only: `gh workflow list`
cannot send one): GitHub's `304 Not Modified` does not count against the rate limit and gives (None, etag), meaning
"the rows of that answer still hold". A 304 is never an error.

A passing fault (ApiError.transient: no answer at all, such as a name that does not resolve, a refused or dropped
connection, or GitHub's own 5xx) of a call that is safe to repeat (every read, and enable) is tried again for up to
RETRY_SECONDS (2, 4, 8 s apart), so a few seconds of DNS or a single GitHub 502 never reach the caller. A dispatch is
never repeated here: GitHub may have taken it before it failed, and the next tick looks at the run list first.
deadline(seconds) bounds every later call of the client, its retries and its own timeout included (keep-on: one
deadline for the whole pass, shared by every repository, so a pass ends and saves its state well inside its unit's
TimeoutStartSec); a call once it has passed fails at once as a passing fault.
"""
import json, os, re, socket, subprocess, time, urllib.error, urllib.parse, urllib.request

API = 'https://api.github.com'
LIST_LIMIT = 100            # the most one page holds: pull_request or push runs can come first
MAX_REPLY = 1024 * 1024     # bytes of one answer read at most
MAX_RESET = 10 ** 11        # an x-ratelimit-reset past this (year 5138) is not a time
MAX_RETRY_AFTER = 24 * 3600
SECONDARY = 'secondary rate limit'
MAX_ETAG = 200              # characters of an ETag kept and sent back at most
RETRY_SECONDS = 20          # a passing fault of a repeatable call is tried again while this has not run out
# gh's words for "no answer" (gh-as prints no status then). gh says only "error connecting to api.github.com"
# (and "check your internet connection or https://githubstatus.com") for any network fault, a name not resolved
# included; the rest are Go's own words, which other gh versions and gh-as may print
NO_ANSWER = re.compile(r'error connecting to |check your internet connection|could not resolve|no such host|'
                       r'connection (refused|reset)|timed? ?out|i/o timeout|unexpected eof|tls handshake|'
                       r'network is unreachable|temporary failure in name resolution', re.IGNORECASE)


class ApiError(Exception):
    def __init__(self, message, rate_limited=False, reset=None, retry_after=None, status=None, transient=False):
        super().__init__(message)
        self.rate_limited = rate_limited
        self.reset = reset              # epoch seconds GitHub gave for the end of the limit, or None
        self.retry_after = retry_after  # seconds GitHub asked to wait (secondary limit), or None
        self.status = status            # the HTTP status of a refusal (422, 404 ...), or None (no answer, no status)
        # a passing fault: no answer at all, or GitHub's 5xx. A refusal (401, 403, 404, 422) or an answer that cannot
        # be read is not: trying again gets the same
        self.transient = transient or (status is not None and 500 <= status <= 599)


def retrying(call, sleep=time.sleep, clock=time.monotonic, seconds=RETRY_SECONDS, until=None):
    """call() again after a passing fault while `seconds` have not run out since the first try (waits of 2, 4, 8 s)
    and the wait ends before `until` (a clock() time, or None); any other fault, or the last one, goes to the
    caller."""
    start, wait = clock(), 2
    while True:
        try:
            return call()
        except ApiError as e:
            if not e.transient or clock() - start + wait > seconds or (until is not None and clock() + wait >= until):
                raise
        sleep(wait)
        wait *= 2


class _Deadline:
    """deadline(): one end for every later call of a client (the clients below set `timeout`, `clock`, `until`)."""

    def deadline(self, seconds):
        self.until = self.clock() + seconds

    def _time_left(self, what):
        """This call's timeout: the client's, cut to the time left before the deadline; none left: a passing fault
        at once, nothing sent."""
        if self.until is None:
            return self.timeout
        left = self.until - self.clock()
        if left < 1:
            raise ApiError(f'{what}: not tried: the time for this pass ran out', transient=True)
        return min(self.timeout, left)



def graphql_data(got, what):
    """The data of a GraphQL answer; ApiError for an answer with errors (rate_limited for GitHub's limit) or none."""
    if not isinstance(got, dict):
        raise ApiError(f'{what}: not a GraphQL answer')
    errors = got.get('errors')
    if errors:
        text = '; '.join(str(e.get('message', e))[:200] if isinstance(e, dict) else str(e)[:200]
                         for e in (errors if isinstance(errors, list) else [errors]))[:600]
        limited = any(isinstance(e, dict) and (e.get('type') == 'RATE_LIMITED'
                                               or 'rate limit' in str(e.get('message', '')).lower())
                      for e in (errors if isinstance(errors, list) else []))
        raise ApiError(f'{what}: {text}', limited)
    if not isinstance(got.get('data'), dict):
        raise ApiError(f'{what}: a GraphQL answer without data')
    return got['data']


def _workflow_rows(rows, what):
    if not isinstance(rows, list):
        raise ApiError(f'{what}: not a list of workflows')
    out = []
    for r in rows:
        if not isinstance(r, dict) or type(r.get('id')) is not int or not isinstance(r.get('path'), str) \
                or not isinstance(r.get('state'), str):
            raise ApiError(f'{what}: a workflow without an id, path or state')
        out.append({'id': r['id'], 'path': r['path'], 'state': r['state']})
    return out


def etag_text(value):
    """An ETag fit to send back as If-None-Match (printable ASCII, no line break, not too long), or None."""
    if isinstance(value, str) and 0 < len(value) <= MAX_ETAG and value.isascii() and value.isprintable():
        return value
    return None


# GitHub's words for a block of Actions on the whole repository (12-12: hours long, the setting still read enabled)
ACTIONS_BLOCKED = re.compile(r'\bActions has been disabled for this repository\b', re.I)


def actions_blocked(e):
    """True for a refusal that says GitHub blocks Actions on the whole repository (any dispatch gets it)."""
    return isinstance(e, ApiError) and e.status == 422 and bool(ACTIONS_BLOCKED.search(str(e)))


def _created(got, what):
    """The created time of the newest run in a list answer (the first row), or None when there is no run."""
    if not got:
        return None
    first = got[0] if isinstance(got[0], dict) else {}
    created = first.get('created_at', first.get('createdAt'))
    if not isinstance(created, str):
        raise ApiError(f'{what}: a run without a created time')
    return created


def iso(when):
    return when.strftime('%Y-%m-%dT%H:%M:%SZ')


ALLOWED_ACTIONS = ('all', 'local_only', 'selected')


def actions_policy(got):
    """Which actions may run, from an answer of the repository's Actions setting (or a record of one): only the keys
    GitHub has, each of its own type; None when there is neither. GitHub leaves them out while Actions is off."""
    if not isinstance(got, dict):
        return None
    policy = {}
    if got.get('allowed_actions') in ALLOWED_ACTIONS:
        policy['allowed_actions'] = got['allowed_actions']
    if type(got.get('sha_pinning_required')) is bool:
        policy['sha_pinning_required'] = got['sha_pinning_required']
    return policy or None


def _number(text, most):
    """A header's whole number, or None when it is missing, not digits or larger than `most`."""
    if not isinstance(text, str) or not text.isascii() or not text.isdigit() or len(text) > 12:
        return None
    value = int(text)
    return value if value <= most else None


def _row(created, event, branch):
    return {'created': created, 'event': event, 'branch': branch}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f'redirect to {newurl} refused', headers, fp)


REST_BUDGET = ('remaining', 'reset')
GRAPHQL_BUDGET = ('graphql_remaining', 'graphql_reset')     # a budget of its own: never written into the REST one


def journal_response(status, headers, method, path, route=None):
    """Fixed labels and numeric counters only. A missing or busy journal cannot block a request."""
    if not os.environ.get('JOURNAL_STREAM'):
        return
    try:
        if route is None:
            name = next(
                (
                    name
                    for name in ('workflows', 'jobs', 'runs', 'permissions', 'branches')
                    if '/' + name in path.split('?', 1)[0]
                ),
                'other',
            )
            route = method + ' ' + name
        row = {'t': time.time(), 'k': 'rest', 'u': 'schedule-kick', 'route': route, 'status': status}
        if (headers or {}).get('x-ratelimit-resource') == 'core':
            row['resource'] = 'core'
        for key in ('limit', 'remaining', 'used', 'reset'):
            value = (headers or {}).get('x-ratelimit-' + key)
            if value and str(value).isascii() and str(value).isdigit():
                row[key] = int(value)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(b'<14>fork-github: ' + json.dumps(row).encode(), '/dev/log')
    except (AttributeError, OSError, TypeError, ValueError):
        pass


class TokenApi(_Deadline):
    def __init__(self, token, base=API, timeout=30, sleep=time.sleep, clock=time.monotonic):
        self.token, self.base, self.timeout = token, base, timeout
        self.sleep, self.clock, self.until = sleep, clock, None
        self.remaining = None       # x-ratelimit-remaining of the last REST answer
        self.reset = None           # x-ratelimit-reset of the last REST answer (epoch seconds)
        self.graphql_remaining = self.graphql_reset = None      # the same of the last GraphQL answer
        self.opener = urllib.request.build_opener(_NoRedirect)

    @staticmethod
    def _read(r):
        data = r.read(MAX_REPLY + 1)
        if len(data) > MAX_REPLY:
            raise ValueError(f'an answer larger than {MAX_REPLY} bytes')
        return data.decode('utf-8', 'replace')

    def _call(self, method, path, body=None, budget=REST_BUDGET, again=True, route=None):
        return self._request(method, path, body, budget, again=again, route=route)[1]

    def _request(self, method, path, body=None, budget=REST_BUDGET, etag=None, again=True, route=None):
        """(HTTP status, the answer's JSON, its headers). With `etag` it asks with If-None-Match, and GitHub's 304
        is (304, None, headers), not an error. `again`: a passing fault is tried again (retrying())."""
        if again:
            return retrying(lambda: self._once(method, path, body, budget, etag, route), self.sleep, self.clock,
                            until=self.until)
        return self._once(method, path, body, budget, etag, route)

    def _once(self, method, path, body, budget, etag, route=None):
        timeout = self._time_left(f'{method} {path}')
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            'Accept': 'application/vnd.github+json', 'Authorization': f'Bearer {self.token}',
            'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'fork-kit-schedule-kick',
            **({'Content-Type': 'application/json'} if data is not None else {}),
            **({'If-None-Match': etag} if etag is not None else {})})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                if budget == REST_BUDGET:
                    journal_response(getattr(r, 'status', 200), r.headers, method, path, route)
                self._limits(r.headers, budget)
                text = self._read(r)
                return r.status if isinstance(getattr(r, 'status', None), int) else 200, \
                    json.loads(text) if text.strip() else None, r.headers or {}
        except urllib.error.HTTPError as e:
            if budget == REST_BUDGET:
                journal_response(e.code, e.headers, method, path, route)
            if e.code == 304 and etag is not None:      # urllib raises it; it is the answer asked for
                self._limits(e.headers, budget)
                return 304, None, e.headers or {}
            if e.code != 401:
                # a 401 (a token GitHub does not take) carries the budget of no login at all (60 an hour): read as
                # this token's, it would pause the entries of every other owner's login too (authByOwner)
                self._limits(e.headers, budget)
            headers = e.headers or {}
            detail = ''
            try:
                detail = str(json.loads(self._read(e)).get('message', ''))[:300]
            except Exception:       # noqa: BLE001 - any body: the status says enough
                pass
            retry_after = _number(headers.get('retry-after'), MAX_RETRY_AFTER)
            limited = e.code == 429 or (e.code == 403 and (
                headers.get('x-ratelimit-remaining') == '0' or retry_after is not None
                or SECONDARY in detail.lower()))
            raise ApiError(f'{method} {path}: HTTP {e.code} {detail}'.strip(), limited,
                           _number(headers.get('x-ratelimit-reset'), MAX_RESET), retry_after, e.code) from None
        except (urllib.error.URLError, OSError) as e:      # no answer: a name, a connection, a timeout
            raise ApiError(f'{method} {path}: {type(e).__name__}: {getattr(e, "reason", e)}',
                           transient=True) from None
        except ValueError as e:                             # an answer that cannot be read: the same next time
            raise ApiError(f'{method} {path}: {type(e).__name__}: {e}') from None

    def _limits(self, headers, budget=REST_BUDGET):
        if not headers:
            return
        remaining = _number(headers.get('x-ratelimit-remaining'), MAX_RESET)
        if remaining is not None:
            setattr(self, budget[0], remaining)
        reset = _number(headers.get('x-ratelimit-reset'), MAX_RESET)
        if reset is not None:
            setattr(self, budget[1], reset)

    def runs_since(self, repo, workflow, ref, since, event=None):
        query = urllib.parse.urlencode({'created': f'>={iso(since)}', 'branch': ref, 'per_page': LIST_LIMIT,
                                        **({'event': event} if event else {})})
        got = self._call('GET', f'/repos/{repo}/actions/workflows/{urllib.parse.quote(str(workflow))}/runs?{query}')
        if not isinstance(got, dict) or not isinstance(got.get('workflow_runs'), list):
            raise ApiError(f'runs of {repo} {workflow}: an answer without workflow_runs')
        return [_row(r.get('created_at'), r.get('event'), r.get('head_branch'))
                for r in got['workflow_runs'] if isinstance(r, dict)]

    def get_json(self, repo, path):
        # heads.py asks pages small enough for MAX_REPLY (one run's row is 12 to 16 KB)
        if not path.startswith(f'repos/{repo}/'):
            raise ApiError(f'GET {path}: not a path of {repo}')
        return self._call('GET', '/' + path)

    def run(self, repo, run_id):
        got = self._call('GET', f'/repos/{repo}/actions/runs/{int(run_id)}')
        if not isinstance(got, dict):
            raise ApiError(f'run {run_id} of {repo}: not an object')
        return got

    def dispatch(self, repo, workflow, ref, inputs, probe=False):
        self._call('POST', f'/repos/{repo}/actions/workflows/{urllib.parse.quote(workflow)}/dispatches',
                   {'ref': ref, 'inputs': dict(inputs)}, again=False, route='POST probe' if probe else None)

    def graphql(self, repo, query, variables):
        got = self._call('POST', '/graphql', {'query': query, 'variables': dict(variables)}, GRAPHQL_BUDGET)
        return graphql_data(got, f'GraphQL for {repo}')

    def workflows(self, repo, etag=None):
        etag = etag_text(etag)
        status, got, headers = self._request('GET', f'/repos/{repo}/actions/workflows?per_page={LIST_LIMIT}',
                                             etag=etag)
        if status == 304:
            return None, etag
        if not isinstance(got, dict):
            raise ApiError(f'workflows of {repo}: not an object')
        return _workflow_rows(got.get('workflows'), f'workflows of {repo}'), etag_text(headers.get('etag'))

    def enable(self, repo, workflow_id):
        self._call('PUT', f'/repos/{repo}/actions/workflows/{int(workflow_id)}/enable')

    def branch_exists(self, repo, branch):
        try:
            self._call('GET', f'/repos/{repo}/branches/{urllib.parse.quote(branch, safe="")}')
        except ApiError as e:
            if e.status == 404:
                return False
            raise
        return True

    def latest_run(self, repo):
        got = self._call('GET', f'/repos/{repo}/actions/runs?per_page=1')
        if not isinstance(got, dict) or not isinstance(got.get('workflow_runs'), list):
            raise ApiError(f'runs of {repo}: an answer without workflow_runs')
        return _created(got['workflow_runs'], f'runs of {repo}')

    def actions_enabled(self, repo, etag=None):
        """(is Actions on for the repository, the answer's ETag, its policy or None); (None, etag, None) for a 304 to
        `etag`."""
        etag = etag_text(etag)
        status, got, headers = self._request('GET', f'/repos/{repo}/actions/permissions', etag=etag)
        if status == 304:
            return None, etag, None
        if not isinstance(got, dict) or type(got.get('enabled')) is not bool:
            raise ApiError(f'Actions setting of {repo}: an answer without enabled')
        return got['enabled'], etag_text(headers.get('etag')), actions_policy(got)

    def turn_actions_on(self, repo, policy=None):
        """Actions on, with the policy it had (None: `enabled` alone, and GitHub picks the rest)."""
        self._call('PUT', f'/repos/{repo}/actions/permissions', {'enabled': True, **(actions_policy(policy) or {})})


class GhAsApi(_Deadline):
    def __init__(self, path, home, run=subprocess.run, timeout=120, sleep=time.sleep, clock=time.monotonic):
        self.path, self.run, self.timeout = path, run, timeout
        self.sleep, self.clock, self.until = sleep, clock, None
        self.env = {'PATH': '/usr/bin:/bin', 'HOME': home, 'LANG': 'C.UTF-8'}     # nothing of the caller's gh
        self.remaining = None
        self.reset = None

    def _gh(self, repo, args, again=True):
        if again:
            return retrying(lambda: self._gh_once(repo, args), self.sleep, self.clock, until=self.until)
        return self._gh_once(repo, args)

    def _gh_once(self, repo, args):
        timeout = self._time_left(f'gh-as {" ".join(args[:2])}')
        try:
            r = self.run([self.path, '--repo', repo, 'gh', *args], capture_output=True, text=True,
                         timeout=timeout, env=self.env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            raise ApiError(f'{self.path}: {type(e).__name__}: {e}', transient=True) from None
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            raise ApiError(f'{self.path}: {type(e).__name__}: {e}') from None
        if r.returncode != 0:
            err = (r.stderr or r.stdout or '').strip()
            m = re.search(r'\bHTTP (\d{3})\b', err)
            raise ApiError(f'gh-as {" ".join(args[:2])}: exit {r.returncode}: {err[-300:]}',
                           'rate limit' in err.lower(),     # the primary and the secondary limit
                           status=int(m.group(1)) if m else None,
                           transient=m is None and bool(NO_ANSWER.search(err)))
        if len(r.stdout or '') > MAX_REPLY:
            raise ApiError(f'gh-as {" ".join(args[:2])}: an answer larger than {MAX_REPLY} bytes')
        return r.stdout

    def runs_since(self, repo, workflow, ref, since):
        out = self._gh(repo, ['run', 'list', '--workflow', workflow, '--branch', ref, '--created', f'>={iso(since)}',
                              '--limit', str(LIST_LIMIT), '--json', 'createdAt,event,headBranch'])
        try:
            got = json.loads(out)
        except ValueError:
            raise ApiError(f'runs of {repo} {workflow}: gh run list did not print JSON') from None
        if not isinstance(got, list):
            raise ApiError(f'runs of {repo} {workflow}: gh run list did not print a list')
        return [_row(r.get('createdAt'), r.get('event'), r.get('headBranch')) for r in got if isinstance(r, dict)]

    def get_json(self, repo, path):
        if not path.startswith(f'repos/{repo}/'):
            raise ApiError(f'GET {path}: not a path of {repo}')
        out = self._gh(repo, ['api', '-X', 'GET', path])
        try:
            return json.loads(out)
        except ValueError:
            raise ApiError(f'GET {path}: gh api did not print JSON') from None

    def dispatch(self, repo, workflow, ref, inputs, probe=False):
        args = ['workflow', 'run', workflow, '--ref', ref]
        for key, value in inputs.items():
            args += ['-f', f'{key}={value}']
        self._gh(repo, args, again=False)

    def graphql(self, repo, query, variables):
        args = ['api', 'graphql', '-f', f'query={query}']
        for key, value in variables.items():
            args += ['-f', f'{key}={value}']     # -f: always a string (-F would make 123 a number)
        out = self._gh(repo, args)
        try:
            got = json.loads(out)
        except ValueError:
            raise ApiError(f'GraphQL for {repo}: gh api did not print JSON') from None
        return graphql_data(got, f'GraphQL for {repo}')

    def workflows(self, repo, etag=None):
        """Always the full list (`gh workflow list` sends no If-None-Match), so never a 304 and no ETag."""
        out = self._gh(repo, ['workflow', 'list', '--all', '--limit', str(LIST_LIMIT), '--json', 'id,path,state'])
        try:
            got = json.loads(out)
        except ValueError:
            raise ApiError(f'workflows of {repo}: gh workflow list did not print JSON') from None
        return _workflow_rows(got, f'workflows of {repo}'), None

    def enable(self, repo, workflow_id):
        self._gh(repo, ['workflow', 'enable', str(int(workflow_id))])

    def branch_exists(self, repo, branch):
        try:
            self._gh(repo, ['api', f'repos/{repo}/branches/{urllib.parse.quote(branch, safe="")}'])
        except ApiError as e:
            if e.status == 404:
                return False
            raise
        return True

    def latest_run(self, repo):
        out = self._gh(repo, ['run', 'list', '--limit', '1', '--json', 'createdAt'])
        try:
            got = json.loads(out)
        except ValueError:
            raise ApiError(f'runs of {repo}: gh run list did not print JSON') from None
        if not isinstance(got, list):
            raise ApiError(f'runs of {repo}: gh run list did not print a list')
        return _created(got, f'runs of {repo}')
