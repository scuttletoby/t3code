#!/usr/bin/env python3
"""A stand-in for GitHub's gh in the gh-cache tests: no network. Every call is one line in $FAKE_GH_DIR/calls.jsonl.

State in $FAKE_GH_DIR: `rest` (the REST body; its ETag is a hash of it), `gql` (what GraphQL reads print), `fail`
(an HTTP status every call fails with), `sleep` (seconds each GraphQL read takes), `checks_exit`
(what `pr checks` exits with: 1 a check failed, 8 one is pending). Like gh 2.x: `--include` prints a
status line and CRLF headers, then a blank CRLF line; a matching If-None-Match is a 304 with exit 1; --jq takes
`.name` (a string prints raw) or `.items[]` (one value per line).
"""
import hashlib, json, os, sys, time

D = os.environ['FAKE_GH_DIR']


def read(name, default=''):
    try:
        with open(os.path.join(D, name)) as f:
            return f.read()
    except FileNotFoundError:
        return default


def jq(body, expr):
    doc = json.loads(body)
    if expr.endswith('[]'):
        values = doc[expr[1:-2]]
    else:
        values = [doc[expr[1:]]]
    return ''.join((v if isinstance(v, str) else json.dumps(v, separators=(',', ':'))) + '\n' for v in values)


def main(argv):
    stdin = sys.stdin.read() if '--input' in argv and argv[argv.index('--input') + 1] == '-' else None
    with open(os.path.join(D, 'calls.jsonl'), 'a') as f:
        f.write(json.dumps({'argv': argv, 'stdin': stdin}) + '\n')
    fail = read('fail').strip()
    headers = dict(h.split(': ', 1) for i, h in enumerate(argv) if i and argv[i - 1] == '-H')
    expr = argv[argv.index('--jq') + 1] if '--jq' in argv else None
    if argv[:2] == ['api', 'graphql'] or argv[:1] == ['pr'] or argv[:1] == ['issue']:
        time.sleep(float(read('sleep', '0') or 0))
        if fail:
            sys.stderr.write(f'HTTP {fail}: Bad Gateway (https://api.github.com/graphql)\n')
            return 1
        if argv[:2] == ['pr', 'checks']:
            sys.stdout.write(read('gql'))
            return int(read('checks_exit', '0') or 0)
        if argv[:2] == ['pr', 'merge']:
            sys.stdout.write('merged\n')
            return 0
        sys.stdout.write(read('gql', '{"data":{}}\n'))
        return 0
    if argv[:1] == ['api']:
        body = read('rest', '{}')
        etag = 'W/"%s"' % hashlib.sha256(body.encode()).hexdigest()[:16]
        out = []
        if fail:
            status, line, body, code = int(fail), f'HTTP/2.0 {fail} Bad Gateway', '{"message":"Server Error"}', 1
            sys.stderr.write(f'gh: Server Error (HTTP {fail})\n')
        elif headers.get('If-None-Match', '').replace('W/', '') == etag.replace('W/', ''):
            status, line, body, code = 304, 'HTTP/2.0 304 Not Modified', '', 1
            sys.stderr.write('unexpected end of JSON input\n' if expr else 'gh: HTTP 304\n')
        else:
            status, line, code = 200, 'HTTP/2.0 200 OK', 0
        if '--include' in argv:
            out.append(f'{line}\r\nEtag: {etag}\r\nX-Ratelimit-Remaining: 10\r\n\r\n')
        if status == 200:
            out.append(jq(body, expr) if expr else body)
        elif status != 304:
            out.append(body)
        sys.stdout.write(''.join(out))
        return code
    sys.stdout.write('ok ' + ' '.join(argv) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
