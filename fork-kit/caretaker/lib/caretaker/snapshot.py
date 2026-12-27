"""What GitHub says now, as plain dicts. Every list is read whole or the read fails (GhError): a page missing, a
count that does not add up or an answer with errors is never taken for "there is nothing" (README, "Safety")."""
import re
import urllib.parse

from .gh import GhError

# Pages of 49, not 50: GitHub prices a query at (connections it may read) / 100, rounded, so 1 + 49 * 3 (labels,
# commits, closing issues) costs 1 point a page where 50 cost 2.
PR_FIELDS = '''number title isDraft state merged mergedAt closedAt updatedAt createdAt headRefName headRefOid
baseRefName isCrossRepository mergeable body
labels(first: 30) { nodes { name } }
commits(last: 1) { nodes { commit { committedDate statusCheckRollup { state } } } }
closingIssuesReferences(first: 20) { nodes { number repository { nameWithOwner } } }'''

OPEN_PRS = '''query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef { name }
    pullRequests(states: OPEN, first: 49, after: $after, orderBy: {field: CREATED_AT, direction: ASC}) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes { %s }
    }
    lastMerged: pullRequests(states: MERGED, first: 1, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number updatedAt }
    }
  }
}''' % PR_FIELDS

MERGED_PRS = '''query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: MERGED, first: 49, after: $after, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { %s headRef { name target { oid } } }
    }
  }
}''' % PR_FIELDS

ONE_PR = '''query($owner: String!, $name: String!, $n: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $n) { %s headRef { name target { oid } } } }
}''' % PR_FIELDS

ITEM_FIELDS = '''__typename
... on Issue { number state stateReason closedAt updatedAt title body labels(first: 30) { nodes { name } } }
... on PullRequest { number state merged mergedAt closedAt updatedAt title isDraft labels(first: 30) { nodes { name } } }'''

BOARD = '''query($owner: String!, $number: Int!, $after: String) {
  %s(login: $owner) {
    projectV2(number: $number) {
      id closed
      field(name: "%s") { ... on ProjectV2SingleSelectField { id name options { id name } } }
      items(first: 100, after: $after) {
        totalCount pageInfo { hasNextPage endCursor }
        nodes {
          id isArchived type updatedAt
          fieldValueByName(name: "%s") { ... on ProjectV2ItemFieldSingleSelectValue { name optionId } }
          content {
            ... on Issue { number state closedAt updatedAt repository { nameWithOwner } labels(first: 30) { nodes { name } } }
            ... on PullRequest { number state merged closedAt updatedAt isDraft repository { nameWithOwner } labels(first: 30) { nodes { name } } }
          }
        }
      }
    }
  }
}'''

BOARD_ITEM = '''query($id: ID!) {
  node(id: $id) {
    ... on ProjectV2Item {
      id isArchived
      project { id }
      fieldValueByName(name: "%s") { ... on ProjectV2ItemFieldSingleSelectValue { name optionId } }
      content {
        ... on Issue { number state repository { nameWithOwner } labels(first: 30) { nodes { name } } }
        ... on PullRequest { number state merged isDraft repository { nameWithOwner } labels(first: 30) { nodes { name } } }
      }
    }
  }
}'''

NAME = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
FIELD = re.compile(r'^[A-Za-z0-9 _.-]{1,60}$')


def split(repo):
    if not NAME.match(repo or ''):
        raise ValueError(f'not OWNER/REPO: {repo!r}')
    return repo.split('/', 1)


def _names(conn):
    return sorted(n['name'] for n in ((conn or {}).get('nodes') or []) if n and n.get('name'))


