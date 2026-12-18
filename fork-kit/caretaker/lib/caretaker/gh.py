"""The one GitHub client of the caretaker: `gh api` with the user's login, every call counted (a 304 answer to a
conditional GET apart, as `notModified`: it costs no rate limit).

A GraphQL answer that holds `errors` is an error, never half an answer: the caller acts on nothing from it (README,
"Safety"). `GhError.missing` is True only for a REST 404 or a GraphQL NOT_FOUND, so a gone branch or issue is told
apart from GitHub not answering."""
import json, subprocess


class GhError(Exception):
    def __init__(self, message, missing=False):
        super().__init__(message)
        self.missing = missing


class Gh:
    def __init__(self, gh='gh', timeout=60, run=subprocess.run):
        self.gh = gh
        self.timeout = timeout
        self.run = run
        self.calls = {'rest': 0, 'graphql': 0, 'writes': 0, 'notModified': 0}

    def _gh(self, args, stdin=None):
        try:
            p = self.run([self.gh, 'api', *args], input=stdin, capture_output=True, text=True,
                         timeout=self.timeout)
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
            return self._gh(args)
        return self._gh(args + ['--input', '-'], json.dumps(body))

    def get_if_changed(self, path, etag=None):
        """A REST GET sent with the ETag of an earlier answer: (None, etag) when GitHub answers 304 (unchanged; an
        authorised 304 does not count against the rate limit, so it is counted apart), else (data, new etag)."""
        args = [self.gh, 'api', '-i', path] if not etag else [self.gh, 'api', '-i', '-H', f'If-None-Match: {etag}',
                                                               path]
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
            p = self.run([self.gh, 'api', path], capture_output=True, text=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise GhError(f'gh api {path}: {e}')
        if p.returncode != 0:
            err = (p.stderr or '').strip().splitlines()
            raise GhError(f'gh api {path}: {(err[-1] if err else f"exit {p.returncode}")[:300]}',
                          missing='HTTP 404' in (p.stderr or ''))
        return p.stdout or ''

    def remaining(self):
        """{'core': n, 'graphql': n}: what is left this hour (the rate_limit call itself is free)."""
        data = self._gh(['rate_limit'])
        r = (data or {}).get('resources') or {}
        try:
            return {k: int(r[k]['remaining']) for k in ('core', 'graphql')}
        except (KeyError, TypeError, ValueError):
            raise GhError('rate_limit: an answer without core and graphql')
