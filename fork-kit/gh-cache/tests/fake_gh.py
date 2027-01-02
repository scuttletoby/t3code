#!/usr/bin/env python3
"""A stand-in for GitHub's gh in the gh-cache tests: no network. Every call is one line in $FAKE_GH_DIR/calls.jsonl.

State in $FAKE_GH_DIR: `rest` (the REST body; its ETag is a hash of it), `gql` (what GraphQL reads print), `fail`
(an HTTP status every call fails with; 403 is a used-up rate limit), `sleep` (seconds each GraphQL read takes), `checks_exit`
(what `pr checks` exits with: 1 a check failed, 8 one is pending), `project` (what `project item-list|field-list`
prints), `probe` (the board's updatedAt in a project probe; `probe_items` items, `probe_fail` makes the probe
fail, `probe_item` the first item's updatedAt, `probe_after` the board's updatedAt once the next real board read ran). Like
gh 2.x: `--include` prints a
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


def probe(v):
    """gh-cache's board probe: pages of `probe_items` items (cursor: the index), fields on request."""
    if read('probe_fail'):
        sys.stderr.write('GraphQL: API rate limit already exceeded\n')
        return 1
    project = {'id': 'P', 'updatedAt': read('probe', 't1').strip()}
    if v['fields']:
        project['fields'] = {'totalCount': 1, 'nodes': [{'id': 'F', 'name': 'Status'}]}
    if v['items']:
        total, start = int(read('probe_items', '3')), int(v['after'] or -1) + 1
        end = min(total, start + v['first'])
        project['items'] = {'totalCount': total, 'pageInfo': {'hasNextPage': end < total, 'endCursor': str(end - 1)},
                            'nodes': [{'id': 'I%d' % i, 'updatedAt': read('probe_item') if i == 0 else 't'}
                                      for i in range(start, end)]}
    root = {'projectV2': project}
    sys.stdout.write(json.dumps({'data': {'viewer': root} if 'login' not in v else {'repositoryOwner': root}}))
    return 0


def main(argv):
    stdin = sys.stdin.read() if '--input' in argv and argv[argv.index('--input') + 1] == '-' else None
    with open(os.path.join(D, 'calls.jsonl'), 'a') as f:
        f.write(json.dumps({'argv': argv, 'stdin': stdin}) + '\n')
    fail = read('fail').strip()
    headers = dict(h.split(': ', 1) for i, h in enumerate(argv) if i and argv[i - 1] == '-H')
    expr = argv[argv.index('--jq') + 1] if '--jq' in argv else None
    if argv[:2] == ['api', 'graphql'] and stdin and 'on ProjectV2' in stdin:
        return probe(json.loads(stdin)['variables'])
    if argv[:1] == ['project']:
        if read('probe_after'):                 # the board changes while this call reads it
            os.replace(os.path.join(D, 'probe_after'), os.path.join(D, 'probe'))
        sys.stdout.write(read('project'))
        return 0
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
        if fail == '403':
            status, line, body, code = 403, 'HTTP/2.0 403 Forbidden', '{"message":"API rate limit exceeded"}', 1
            sys.stderr.write('gh: API rate limit exceeded for user ID 1. (HTTP 403)\n')
        elif fail:
            status, line, body, code = int(fail), f'HTTP/2.0 {fail} Bad Gateway', '{"message":"Server Error"}', 1
            sys.stderr.write(f'gh: Server Error (HTTP {fail})\n')
        elif headers.get('If-None-Match', '').replace('W/', '') == etag.replace('W/', ''):
            status, line, body, code = 304, 'HTTP/2.0 304 Not Modified', '', 1
            sys.stderr.write('unexpected end of JSON input\n' if expr else 'gh: HTTP 304\n')
        else:
            status, line, code = 200, 'HTTP/2.0 200 OK', 0
        if '--include' in argv:
            left = 0 if fail == '403' else int(read('left').strip() or 4000)
            limit = int(read('limit').strip() or 5000)
            reset = read('reset').strip() or '1797650585'
            out.append(f'{line}\r\nEtag: {etag}\r\nX-Ratelimit-Limit: {limit}\r\nX-Ratelimit-Remaining: {left}\r\n'
                       f'X-Ratelimit-Used: {limit - left}\r\nX-Ratelimit-Reset: {reset}\r\n'
                       'X-Ratelimit-Resource: core\r\n\r\n')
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