def pr_view(node):
    """A pull request node as the rules read it."""
    commit = ((((node.get('commits') or {}).get('nodes') or [None])[-1] or {}).get('commit') or {})
    rollup = (commit.get('statusCheckRollup') or {}).get('state')
    head_ref = node.get('headRef') if 'headRef' in node else 'unread'
    return {
        'number': node['number'], 'title': node.get('title') or '', 'draft': bool(node.get('isDraft')),
        'state': node.get('state'), 'merged': bool(node.get('merged')), 'mergedAt': node.get('mergedAt'),
        'closedAt': node.get('closedAt'), 'updatedAt': node.get('updatedAt'), 'createdAt': node.get('createdAt'),
        'head': node.get('headRefOid') or '', 'branch': node.get('headRefName') or '',
        'base': node.get('baseRefName') or '', 'fork': bool(node.get('isCrossRepository')),
        'mergeable': node.get('mergeable') or 'UNKNOWN', 'checks': rollup or 'NONE',
        'committedAt': commit.get('committedDate'), 'labels': _names(node.get('labels')),
        'body': node.get('body') or '',
        'closes': sorted({(r['repository']['nameWithOwner'], r['number'])
                          for r in ((node.get('closingIssuesReferences') or {}).get('nodes') or [])
                          if r and r.get('repository')}),
        'headRef': head_ref if head_ref == 'unread' else (
            None if not head_ref else {'name': head_ref.get('name'), 'oid': (head_ref.get('target') or {}).get('oid')}),
    }


def open_prs(gh, repo):
    """(default branch, [open pull requests], merged mark). Fails unless every page came and the count is GitHub's
    total. The merged mark ("number@updatedAt" of the merged PR updated last, '' when none, None when not read) changes
    whenever a PR is merged or a merged PR changes: the merged scan is skipped while it stays the same."""
    owner, name = split(repo)
    out, after, total, default, mark = [], None, None, None, None
    for _ in range(40):
        data = gh.graphql(OPEN_PRS, {'owner': owner, 'name': name, 'after': after})
        r = data.get('repository')
        if not r:
            raise GhError(f'{repo}: repository not readable')
        default = (r.get('defaultBranchRef') or {}).get('name')
        lm = r.get('lastMerged')
        if mark is None and isinstance(lm, dict) and isinstance(lm.get('nodes'), list):
            n = (lm['nodes'] or [None])[0]
            mark = f'{n.get("number")}@{n.get("updatedAt")}' if isinstance(n, dict) else ''
        conn = r['pullRequests']
        total = conn.get('totalCount')
        out += [pr_view(n) for n in conn.get('nodes') or [] if n]
        if not conn['pageInfo']['hasNextPage']:
            break
        after = conn['pageInfo']['endCursor']
    else:
        raise GhError(f'{repo}: too many open pull requests to read')
    if total is None or len(out) != total or not default:
        raise GhError(f'{repo}: open pull requests read {len(out)} of {total}: a partial answer, not used')
    return default, out, mark


def merged_prs(gh, repo, since, max_pages=10):
    """(merged pull requests updated at or after `since` (ISO), complete). complete is False when max_pages ran out
    first: what was read is still positive evidence, and the report says the read was cut."""
    owner, name = split(repo)
    out, after = [], None
    for _ in range(max_pages):
        data = gh.graphql(MERGED_PRS, {'owner': owner, 'name': name, 'after': after})
        r = data.get('repository')
        if not r:
            raise GhError(f'{repo}: repository not readable')
        conn = r['pullRequests']
        nodes = [n for n in conn.get('nodes') or [] if n]
        for n in nodes:
            if (n.get('updatedAt') or '') < since:
                return out, True
            out.append(pr_view(n))
        if not conn['pageInfo']['hasNextPage']:
            return out, True
        after = conn['pageInfo']['endCursor']
    return out, False


def one_pr(gh, repo, number):
    owner, name = split(repo)
    data = gh.graphql(ONE_PR, {'owner': owner, 'name': name, 'n': int(number)})
    node = (data.get('repository') or {}).get('pullRequest')
    if not node:
        raise GhError(f'{repo}#{number}: not readable', missing=True)
    return pr_view(node)


