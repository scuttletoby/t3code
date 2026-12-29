"""The one GitHub client of the caretaker: `gh api` with the user's or configured App login, every call counted (a 304 answer to a
conditional GET apart, as `notModified`: it costs no rate limit).

A GraphQL answer that holds `errors` is an error, never half an answer: the caller acts on nothing from it (README,
"Safety"). `GhError.missing` is True only for a REST 404 or a GraphQL NOT_FOUND, so a gone branch or issue is told
apart from GitHub not answering."""
import json, re, subprocess


class GhError(Exception):
    def __init__(self, message, missing=False):
        super().__init__(message)
        self.missing = missing


class BudgetLow(GhError):
    """Local pause before sending a request."""


class Gh:
    def __init__(self, gh='gh', timeout=60, run=subprocess.run, actions_apps=(), reserve=0):
        self.gh = gh
        self.timeout = timeout
        self._run = run
        self.actions_apps = set(actions_apps)
        self.reserve = reserve
        self.core_left = None
        self.calls = {'rest': 0, 'graphql': 0, 'writes': 0, 'notModified': 0}

    def actions_scope(self, repo):
        return ('app:' if repo in self.actions_apps else 'user:') + repo

    def reader(self, path):
        match = re.match(r'^repos/([^/]+/[^/]+)/actions/(runs|jobs|workflows)(?:[/?]|$)', path)
        if match and match[1] in self.actions_apps:
            return ['gh-as', '--repo', match[1], 'gh']
        return [self.gh]

    def check_budget(self, requests=1):
        if self.core_left is not None and self.core_left - requests < self.reserve:
            raise BudgetLow(f'GitHub budget low ({self.core_left} core left), pausing this pass')

    def run(self, cmd, **kwargs):
        # Prune and conditional snapshot reads share this transport. Stop the rest of
        # this pass before the next request, including writes based on partial reads.
        self.check_budget()
        # Plain REST requests (including writes) must update the reserve too. Leave
        # GraphQL and redirected log downloads alone, and preserve the caller's body.
        strip = (
            cmd[:2] == [self.gh, 'api']
            and cmd[2] != 'graphql'
            and not cmd[2].endswith('/logs')
            and '--include' not in cmd
            and '-i' not in cmd
        )
        if strip:
            cmd = [*cmd, '--include']
        p = self._run(cmd, **kwargs)
        if cmd[0] == self.gh and ('--include' in cmd or '-i' in cmd):
            head, sep, body = (p.stdout or '').replace('\r\n', '\n').partition('\n\n')
            if strip and sep and head.startswith('HTTP/'):
                p.stdout = body
            headers = {
                k.strip().lower(): v.strip()
                for line in head.splitlines()[1:]
                for k, sep, v in [line.partition(':')]
                if sep
            }
            left = headers.get('x-ratelimit-remaining', '')
            if headers.get('x-ratelimit-resource') == 'core' and left.isdecimal() and len(left) <= 10:
                self.core_left = int(left) if self.core_left is None else min(self.core_left, int(left))
        return p

    def _gh(self, args, stdin=None, reader=None):
        try:
            p = self.run(
                [*(reader or [self.gh]), 'api', *args],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise GhError(f'gh api {args[0]}: {e}')
        if p.returncode != 0:
            try:      # gh exits 1 on a GraphQL answer with errors: the answer itself says which (graphql() reads it)
                data = json.loads((p.stdout or '').strip())
                if isinstance(data, dict) and data.get('errors') and args[0] == 'graphql':
                    return data
            except ValueError:
                pass
            err = (p.stderr or p.stdout or '').strip().splitlines()
            text = err[-1] if err else f'exit {p.returncode}'
            raise GhError(f'gh api {args[0]}: {text[:300]}', missing='HTTP 404' in (p.stderr or ''))
        out = (p.stdout or '').strip()
        if not out:
            return None
        try:
            return json.loads(out)
        except ValueError:
            raise GhError(f'gh api {args[0]}: an answer that is not JSON')

    def graphql(self, query, variables=None, write=False):
        self.calls['graphql'] += 1
        if write:
            self.calls['writes'] += 1
        data = self._gh(['graphql', '--input', '-'], json.dumps({'query': query, 'variables': variables or {}}))
        if not isinstance(data, dict):
            raise GhError('graphql: no answer')
        errs = data.get('errors')
        if errs:
            missing = all(isinstance(e, dict) and e.get('type') == 'NOT_FOUND' for e in errs)
            msg = '; '.join(str((e or {}).get('message', e))[:200] for e in errs[:3])
            raise GhError(f'graphql: {msg}', missing=missing)
        if not isinstance(data.get('data'), dict):
            raise GhError('graphql: an answer without data')
        return data['data']

    def rest(self, method, path, body=None):
        self.calls['rest'] += 1
        if method != 'GET':
            self.calls['writes'] += 1
        args = [path, '--method', method]
        if body is None:
            return self._gh(args, reader=self.reader(path) if method == 'GET' else None)
        return self._gh(args + ['--input', '-'], json.dumps(body))

    def get_if_changed(self, path, etag=None):
        """A REST GET sent with the ETag of an earlier answer: (None, etag) when GitHub answers 304 (unchanged; an
        authorised 304 does not count against the rate limit, so it is counted apart), else (data, new etag)."""
        args = [*self.reader(path), 'api', '-i', path]
        if etag:
            args += ['-H', f'If-None-Match: {etag}']
        try:
            p = self.run(args, capture_output=True, text=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.calls['rest'] += 1
            raise GhError(f'gh api {path}: {e}')
        lines = (p.stdout or '').split('\n')
        status = lines[0].split()[1] if len(lines[0].split()) > 1 else ''
        if status == '304' and etag:
            self.calls['notModified'] += 1
            return None, etag
        self.calls['rest'] += 1
        if p.returncode != 0:
            err = (p.stderr or '').strip().splitlines()
            raise GhError(f'gh api {path}: {(err[-1] if err else f"exit {p.returncode}")[:300]}',
                          missing='HTTP 404' in (p.stderr or ''))
        new, end = None, len(lines)
        for i, line in enumerate(lines[1:], 1):
            line = line.rstrip('\r')
            if not line:
                end = i
                break
            k, _, v = line.partition(':')
            if k.strip().lower() == 'etag':
                new = v.strip() or None
        body = '\n'.join(lines[end + 1:]).strip()
        try:
            return (json.loads(body) if body else None), new
        except ValueError:
            raise GhError(f'gh api {path}: an answer that is not JSON')

    def text(self, path):
        """A REST answer that is plain text (a job's log), not JSON."""
        self.calls['rest'] += 1
        try:
            p = self.run([*self.reader(path), 'api', path], capture_output=True, text=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise GhError(f'gh api {path}: {e}')
        if p.returncode != 0:
            err = (p.stderr or '').strip().splitlines()
            raise GhError(f'gh api {path}: {(err[-1] if err else f"exit {p.returncode}")[:300]}',
                          missing='HTTP 404' in (p.stderr or ''))
        return p.stdout or ''

    def remaining(self):
        """The quota endpoint can report another core counter. Only trust a fresh real response."""
        self.core_left = None
        self.get_if_changed('user')
        if self.core_left is None:
            raise GhError('GitHub user read without core rate-limit headers')
        if self.core_left <= self.reserve:
            return {'core': self.core_left}
        data = self.graphql('query { rateLimit { remaining } }')
        try:
            return {'core': self.core_left, 'graphql': int(data['rateLimit']['remaining'])}
        except (KeyError, TypeError, ValueError):
            raise GhError('GraphQL answer without remaining points')