def pr_comments(gh, repo, number, since=None, pages=10):
    """[{url, body, association}] of a pull request's comments (updated since `since`, an ISO time, when given), read whole or a
    GhError."""
    split(repo)
    q = f'&since={urllib.parse.quote(since, safe="")}' if since else ''
    out = []
    for page in range(1, pages + 1):
        data = gh.rest('GET', f'repos/{repo}/issues/{int(number)}/comments?per_page=100&page={page}{q}')
        if not isinstance(data, list):
            raise GhError(f'{repo}#{number}: comments not readable')
        out += [{'url': c.get('html_url') or '', 'body': c.get('body') or '', 'association': c.get('author_association')}
                for c in data if isinstance(c, dict)]
        if len(data) < 100:
            return out
    raise GhError(f'{repo}#{number}: more than {pages * 100} comments: not read whole')


def items(gh, repo, numbers):
    """{n: issue or pull request} for these numbers of one repository; a number GitHub does not have is left out.
    Asked 50 at a time by alias (one call per 50)."""
    owner, name = split(repo)
    out = {}
    nums = sorted({int(n) for n in numbers})
    for i in range(0, len(nums), 50):
        chunk = nums[i:i + 50]
        body = ' '.join(f'i{n}: issueOrPullRequest(number: {n}) {{ {ITEM_FIELDS} }}' for n in chunk)
        q = 'query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { %s } }' % body
        try:
            data = gh.graphql(q, {'owner': owner, 'name': name})
        except GhError as e:
            if not e.missing:
                raise
            # one number that is not there fails the whole batch: ask one by one
            data = {'repository': {}}
            for n in chunk:
                one = 'query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { %s } }' % (
                    f'i{n}: issueOrPullRequest(number: {n}) {{ {ITEM_FIELDS} }}')
                try:
                    data['repository'].update(gh.graphql(one, {'owner': owner, 'name': name})['repository'] or {})
                except GhError as e2:
                    if not e2.missing:
                        raise
        repo_data = data.get('repository')
        if repo_data is None:
            raise GhError(f'{repo}: repository not readable')
        for n in chunk:
            node = repo_data.get(f'i{n}')
            if not node:
                continue
            kind = 'pr' if node.get('__typename') == 'PullRequest' else 'issue'
            state = node.get('state')
            out[n] = {'number': n, 'kind': kind, 'state': state, 'merged': bool(node.get('merged')),
                      'closed': state in ('CLOSED', 'MERGED'), 'closedAt': node.get('closedAt'),
                      'mergedAt': node.get('mergedAt'), 'stateReason': node.get('stateReason'),
                      'updatedAt': node.get('updatedAt'), 'title': node.get('title') or '',
                      'body': node.get('body') or '', 'labels': _names(node.get('labels')),
                      'draft': bool(node.get('isDraft'))}
    return out


def _content(c):
    if not c or 'number' not in c:
        return None
    return {'repo': (c.get('repository') or {}).get('nameWithOwner'), 'number': c['number'],
            'kind': 'pr' if 'merged' in c else 'issue', 'state': c.get('state'), 'merged': bool(c.get('merged')),
            'closed': c.get('state') in ('CLOSED', 'MERGED'), 'closedAt': c.get('closedAt'),
            'updatedAt': c.get('updatedAt'), 'draft': bool(c.get('isDraft')), 'labels': _names(c.get('labels'))}


def board(gh, cfg):
    """The board: {id, field: {id, options {name: id}}, items: [...]}, every item or a GhError."""
    kind = {'user': 'user', 'organization': 'organization'}[cfg['ownerType']]
    field = cfg['status']['field']
    if not FIELD.match(field):
        raise ValueError(f'status field name {field!r}')
    q = BOARD % (kind, field, field)
    out, after, total, meta = [], None, None, None
    for _ in range(50):
        data = gh.graphql(q, {'owner': cfg['owner'], 'number': int(cfg['number']), 'after': after})
        p = (data.get(kind) or {}).get('projectV2')
        if not p:
            raise GhError(f'board {cfg["owner"]}/{cfg["number"]}: not readable')
        f = p.get('field') or {}
        if not f.get('id'):
            raise GhError(f'board {cfg["owner"]}/{cfg["number"]}: no single-select field {field!r}')
        meta = {'id': p['id'], 'closed': bool(p.get('closed')),
                'field': {'id': f['id'], 'options': {o['name']: o['id'] for o in f.get('options') or []}}}
        conn = p['items']
        total = conn.get('totalCount')
        for n in conn.get('nodes') or []:
            if not n:
                continue
            v = n.get('fieldValueByName') or {}
            out.append({'id': n['id'], 'archived': bool(n.get('isArchived')), 'type': n.get('type'),
                        'updatedAt': n.get('updatedAt'), 'status': v.get('name') or '',
                        'content': _content(n.get('content'))})
        if not conn['pageInfo']['hasNextPage']:
            break
        after = conn['pageInfo']['endCursor']
    else:
        raise GhError('board: too many items to read')
    if total is None or len(out) != total:
        raise GhError(f'board items read {len(out)} of {total}: a partial answer, not used')
    meta['items'] = out
    return meta


def board_item(gh, item_id, field):
    data = gh.graphql(BOARD_ITEM % field, {'id': item_id})
    n = data.get('node')
    if not n:
        raise GhError(f'board item {item_id}: gone', missing=True)
    v = n.get('fieldValueByName') or {}
    return {'id': n['id'], 'archived': bool(n.get('isArchived')), 'project': (n.get('project') or {}).get('id'),
            'status': v.get('name') or '', 'content': _content(n.get('content'))}


def branch_sha(gh, repo, branch):
    """The branch's tip now, or None when GitHub has no such branch."""
    try:
        data = gh.rest('GET', f'repos/{repo}/git/ref/heads/{urllib.parse.quote(branch, safe="/")}')
    except GhError as e:
        if e.missing:
            return None
        raise
    if not isinstance(data, dict) or data.get('ref') != f'refs/heads/{branch}':
        return None          # GitHub answers a prefix with a list: not this branch
    obj = data.get('object') if isinstance(data.get('object'), dict) else {}
    return obj.get('sha')


# ------------------------------------------------------------------------------------------------ Actions runs

SHA = re.compile(r'^[0-9a-f]{40}$')


def _run_view(r):
    return {'id': r['id'], 'name': r.get('name') or '', 'workflow': r.get('workflow_id'), 'status': r.get('status'),
            'conclusion': r.get('conclusion'), 'attempt': int(r.get('run_attempt') or 1), 'head': r.get('head_sha')}


def _scope(gh, repo, path):
    return [gh.actions_scope(repo) if hasattr(gh, 'actions_scope') else repo, path]


def _cached(entry, scope):
    """A cache entry of head_runs as the state file holds it, or None when it is not one (old or hand-edited state)."""
    if not isinstance(entry, dict) or entry.get('scope') != scope:
        return None
    if not isinstance(entry.get('etag'), str) or not entry['etag']:
        return None
    runs = entry.get('runs')
    keys = ('id', 'name', 'workflow', 'status', 'conclusion', 'attempt', 'head')
    if not isinstance(runs, list) or not all(isinstance(r, dict) and all(k in r for k in keys) for r in runs):
        return None
    return entry


def head_runs(gh, repo, sha, cache=None):
    """The newest Actions run of each workflow for one head commit, or a GhError (a list cut short is not used).
    With `cache` ({sha: {etag, runs}}, kept in the state file) the read is conditional: GitHub's 304 "unchanged"
    costs no rate limit and gives back the runs read last time; a new answer replaces the entry."""
    split(repo)
    if not SHA.match(sha or ''):
        raise GhError(f'{repo}: not a head commit: {sha!r}')
    path = f'repos/{repo}/actions/runs?head_sha={sha}&per_page=100'
    if cache is None:
        data = gh.rest('GET', path)
    else:
        old = _cached(cache.get(sha), _scope(gh, repo, path))
        data, etag = gh.get_if_changed(path, old['etag'] if old else None)
        if old and data is None and etag == old['etag']:
            return [dict(r) for r in old['runs']]
    runs = (data or {}).get('workflow_runs') if isinstance(data, dict) else None
    total = (data or {}).get('total_count') if isinstance(data, dict) else None
    if not isinstance(runs, list) or not isinstance(total, int) or total != len(runs):
        raise GhError(f'{repo}: runs of {sha[:7]} read {len(runs or [])} of {total}: a partial answer, not used')
    newest = {}
    for r in runs:
        if isinstance(r, dict) and r.get('head_sha') == sha:
            w = r.get('workflow_id')
            if w not in newest or r['id'] > newest[w]['id']:
                newest[w] = r
    views = [_run_view(r) for r in newest.values()]
    if cache is not None:
        if etag:
            cache[sha] = {'scope': _scope(gh, repo, path), 'etag': etag, 'runs': [dict(r) for r in views]}
        else:
            cache.pop(sha, None)
    return views


def branch_runs(gh, repo, workflow, branch, cache, page=20):
    """The newest `page` runs of one workflow on one branch, newest first, each a run view with `event` and
    `created`. Read with the ETag kept in `cache` ({workflow: {etag, runs}}): a 304 gives back the runs read last
    time and costs no rate limit."""
    split(repo)
    path = (f'repos/{repo}/actions/workflows/{workflow}/runs?branch={urllib.parse.quote(branch, safe="")}'
            f'&per_page={int(page)}'
            '&exclude_pull_requests=true')
    old = _cached(cache.get(workflow), _scope(gh, repo, path))
    data, etag = gh.get_if_changed(path, old['etag'] if old else None)
    if old and data is None and etag == old['etag']:
        return [dict(r) for r in old['runs']]
    runs = (data or {}).get('workflow_runs') if isinstance(data, dict) else None
    if not isinstance(runs, list):
        raise GhError(f'{repo}: runs of {workflow} on {branch}: not a list of runs, not used')
    views = sorted((dict(_run_view(r), event=r.get('event') or '', created=r.get('created_at') or '')
                    for r in runs if isinstance(r, dict) and isinstance(r.get('id'), int)),
                   key=lambda v: v['id'], reverse=True)
    if etag:
        cache[workflow] = {'scope': _scope(gh, repo, path), 'etag': etag, 'runs': [dict(v) for v in views]}
    else:
        cache.pop(workflow, None)
    return views


def run(gh, repo, run_id):
    split(repo)
    return _run_view(gh.rest('GET', f'repos/{repo}/actions/runs/{int(run_id)}'))


def run_jobs(gh, repo, run_id):
    """The jobs of a run's newest attempt: [{id, name, conclusion, runner, steps: [[name, conclusion]]}]."""
    split(repo)
    data = gh.rest('GET', f'repos/{repo}/actions/runs/{int(run_id)}/jobs?filter=latest&per_page=100')
    jobs = (data or {}).get('jobs') if isinstance(data, dict) else None
    total = (data or {}).get('total_count') if isinstance(data, dict) else None
    if not isinstance(jobs, list) or not isinstance(total, int) or total != len(jobs):
        raise GhError(f'{repo}: jobs of run {run_id} read {len(jobs or [])} of {total}: a partial answer, not used')
    return [{'id': j['id'], 'name': j.get('name') or '', 'conclusion': j.get('conclusion'),
             'runner': j.get('runner_name') or '',
             'steps': [[s.get('name') or '', s.get('conclusion')] for s in j.get('steps') or [] if s]}
            for j in jobs if isinstance(j, dict)]


def job_log(gh, repo, job_id, tail=400_000):
    """The end of one job's log (plain text)."""
    split(repo)
    return (gh.text(f'repos/{repo}/actions/jobs/{int(job_id)}/logs') or '')[-tail:]
