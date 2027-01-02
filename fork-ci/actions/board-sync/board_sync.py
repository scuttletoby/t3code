"""board-sync: keeps a GitHub Project (v2) board and the issues of one repository in step with the work, on the GitHub
event itself, never on a timer (README.md next to this file).

Every run reads the item's state as it is now (never the event's copy of it) and writes only the difference, so a run
again, a dropped or late event and a run that stopped half-way all end in the same board: the next event or run of the
same item finishes the work. Two tokens: the repository's own token reads and writes issues; a separate board token
(a user-owned project needs a personal token, the workflow token cannot reach it) reads and writes the project only.

  board_sync.py event                      the event in GITHUB_EVENT_NAME / GITHUB_EVENT_PATH (an Actions run)
  board_sync.py issue N                    bring issue N's card in step
  board_sync.py pr N                       pull request N: its card, the issues it names, and after a merge their
                                           closing and "Current state" line
  board_sync.py backfill                   once, for a new board or after an outage: adds every open issue and pull
                                           request that has no card, and cleans the cards of closed ones;
                                           --done-days N also adds the issues closed and pull requests merged in the
                                           last N days, in the done status (only where the closed rule is `done`)
Common: --repo OWNER/NAME --config .t3code/issues.json [--dry-run]
"""
import argparse
import datetime
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlencode

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'issue-state'))
import issue_text as it

OWNER_LABEL = 'status:needs-owner-decision'
ACTIONS = ('remove', 'done', 'keep')
BATCH = 20                 # mutations or reads in one GraphQL call
ATTEMPTS = 6               # tries of one call that GitHub refused for load (rate limit, 5xx); then the run fails red
FIXED = '<!-- board-sync: fixed by #{pr} -->'
TRUSTED = {'OWNER', 'MEMBER', 'COLLABORATOR'}   # pull request authors whose text may close issues and edit bodies
RATE = re.compile(r'rate.?limit|secondary|abuse|submitted too quickly', re.IGNORECASE)
GRAPHQL_TIMEOUT = 'Something went wrong while executing your query'   # GitHub's own text for a timed-out query
TRANSPORT = re.compile(r'timeout|timed out|connection reset|connection refused|\bEOF\b|TLS handshake|no such host|'
                       r'temporar', re.IGNORECASE)


class ConfigError(Exception):
    pass


class Unclear(Exception):
    """GitHub did not answer, or answered something that cannot be acted on: nothing more is written for that item.
    `transient`: GitHub refused it for load or the connection failed, so the same call may work later."""

    def __init__(self, text, transient=False):
        super().__init__(text)
        self.transient = transient


# ---------------------------------------------------------------------------------------------------------- config

def _keys(obj, allowed, where):
    if not isinstance(obj, dict):
        raise ConfigError(f'{where} must be an object')
    extra = sorted(set(obj) - set(allowed))
    if extra:
        raise ConfigError(f'{where}: unknown key {extra[0]!r} (known: {", ".join(sorted(allowed))})')


def _text(v, where, empty=False):
    if not isinstance(v, str) or (not empty and not v.strip()):
        raise ConfigError(f'{where} must be a non-empty string')
    return v


def _label_map(v, where):
    if not isinstance(v, dict) or not all(isinstance(k, str) and k and isinstance(x, str) and x for k, x in v.items()):
        raise ConfigError(f'{where} must map label names (or globs like "plugin:sky*") to option names')
    return dict(v)


def load_config(path):
    """The `board` section of the project's issues config, with every default filled in. None: the section is absent
    (the action is off)."""
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise ConfigError(f'{path}: {e}')
    if not isinstance(data, dict) or 'board' not in data:
        return None
    b = data['board']
    _keys(b, ('project', 'status', 'fields', 'issues', 'pullRequests', 'closeFixed', 'currentState', 'ownerLabel'),
          'board')
    p = b.get('project')
    _keys(p, ('owner', 'number'), 'board.project')
    if not isinstance(p.get('number'), int) or isinstance(p.get('number'), bool) or p['number'] < 1:
        raise ConfigError('board.project.number must be the project number (a positive integer)')
    s = b.get('status', {})
    _keys(s, ('field', 'new', 'working', 'done', 'labels', 'labelOnly'), 'board.status')
    status = {'field': _text(s.get('field', 'Status'), 'board.status.field'),
              'new': _text(s.get('new', 'Todo'), 'board.status.new'),
              'working': _text(s.get('working', 'In progress'), 'board.status.working'),
              'done': _text(s.get('done', 'Done'), 'board.status.done'),
              'labels': _label_map(s.get('labels', {}), 'board.status.labels')}
    only = s.get('labelOnly', [])
    if not isinstance(only, list) or not all(isinstance(v, str) and v in status['labels'].values() for v in only):
        raise ConfigError('board.status.labelOnly must be a list of status options mapped by labels')
    status['labelOnly'] = only
    fields = {}
    for name, f in (b.get('fields') or {}).items():
        where = f'board.fields.{name}'
        _keys(f, ('labels', 'follow', 'keep', 'default'), where)
        if name == status['field']:
            raise ConfigError(f'{where}: the status field is set by board.status, not by fields')
        if not isinstance(f.get('follow', False), bool):
            raise ConfigError(f'{where}.follow must be true or false')
        keep = f.get('keep', [])
        if not isinstance(keep, list) or not all(isinstance(k, str) and k for k in keep):
            raise ConfigError(f'{where}.keep must be a list of option names')
        fields[name] = {'labels': _label_map(f.get('labels', {}), f'{where}.labels'), 'follow': f.get('follow', False),
                        'keep': keep, 'default': _text(f['default'], f'{where}.default') if 'default' in f else None}
    i = b.get('issues', {})
    _keys(i, ('onClose',), 'board.issues')
    r = b.get('pullRequests', {})
    _keys(r, ('add', 'onMerge', 'onClose'), 'board.pullRequests')
    issues = {'onClose': i.get('onClose', 'done')}
    prs = {'add': r.get('add', True), 'onMerge': r.get('onMerge', 'done'), 'onClose': r.get('onClose', 'remove')}
    for where, v in (('board.issues.onClose', issues['onClose']), ('board.pullRequests.onMerge', prs['onMerge']),
                     ('board.pullRequests.onClose', prs['onClose'])):
        if v not in ACTIONS:
            raise ConfigError(f'{where} must be one of {", ".join(ACTIONS)}')
    if not isinstance(prs['add'], bool):
        raise ConfigError('board.pullRequests.add must be true or false')
    if not isinstance(b.get('closeFixed', True), bool):
        raise ConfigError('board.closeFixed must be true or false')
    cs = b.get('currentState', None)
    if cs is not None:
        _keys(cs, ('heading', 'create'), 'board.currentState')
        heading = _text(cs.get('heading', '## Current state'), 'board.currentState.heading')
        if not re.match(r'#{1,6} \S', heading):
            raise ConfigError('board.currentState.heading must be a Markdown heading, like "## Current state"')
        if not isinstance(cs.get('create', True), bool):
            raise ConfigError('board.currentState.create must be true or false')
        cs = {'heading': heading, 'create': cs.get('create', True)}
    return {'project': {'owner': _text(p.get('owner'), 'board.project.owner'), 'number': p['number']},
            'status': status, 'fields': fields, 'issues': issues, 'pullRequests': prs,
            'closeFixed': b.get('closeFixed', True), 'currentState': cs,
            'ownerLabel': _text(b.get('ownerLabel', OWNER_LABEL), 'board.ownerLabel')}


# ------------------------------------------------------------------------------------------------------- the rules

def first_match(mapping, labels):
    """The option of the first entry (in the config's order) whose label or glob matches one of the labels."""
    for pattern, option in mapping.items():
        if any(fnmatch.fnmatchcase(lab, pattern) for lab in labels):
            return option
    return None


def field_values(cfg, item, values):
    """The other single-select fields (not Status) one item's labels ask for: {field: option}, before the diff."""
    want = {}
    for name, f in cfg['fields'].items():
        cur_f = values.get(name)
        if cur_f in f['keep']:
            continue
        labelled = first_match(f['labels'], item['labels'])
        if labelled and (f['follow'] or not cur_f):
            want[name] = labelled
        elif not cur_f and not labelled and f['default']:
            want[name] = f['default']
    return want


def plan(cfg, item, current, add_closed=False):
    """What the card of one issue or pull request should get: ('add' | 'remove' | None, {field: option}).

    item: {'kind': 'Issue' | 'PullRequest', 'state': 'OPEN' | 'CLOSED' | 'MERGED', 'labels': [...],
           'working': an open pull request names this issue,
           'unlabeled': the labels ever taken off it (history_needed says when it is read), None when not read}
    current: {field: option} of its card, None when it has no card.
    add_closed: a closed or merged item without a card gets one when its rule is `done` (the backfill of finished
    work); otherwise only items that have a card are moved when they close.
    Only fields that differ are in the result, so an item already in step plans nothing (a rerun writes nothing)."""
    st, on = cfg['status'], current is not None
    values = current or {}
    if item['kind'] == 'PullRequest' and not cfg['pullRequests']['add'] and not on:
        return None, {}
    if item['state'] != 'OPEN':
        if item['kind'] == 'Issue':
            rule = cfg['issues']['onClose']
        else:
            rule = cfg['pullRequests']['onMerge' if item['state'] == 'MERGED' else 'onClose']
        if rule == 'keep' or not (on or (add_closed and rule == 'done')):
            return None, {}
        if rule == 'remove':
            return 'remove', {}
        # done: the status, and the other fields from its labels (a "Done by area" view needs the area)
        want = {st['field']: st['done'], **field_values(cfg, item, values)}
        return ('add' if not on else None), {k: v for k, v in want.items() if values.get(k) != v}
    working = item['kind'] == 'PullRequest' or item.get('working', False) or 'status:in-progress' in item['labels']
    want = {}
    cur = values.get(st['field'])
    labelled = first_match(st['labels'], item['labels'])
    gone = {v for k, v in st['labels'].items()
            if any(fnmatch.fnmatchcase(lab, k) for lab in item.get('unlabeled') or ())}
    resettable = (gone | {st['done']}) - {st['working'], st['new']}
    resettable.update(st['labelOnly'])
    if item.get('released'):
        resettable.add(st['working'])
    if labelled:
        want[st['field']] = labelled
    elif not cur or cur in resettable:
        want[st['field']] = st['working'] if working else st['new']
    elif working and cur == st['new']:
        want[st['field']] = st['working']
    want.update(field_values(cfg, item, values))
    return ('add' if not on else None), {k: v for k, v in want.items() if values.get(k) != v}


def history_needed(cfg, item, current):
    """Only an open item whose status is one a label stands for, with no such label on it now, needs its label history
    (one more read) to know whether that status is stale."""
    st = cfg['status']
    cur = (current or {}).get(st['field'])
    historical = set(st['labels'].values()) - {st['working'], st['new'], st['done'], *st['labelOnly']}
    return item['state'] == 'OPEN' and cur in historical and not first_match(st['labels'], item['labels'])


def touched(pr, repo):
    """(the issue numbers the pull request names, those of them it fixes). Named: a line of the body in issue-state's
    forms (`Fixes #N`, `Part of #N...`) or GitHub's own closing references. Fixed: a clear `Fixes #N` line or a GitHub
    closing reference. A mention inside other text is not counted (it may say "does not fix #N")."""
    claims, _, _ = it.claims(pr['body'] or '', repo)
    fixes = {n for n, c in claims.items() if c.fixes and not c.unclear} | set(pr['closing'])
    named = (set(claims) | set(pr['closing'])) - {pr['number']}
    return sorted(named), sorted(fixes - {pr['number']})


def card_issues(pr, named):
    """Title references affect cards only. They never enter the close or Current state steps."""
    title = {int(n) for n in re.findall(r'\b(?:part\s+of|fixes)\s+#([1-9][0-9]{0,9})\b', pr['title'], re.IGNORECASE)}
    return sorted((set(named) | title) - {pr['number']})


FENCE = re.compile(r'^ {0,3}(```|~~~)')
BREAK = re.compile(r'^ {0,3}(?:#{1,6}(?:\s|$)|(?:-[ \t]*){3,}$|(?:\*[ \t]*){3,}$|(?:_[ \t]*){3,}$)')


def with_state_line(body, number, line, heading, create):
    """The body with `line` added to the end of its "Current state" section (the first heading that starts with
    `heading`, outside code), or a new section on top when it has none and `create`. Unchanged when the section names
    pull request #number already (a rerun) or there is no section and not `create`."""
    nl = '\r\n' if '\r\n' in body else '\n'
    lines = body.split(nl) if body else []
    start, fenced = None, False
    for i, text in enumerate(lines):
        if FENCE.match(text):
            fenced = not fenced
        elif not fenced and re.match(re.escape(heading) + r'(?![\w-])', text.strip(), re.IGNORECASE):
            start = i
            break
    if start is None:
        if not create:
            return body
        return nl.join([heading, '', line, '']) + (nl + body if body.strip() else '')
    end, fenced = len(lines), False
    for j in range(start + 1, len(lines)):
        if FENCE.match(lines[j]):
            fenced = not fenced
        elif not fenced and BREAK.match(lines[j]):
            end = j
            break
    mine = re.compile(rf': #{number} merged\b')   # the line this tool writes; another mention of #number is not it
    if any(mine.search(text) for text in lines[start + 1:end]):
        return body
    at = end
    while at > start + 1 and not lines[at - 1].strip():
        at -= 1
    # under a list: one more item; under the heading or a paragraph: a blank line first (else it joins the paragraph)
    listed = at > start + 1 and lines[at - 1].lstrip().startswith(('-', '*', '+'))
    add = [line] if listed else ['', line]
    lines[at:at] = add
    if at + len(add) < len(lines) and lines[at + len(add)].strip():
        lines.insert(at + len(add), '')
    return nl.join(lines)


# ------------------------------------------------------------------------------------------------------ GitHub I/O

def transient(r):
    """Whether a failed `gh` call was refused for load or lost on the way, from GitHub's own signals only: a GraphQL
    error of type RATE_LIMITED, the HTTP status (429, 5xx, a 403 for a rate limit), or no HTTP answer at all (the
    connection). Never from the answer's data or an error's wording around a status: those hold user text."""
    try:
        data = json.loads(r.stdout or 'null')
    except ValueError:
        data = None
    err = r.stderr or ''
    codes = re.findall(r'\bHTTP (\d{3})\b', err)
    if codes:   # gh ends its message with the status: the last one is the answer's own (a 502 may carry errors too)
        code = int(codes[-1])
        return code in (429, 500, 502, 503, 504) or (code == 403 and bool(RATE.search(err)))
    if isinstance(data, dict) and data.get('errors'):
        return any(isinstance(e, dict) and (e.get('type') == 'RATE_LIMITED' or (
            not e.get('type') and str(e.get('message', '')).startswith(GRAPHQL_TIMEOUT))) for e in data['errors'])
    return bool(TRANSPORT.search(err) or RATE.search(err))


def gh_run(args, token=None, stdin=None):
    env = dict(os.environ)
    if token is not None:
        env['GH_TOKEN'] = token
    return subprocess.run(['gh', *args], text=True, errors='replace', capture_output=True, input=stdin, env=env, check=False)


class GitHub:
    """`gh` with one token (None: the one gh would use anyway). Calls GitHub refuses for load are tried again with a
    growing pause, at most ATTEMPTS times, then the run fails red: a stuck answer is shown, never waited out silently."""

    def __init__(self, run=gh_run, token=None, sleep=time.sleep, log=print):
        self.run, self.token, self.sleep, self.log = run, token, sleep, log
        self.calls = 0

    def pause(self, attempt, reason):
        pause = 5 * 2 ** attempt
        self.log(f'board-sync: {reason}; again in {pause}s')
        self.sleep(pause)

    def _call(self, args, stdin=None, retry=True):
        for attempt in range(ATTEMPTS):
            self.calls += 1
            r = self.run(args, self.token, stdin)
            if r.returncode == 0 or not retry or attempt == ATTEMPTS - 1 or not transient(r):
                return r
            self.pause(attempt, f'GitHub refused a call for load ({(r.stderr or "").strip()[:120]})')
        return r

    def graphql(self, query, retry=True, **variables):
        args = ['api', 'graphql', '-f', f'query={query}']
        for k, v in variables.items():
            if v is None:      # an unset nullable variable is null (a first page has no cursor)
                continue
            args += ['-F' if isinstance(v, int) and not isinstance(v, bool) else '-f', f'{k}={v}']
        r = self._call(args, retry=retry)
        try:
            data = json.loads(r.stdout or 'null')
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise Unclear(f'GitHub did not answer: {(r.stderr or "no data").strip()[:200]}', transient(r))
        errors = [e for e in data.get('errors') or [] if e.get('type') != 'NOT_FOUND']
        if errors or (r.returncode and not data.get('errors')):
            raise Unclear(f'GitHub refused: {(errors[0].get("message") if errors else r.stderr or "").strip()[:200]}',
                          transient(r))
        return data.get('data') or {}

    def rest(self, method, path, data=None, retry=True):
        args = ['api', '-X', method, path] + (['--input', '-'] if data is not None else [])
        r = self._call(args, stdin=json.dumps(data) if data is not None else None, retry=retry)
        if r.returncode:
            raise Unclear(f'{method} {path} failed: {(r.stderr or "").strip()[:200]}', transient(r))
        try:
            return json.loads(r.stdout) if r.stdout.strip() else None
        except ValueError:
            raise Unclear(f'{method} {path}: the answer is not JSON')


LABELS = 'labels(first: 100) { nodes { name } }'
CONTENT = ('__typename ... on Issue { id number state ' + LABELS + ' repository { nameWithOwner } } '
           '... on PullRequest { id number state ' + LABELS + ' repository { nameWithOwner } }')
# A card's values are read one field at a time by name (only the fields the config manages): `fieldValueByName` is no
# connection, so a page of 100 cards costs 1 GraphQL point where a `fieldValues` list under each card cost 2. The names
# go as variables, never into the query text.
def values_query(n):
    """The selection of the managed fields' values on a card, aliased v0..v{n-1}, and its variable declarations."""
    return (' '.join(f'v{k}: fieldValueByName(name: $v{k}) {{ ... on ProjectV2ItemFieldSingleSelectValue {{ name '
                     f'updatedAt }} }}' for k in range(n)),
            ''.join(f', $v{k}: String!' for k in range(n)))


# The project's id and single-select fields, asked of the login as a user and as an organization in one call (the one
# that is not that kind answers NOT_FOUND, which is no error here).
META = ('%s: %s(login: $login) { projectV2(number: $n) { id closed fields(first: 50) { nodes { ... on '
        'ProjectV2SingleSelectField { id name options { id name } } } } } }')


PR_LINKS = ('isCrossRepository authorAssociation closingIssuesReferences(first: 50) { nodes { number '
            'repository { nameWithOwner } } }')


class Repo:
    """The repository's issues and pull requests, with the repository's own token."""

    def __init__(self, gh, repo):
        self.gh, self.repo = gh, repo
        self.owner, self.name = repo.split('/')
        self._working = None

    def _repository(self, fields, **variables):
        decl = ''.join(f', ${k}: {"Int!" if isinstance(v, int) else "String"}' for k, v in variables.items())
        data = self.gh.graphql('query($owner: String!, $name: String!' + decl + ') { repository(owner: $owner, '
                               'name: $name) { ' + fields + ' } }', owner=self.owner, name=self.name, **variables)
        found = data.get('repository')
        if not isinstance(found, dict):
            raise Unclear(f'{self.repo}: the repository is not readable with this token')
        return found

    def _links(self, pr):
        return {'trusted': not pr['isCrossRepository'] and pr.get('authorAssociation') in TRUSTED,
                'closing': [x['number'] for x in pr['closingIssuesReferences']['nodes']
                            if x['repository']['nameWithOwner'].lower() == self.repo.lower()]}

    def item(self, number):
        """Issue or pull request `number` of this repository: {kind, id, number, state, labels, title, body, for an
        issue reopenedAt (its last reopening), for a pull request baseRefName, closedAt, mergedAt, trusted,
        closing}. None when the number does not exist here (or moved away)."""
        found = self._repository(
            'issueOrPullRequest(number: $n) { __typename ... on Issue { id number state title body ' + LABELS + ' '
            'repository { nameWithOwner } timelineItems(itemTypes: [REOPENED_EVENT], last: 1) { nodes { '
            '... on ReopenedEvent { createdAt } } } } ... on PullRequest { id number state title body baseRefName '
            'closedAt mergedAt ' + PR_LINKS + ' ' + LABELS + ' repository { nameWithOwner } } }',
            n=number).get('issueOrPullRequest')
        if not found or found.get('number') != number or \
                found['repository']['nameWithOwner'].lower() != self.repo.lower():
            return None
        out = {'kind': found['__typename'], 'id': found['id'], 'number': number, 'state': found['state'],
               'labels': [x['name'] for x in found['labels']['nodes']], 'title': found['title'] or '',
               'body': found['body'] or ''}
        if out['kind'] == 'Issue':
            reopened = [x for x in (found.get('timelineItems') or {}).get('nodes') or [] if x and x.get('createdAt')]
            out['reopenedAt'] = reopened[-1]['createdAt'] if reopened else None
        else:
            out.update(baseRefName=found['baseRefName'], closedAt=found.get('closedAt'),
                       mergedAt=found.get('mergedAt'), **self._links(found))
        return out

    def open_items(self, connection, read_links=False):
        """Every open issue (`issues`) or pull request (`pullRequests`, not those from a fork): [{kind, id, number,
        state, labels}]. A list that does not add up to GitHub's own count is refused (no backfill from a partial
        answer)."""
        out, after = [], None
        pulls = connection == 'pullRequests'
        extra = ('title body ' + PR_LINKS if read_links else 'isCrossRepository') if pulls else ''
        working, count = set(), 0
        while True:
            page = self._repository(f'{connection}(first: 100, states: OPEN, after: $after) {{ totalCount pageInfo {{ '
                                    f'hasNextPage endCursor }} nodes {{ id number state {extra} {LABELS} }} }}',
                                    after=after)[connection]
            count += len(page['nodes'])
            for x in page['nodes']:
                if pulls:
                    if x['isCrossRepository']:
                        continue
                    if read_links and x['authorAssociation'] in TRUSTED:
                        pr = {**x, **self._links(x)}
                        named, _ = touched(pr, self.repo)
                        working.update(card_issues(pr, named))
                out.append({'kind': 'PullRequest' if pulls else 'Issue', 'id': x['id'], 'number': x['number'],
                            'state': x['state'], 'labels': [lab['name'] for lab in x['labels']['nodes']]})
            if not page['pageInfo']['hasNextPage']:
                break
            after = page['pageInfo']['endCursor']
        if count != page['totalCount']:
            raise Unclear(f'{connection}: read {count} of {page["totalCount"]}; refusing a partial list')
        if pulls and read_links:
            self._working = working
        return out

    def working(self, number):
        if self._working is None:
            self.open_items('pullRequests', read_links=True)
        return number in self._working

    def forget_working(self):
        """The next `working` reads the open pull requests again."""
        self._working = None

    def finished_items(self, connection, since):
        """The issues closed (`issues`) or pull requests merged (`pullRequests`, not those from a fork) at or after
        `since` (an ISO time): [{kind, id, number, state, labels}]. Read newest-updated first and stopped at the first
        one updated before `since`: closing or merging updates an item, so no older one can have finished later. No
        total to check against (the read stops early); an item updated while the pages are read can move past the
        cursor and be missed, which a rerun picks up."""
        state, when = ('CLOSED', 'closedAt') if connection == 'issues' else ('MERGED', 'mergedAt')
        cross = ' isCrossRepository' if connection == 'pullRequests' else ''
        out, after = [], None
        while True:
            page = self._repository(f'{connection}(first: 100, states: {state}, after: $after, orderBy: {{field: '
                                    f'UPDATED_AT, direction: DESC}}) {{ pageInfo {{ hasNextPage endCursor }} nodes {{ '
                                    f'id number state updatedAt {when}{cross} {LABELS} }} }}', after=after)[connection]
            for x in page['nodes']:
                if (x.get('updatedAt') or '') < since:
                    return out
                if (x.get(when) or '') >= since and not x.get('isCrossRepository'):
                    out.append({'kind': 'Issue' if connection == 'issues' else 'PullRequest', 'id': x['id'],
                                'number': x['number'], 'state': x['state'],
                                'labels': [lab['name'] for lab in x['labels']['nodes']]})
            if not page['pageInfo']['hasNextPage']:
                return out
            after = page['pageInfo']['endCursor']

    def unlabeled(self, number, since=None):
        """The names of the labels taken off issue or pull request `number` after `since` (an ISO time; None: ever),
        from its last 100 such events."""
        events = ('timelineItems(itemTypes: [UNLABELED_EVENT], last: 100) { nodes { ... on UnlabeledEvent { createdAt '
                  'label { name } } } }')
        found = self._repository('issueOrPullRequest(number: $n) { ... on Issue { ' + events + ' } '
                                 '... on PullRequest { ' + events + ' } }', n=number).get('issueOrPullRequest') or {}
        return {(x.get('label') or {}).get('name') for x in (found.get('timelineItems') or {}).get('nodes') or []
                if x and (since is None or (x.get('createdAt') or '') > since)} - {None}

    def pulls_of_head(self, repository, branch, sha):
        """The commit association can omit a closed PR or point to the PR that carried it to main.
        Branch names can be reused, so require both the source repository and the exact head commit."""
        if not repository or not branch or not re.fullmatch(r'[0-9a-f]{40}', sha or ''):
            return []
        head = repository.split('/')[0] + ':' + branch
        numbers, page = set(), 1
        while True:
            query = urlencode({'state': 'all', 'head': head, 'per_page': 100, 'page': page})
            found = self.gh.rest('GET', f'repos/{self.repo}/pulls?{query}')
            for pr in found:
                source = pr['head']
                if (source['sha'] == sha and source['ref'] == branch and
                        (source.get('repo') or {}).get('full_name', '').lower() == repository.lower() and
                        pr['base']['repo']['full_name'].lower() == self.repo.lower()):
                    numbers.add(pr['number'])
            if len(found) < 100:
                return sorted(numbers)
            page += 1

    def has_comment(self, number, marker):
        """Whether any comment of issue `number` (every page) holds `marker`."""
        after = None
        while True:
            page = (self._repository('issue(number: $n) { comments(first: 100, after: $after) { pageInfo { '
                                     'hasNextPage endCursor } nodes { body } } }', n=number, after=after)
                    .get('issue') or {}).get('comments') or {}
            if any(marker in (c.get('body') or '') for c in page.get('nodes') or []):
                return True
            if not (page.get('pageInfo') or {}).get('hasNextPage'):
                return False
            after = page['pageInfo']['endCursor']

    def comment(self, number, body):
        # never tried again on its own: a comment GitHub took before a lost answer would be posted twice. The marker
        # check before it makes the next run's comment the one that counts.
        self.gh.rest('POST', f'repos/{self.repo}/issues/{number}/comments', {'body': body}, retry=False)

    def close(self, number):
        self.gh.rest('PATCH', f'repos/{self.repo}/issues/{number}', {'state': 'closed', 'state_reason': 'completed'})

    def set_body(self, number, body):
        # never tried again with the same text: a body read before the pause would undo edits made during it. The
        # caller reads the body again and plans the change again (Sync._state_line).
        self.gh.rest('PATCH', f'repos/{self.repo}/issues/{number}', {'body': body}, retry=False)


class Board:
    """One Project (v2), with the board token. Only single-select fields are managed."""

    def __init__(self, gh, owner, number):
        self.gh, self.owner, self.number = gh, owner, number
        self._meta = None
        self._meta_error = None
        self.fields = []   # the managed single-select fields, Status first (from the config, set by each read)

    def meta(self, cfg):
        """{'id': project id, 'fields': {name: {'id', 'options': {name: id}}}}; every configured field and option must
        exist (a renamed option is a red run, never a silent skip). A failure is kept: the run's other cards get it at
        once instead of reading again (an outage would cost each card its own retries)."""
        if not self._meta and not self._meta_error:
            try:
                self._read(cfg)
            except (Unclear, ConfigError) as e:
                self._meta_error = self._meta_error or e
        if self._meta_error:
            raise self._meta_error
        return self._meta

    def _read(self, cfg, extra='', decl='', **variables):
        """One call: the project (meta) and `extra`, a selection beside it (a card, so an event's first card costs one
        call, not two). Returns the call's data. A project that is not there or lacks a configured option is kept as
        the run's meta failure; a permanent API error may be the card's part, so Board.card tries the project alone."""
        self.fields = [cfg['status']['field'], *cfg['fields']]
        q = ('query($login: String!, $n: Int!' + decl + ') { ' + META % ('u', 'user') + ' ' +
             META % ('o', 'organization') + ' ' + extra + ' }')
        for attempt in range(ATTEMPTS):
            try:
                data = self.gh.graphql(q, retry=False, login=self.owner, n=self.number, **variables)
                project = (data.get('u') or {}).get('projectV2') or (data.get('o') or {}).get('projectV2')
                if not project:
                    raise Unclear(f'project {self.owner}#{self.number} is not readable with the board token '
                                  '(check project access and scope)', transient=True)
            except Unclear as e:
                if not e.transient or attempt == ATTEMPTS - 1:
                    if e.transient:
                        self._meta_error = e
                    raise
                self.gh.pause(attempt, e)
                continue
            try:
                self._meta = self._meta_of(cfg, project)
            except ConfigError as e:
                self._meta_error = e
                raise
            return data

    def _meta_of(self, cfg, data):
        fields = {f['name']: {'id': f['id'], 'options': {o['name']: o['id'] for o in f['options']}}
                  for f in data['fields']['nodes'] if f and f.get('options') is not None}
        wanted = {cfg['status']['field']: {cfg['status'][k] for k in ('new', 'working', 'done')}
                  | set(cfg['status']['labels'].values())}
        for name, f in cfg['fields'].items():
            wanted[name] = set(f['labels'].values()) | set(f['keep']) | ({f['default']} if f['default'] else set())
        for name, options in wanted.items():
            if name not in fields:
                raise ConfigError(f'the project has no single-select field {name!r}')
            missing = sorted(options - set(fields[name]['options']))
            if missing:
                raise ConfigError(f'the project field {name!r} has no option {missing[0]!r}')
        return {'id': data['id'], 'closed': data.get('closed', False), 'fields': fields}

    def _names(self):
        return {f'v{k}': name for k, name in enumerate(self.fields)}

    def _values(self, item):
        """{field: option} of a card's managed fields that have a value."""
        return {name: item[k]['name'] for k, name in self._names().items() if (item.get(k) or {}).get('name')}

    def _updated(self, item):
        """{field: when its value was last set}."""
        return {name: item[k].get('updatedAt') for k, name in self._names().items() if (item.get(k) or {}).get('name')}

    def card(self, cfg, content_id):
        """(meta, (item id, {field: option}, archived, {field: updatedAt}) of the content's card on this board, or
        None). The first card of a run reads the project in the same call."""
        self.fields = [cfg['status']['field'], *cfg['fields']]
        values, decl = values_query(len(self.fields))
        items = ('projectItems(first: 50, includeArchived: true) { nodes { id isArchived project { id } ' + values +
                 ' } }')
        extra = 'node(id: $id) { ... on Issue { ' + items + ' } ... on PullRequest { ' + items + ' } }'
        names = self._names()
        if self._meta or self._meta_error:
            meta = self.meta(cfg)
            data = self.gh.graphql('query($id: ID!' + decl + ') { ' + extra + ' }', id=content_id, **names)
        else:
            try:
                data = self._read(cfg, extra, ', $id: ID!' + decl, id=content_id, **names)
            except Unclear:
                if self._meta_error:
                    raise
                self.meta(cfg)   # the project alone: its failure is the run's; if it reads, the card's part failed
                raise
            meta = self._meta
        node = data.get('node')
        if not node or 'projectItems' not in node:
            raise Unclear(f'{content_id}: its board cards are not readable with the board token')
        for x in node['projectItems']['nodes']:
            if x and x['project']['id'] == meta['id']:
                return meta, (x['id'], self._values(x), x['isArchived'], self._updated(x))
        return meta, None

    def cards(self, project_id):
        """Every card of the board: [{id, archived, values, updated, content}] (content None for a draft). Refused
        when the pages do not add up to the board's own count. After meta (it knows the managed fields)."""
        values, decl = values_query(len(self.fields))
        out, after = [], None
        while True:
            data = self.gh.graphql('query($id: ID!, $after: String' + decl + ') { node(id: $id) { ... on ProjectV2 { '
                                   'items(first: 100, after: $after) { totalCount pageInfo { hasNextPage endCursor } '
                                   'nodes { id isArchived content { ' + CONTENT + ' } ' + values + ' } } } } }',
                                   id=project_id, after=after, **self._names())
            page = ((data.get('node') or {}).get('items')) if data else None
            if not page:
                raise Unclear('the board items are not readable with the board token')
            for x in page['nodes']:
                c = x.get('content') or {}
                out.append({'id': x['id'], 'archived': x['isArchived'], 'values': self._values(x),
                            'updated': self._updated(x),
                            'content': None if c.get('__typename') not in ('Issue', 'PullRequest') else {
                                'kind': c['__typename'], 'id': c['id'], 'number': c['number'], 'state': c['state'],
                                'repo': c['repository']['nameWithOwner'],
                                'labels': [lab['name'] for lab in c['labels']['nodes']]}})
            if not page['pageInfo']['hasNextPage']:
                break
            after = page['pageInfo']['endCursor']
        if len(out) != page['totalCount']:
            raise Unclear(f'read {len(out)} of {page["totalCount"]} board items; nothing is backfilled from a part')
        return out

    def add(self, project_id, content_ids):
        """{content id: item id}. Adding content that has a card already returns that card (GitHub's rule), so a
        repeat adds nothing."""
        out = {}
        for i in range(0, len(content_ids), BATCH):
            part = content_ids[i:i + BATCH]
            body = ' '.join(f'a{k}: addProjectV2ItemById(input: {{projectId: $p, contentId: $c{k}}}) {{ item {{ id }} }}'
                            for k in range(len(part)))
            decl = ''.join(f', $c{k}: ID!' for k in range(len(part)))
            data = self.gh.graphql(f'mutation($p: ID!{decl}) {{ {body} }}', p=project_id,
                                   **{f'c{k}': c for k, c in enumerate(part)})
            for k, c in enumerate(part):
                out[c] = ((data.get(f'a{k}') or {}).get('item') or {}).get('id')
                if not out[c]:
                    raise Unclear(f'{c}: GitHub did not add it to the board')
        return out

    def set(self, project_id, writes):
        """writes: [(item id, field id, option id)]."""
        for i in range(0, len(writes), BATCH):
            part = writes[i:i + BATCH]
            body = ' '.join(f's{k}: updateProjectV2ItemFieldValue(input: {{projectId: $p, itemId: $i{k}, fieldId: '
                            f'$f{k}, value: {{singleSelectOptionId: $o{k}}}}}) {{ projectV2Item {{ id }} }}'
                            for k in range(len(part)))
            decl = ''.join(f', $i{k}: ID!, $f{k}: ID!, $o{k}: String!' for k in range(len(part)))
            args = {}
            for k, (item, field, option) in enumerate(part):
                args.update({f'i{k}': item, f'f{k}': field, f'o{k}': option})
            self.gh.graphql(f'mutation($p: ID!{decl}) {{ {body} }}', p=project_id, **args)

    def remove(self, project_id, item_ids):
        for i in range(0, len(item_ids), BATCH):
            part = item_ids[i:i + BATCH]
            body = ' '.join(f'd{k}: deleteProjectV2Item(input: {{projectId: $p, itemId: $i{k}}}) {{ deletedItemId }}'
                            for k in range(len(part)))
            decl = ''.join(f', $i{k}: ID!' for k in range(len(part)))
            self.gh.graphql(f'mutation($p: ID!{decl}) {{ {body} }}', p=project_id,
                            **{f'i{k}': x for k, x in enumerate(part)})



# ---------------------------------------------------------------------------------------------------------- the runs

class Sync:
    def __init__(self, cfg, repo, board, dry=False, out=print):
        self.cfg, self.repo, self.board, self.dry, self.out = cfg, repo, board, dry, out
        self.writes = 0

    def _say(self, text):
        self.out(f'board-sync: {"(dry run) " if self.dry else ""}{text}')

    def _apply(self, meta, cards):
        """cards: [(label, content id, card or None, (action, {field: option}))]: the adds first (one call per 20),
        then the field values and removals."""
        pid, adds = meta['id'], [c for c in cards if c[3][0] == 'add']
        ids = {}
        for label, cid, _, (action, sets) in cards:
            if action or sets:
                self._say(f'{label}: {action or "set"}' + ''.join(f', {k}={v}' for k, v in sets.items()))
        if self.dry:
            return
        if adds:
            ids = self.board.add(pid, [c[1] for c in adds])
            self.writes += len(adds)
        writes, removes = [], []
        for _, cid, card, (action, sets) in cards:
            if action == 'remove':
                removes.append(card[0])
                continue
            item = card[0] if card else ids.get(cid)
            for field, option in sets.items():
                f = meta['fields'][field]
                writes.append((item, f['id'], f['options'][option]))
        if writes:
            self.board.set(pid, writes)
            self.writes += len(writes)
        if removes:
            self.board.remove(pid, removes)
            self.writes += len(removes)

    def _plan(self, item, values, updated, working=False, closed_at=None):
        st = self.cfg['status']
        current = (values or {}).get(st['field'])
        since = updated.get(st['field'])
        # A later manual status survives a delayed close or a rerun. Label-only options always follow labels.
        if (closed_at and since and since > closed_at and item['state'] == 'OPEN'
                and current not in st['labelOnly'] and not first_match(st['labels'], item['labels'])):
            action, changes = plan(self.cfg, item, values)
            changes.pop(st['field'], None)
            return action, changes
        if history_needed(self.cfg, item, values):
            item = {**item, 'unlabeled': self.repo.unlabeled(item['number'], since)}
        released = bool(closed_at)
        if (item['kind'] == 'Issue' and item['state'] == 'OPEN' and not working
                and (current in st['labelOnly'] or (released and current in (None, st['new'], st['working'])))
                and 'status:in-progress' not in item['labels'] and not first_match(st['labels'], item['labels'])):
            working = self.repo.working(item['number'])
        return plan(self.cfg, {**item, 'working': working, 'released': released}, values)

    def card(self, item, working=False, closed_at=None):
        """Bring the card of one issue or pull request ({kind, id, number, state, labels}) in step."""
        if not self.board:
            return
        meta, found = self.board.card(self.cfg, item['id'])
        if found and found[2]:
            self._say(f'#{item["number"]}: its card is archived; left alone')
            return
        p = self._plan(item, found[1] if found else None, found[3] if found else {}, working, closed_at)
        if p[0] or p[1]:
            self._apply(meta, [(f'#{item["number"]}', item['id'], found, p)])
            st = self.cfg['status']
            if item['kind'] == 'Issue' and p[1].get(st['field']) == st['working'] and not self.dry:
                self._still_working(item)

    def _still_working(self, item):
        """The pull request that made this run write `working` can have closed before the write. Its own run then takes
        the newer status for a person's choice, so this run reads the open pull requests again and plans once more."""
        self.repo.forget_working()
        if self.repo.working(item['number']):
            return
        st = self.cfg['status']
        meta, found = self.board.card(self.cfg, item['id'])
        if not found or found[2] or found[1].get(st['field']) != st['working']:
            return   # someone else has moved the card since
        p = self._plan(item, found[1], {}, closed_at=True)   # {}: the status is this run's own, not a person's
        if p[0] or p[1]:
            self._apply(meta, [(f'#{item["number"]}', item['id'], found, p)])

    def issue(self, number, working=False):
        item = self.repo.item(number)
        if not item:
            self._say(f'#{number}: not an issue or pull request of {self.repo.repo}; skipped')
            return None
        if item['kind'] == 'PullRequest':
            return self.pr(number, item)
        self.card(item, working)
        return item

    def pr(self, number, item=None):
        pr = item or self.repo.item(number)
        if not pr or pr['kind'] != 'PullRequest':
            self._say(f'#{number}: not a pull request of {self.repo.repo}; skipped')
            return None
        named, fixes = touched(pr, self.repo.repo) if pr['trusted'] else ([], [])
        if not pr['trusted']:
            self._say(f'#{number}: fork or untrusted author: its card only, the issues it names are left alone')
        # The issue side first, then the board: a board error (an expired token, a renamed option) must not cost a
        # merge its closes and lines. Each step is tried on its own (one locked issue must not stop the others); the
        # first error makes the run red at the end.
        steps = []
        if pr['state'] == 'MERGED':
            if self.cfg['closeFixed']:
                steps += [(n, 'close', lambda n=n: self._close_fixed(n, pr)) for n in fixes]
            if self.cfg['currentState']:
                steps += [(n, 'state line', lambda n=n: self._state_line(n, pr)) for n in named]
        steps.append((number, 'card', lambda: self.card(pr)))
        if pr['trusted']:
            steps += [(n, 'card', lambda n=n: self._issue_card(n, pr)) for n in card_issues(pr, named)]
        failed = None
        for n, what, step in steps:
            try:
                step()
            except (Unclear, ConfigError) as e:
                self._say(f'#{n}: its {what} failed: {e}')
                failed = failed or e
        if failed:
            raise failed
        return pr

    def _issue_card(self, n, pr):
        issue = self.repo.item(n)
        if issue and issue['kind'] == 'Issue':
            self.card(issue, working=pr['state'] == 'OPEN', closed_at=pr['closedAt'] or pr['mergedAt'])

    def _close_fixed(self, n, pr):
        issue = self.repo.item(n)
        if not issue or issue['kind'] != 'Issue' or issue['state'] != 'OPEN':
            return
        if self.cfg['ownerLabel'] in issue['labels']:
            self._say(f'#{n}: #{pr["number"]} says it fixes it, but it waits for an owner decision: left open')
            return
        if (issue['reopenedAt'] or '') > (pr['mergedAt'] or ''):
            self._say(f'#{n}: reopened after #{pr["number"]} was merged: a person wants it open; left open')
            return
        self._say(f'#{n}: closed, fixed by #{pr["number"]} (merged into {pr["baseRefName"]})')
        if self.dry:
            return
        marker = FIXED.format(pr=pr['number'])
        if not self.repo.has_comment(n, marker):
            self.repo.comment(n, f'{marker}\nFixed by #{pr["number"]}, merged into `{pr["baseRefName"]}`.')
            self.writes += 1
        self.repo.close(n)
        self.writes += 1

    def _state_line(self, n, pr):
        """Read, plan, write; on a refusal for load, read and plan again before the next try (never the old text)."""
        cs = self.cfg['currentState']
        day = datetime.datetime.now(datetime.timezone.utc).strftime('%m-%d')
        line = f'- {day}: #{pr["number"]} merged ({it.one_line(pr["title"])[:160]})'
        for attempt in range(ATTEMPTS):
            issue = self.repo.item(n)
            if not issue or issue['kind'] != 'Issue':
                return
            body = with_state_line(issue['body'], pr['number'], line, cs['heading'], cs['create'])
            if body == issue['body']:
                return
            if attempt == 0:
                self._say(f'#{n}: "Current state" gets {line}')
            if self.dry:
                return
            try:
                self.repo.set_body(n, body)
            except Unclear as e:
                if not e.transient or attempt == ATTEMPTS - 1:
                    raise
                self.repo.gh.sleep(5 * 2 ** attempt)
                continue
            self.writes += 1
            return

    def _wait_for_budget(self, floor):
        """Under `floor` GraphQL points left on the board token: one pause until GitHub's reset (the budget is shared
        with every other tool on that token, so a long backfill must not take all of it). Then it goes on."""
        if not floor or self.dry:
            return
        r = self.board.gh.graphql('query { rateLimit { limit remaining resetAt } }').get('rateLimit') or {}
        left, limit = r.get('remaining'), r.get('limit')
        if isinstance(limit, int) and limit > 0:
            floor = min(floor, limit * 2 // 3)   # a token with a smaller hourly limit still gets work done each hour
        if not isinstance(left, int) or left >= floor:
            return
        try:
            reset = datetime.datetime.strptime(r.get('resetAt') or '', '%Y-%m-%dT%H:%M:%SZ').replace(
                tzinfo=datetime.timezone.utc)
            pause = (reset - datetime.datetime.now(datetime.timezone.utc)).total_seconds() + 30
        except ValueError:
            pause = 3600
        pause = int(min(3600, max(60, pause)))
        self._say(f'backfill: {left} GraphQL points left, under {floor}: waiting {pause}s for the reset')
        self.board.gh.sleep(pause)

    def backfill(self, done_days=0, budget_floor=0):
        """Adds every open issue (and pull request, when they are added) that has no card, and brings every card of
        this repository in step (the closed and merged rules, labels changed while no event ran). With `done_days`,
        also adds the issues closed and pull requests merged in the last that many days, in the done status (where
        that rule is `done`). Reads the whole board and the open lists first; a partial read stops it before any
        write. Writes go in groups of BATCH items, each after a budget check (`budget_floor`)."""
        if not self.board:
            raise Unclear('backfill needs the board token')
        meta = self.board.meta(self.cfg)
        cards = self.board.cards(meta['id'])
        ours = {(c['content']['kind'], c['content']['number']): c for c in cards
                if c['content'] and c['content']['repo'].lower() == self.repo.repo.lower()}
        wanted = self.repo.open_items('issues')
        if self.cfg['pullRequests']['add']:
            wanted += self.repo.open_items('pullRequests', read_links=bool(self.cfg['status']['labelOnly']))
        finished = []
        if done_days:
            since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=done_days)).strftime(
                '%Y-%m-%dT%H:%M:%SZ')
            if self.cfg['issues']['onClose'] == 'done':
                finished += self.repo.finished_items('issues', since)
            if self.cfg['pullRequests']['add'] and self.cfg['pullRequests']['onMerge'] == 'done':
                finished += self.repo.finished_items('pullRequests', since)
            self._say(f'backfill: {len(finished)} items closed or merged since {since} (rule `done`)')
        todo = []
        for item in wanted + finished:
            if (item['kind'], item['number']) not in ours:
                p = plan(self.cfg, item, None, add_closed=True)
                if p[0] or p[1]:
                    todo.append((f'#{item["number"]}', item['id'], None, p))
        for c in ours.values():   # open cards too: labels that changed while no event ran
            if c['archived']:
                continue
            item = c['content']
            p = self._plan(item, c['values'], c['updated'])
            if p[0] or p[1]:
                todo.append((f'#{c["content"]["number"]}', c['content']['id'], (c['id'], c['values'], False, {}), p))
        self._say(f'backfill: {len(cards)} cards read, {len(wanted)} open items, {len(todo)} to change')
        for i in range(0, len(todo), BATCH):
            self._wait_for_budget(budget_floor)
            self._apply(meta, todo[i:i + BATCH])


def from_event(sync, name, payload, repo):
    """The items of one Actions event: issues and issue_comment (the issue; a pull request's comment is skipped),
    workflow_run of a pull_request run in this repository (the pull requests whose head the run had). pull_request and
    pull_request_target are refused."""
    if name in ('issues', 'issue_comment'):
        issue = payload.get('issue') or {}
        if issue.get('pull_request') or not isinstance(issue.get('number'), int):
            return sync._say('not an issue event; nothing to do')
        return sync.issue(issue['number'])
    if name in ('pull_request', 'pull_request_target'):
        raise Unclear(f'{name} is refused for command event: see README.md "Workflows" for the trusted caller')
    if name == 'workflow_run':
        run = payload.get('workflow_run') or {}
        if run.get('event') != 'pull_request':
            return sync._say(f'a {run.get("event")} run, not a pull request run; nothing to do')
        head = run.get('head_repository') or {}
        numbers = sync.repo.pulls_of_head(head.get('full_name'), run.get('head_branch'), run.get('head_sha'))
        if not numbers:
            return sync._say(f'no matching pull request of {repo}; nothing to do')
        for n in sorted(numbers):
            sync.pr(n)
        return None
    return sync._say(f'event {name!r} is not one board-sync reads; nothing to do')


def cli(argv=None, env=None, run=gh_run, out=print, sleep=time.sleep):
    env = os.environ if env is None else env
    a = argparse.ArgumentParser(prog='board_sync.py', description=__doc__.split('\n\n')[0])
    a.add_argument('command', choices=['event', 'issue', 'pr', 'backfill'])
    a.add_argument('number', nargs='?', type=int)
    a.add_argument('--repo', required=True)
    a.add_argument('--config', default='.t3code/issues.json')
    a.add_argument('--dry-run', action='store_true')
    a.add_argument('--done-days', type=int, default=0,
                   help='backfill only: also add the items closed or merged in the last N days, in the done status')
    a.add_argument('--budget-floor', type=int, default=3300,
                   help='backfill only: under this many GraphQL points left, wait for the reset once (0: off)')
    args = a.parse_args(argv)
    if args.command in ('issue', 'pr') and not args.number:
        a.error(f'{args.command} needs the number')
    if args.done_days < 0 or args.budget_floor < 0:
        a.error('--done-days and --budget-floor are 0 or more')
    if args.command != 'backfill' and args.done_days:
        a.error('--done-days is for backfill only')
    if not re.fullmatch(r'[\w.-]+/[\w.-]+', args.repo):
        a.error('--repo must be OWNER/NAME')
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        out(f'::error::board-sync: {e}')
        return 1
    if cfg is None:
        out(f'board-sync: {args.config} has no "board" section; off')
        return 0
    # Unset tokens mean the gh login only in a person's own run. In Actions a stored login on a self-hosted runner
    # must never stand in: an empty repository token is red, an empty or unset board token skips the board.
    actions = env.get('GITHUB_ACTIONS') == 'true'
    if actions and not env.get('GH_TOKEN'):
        out('::error::board-sync: the repository token is empty; refusing to fall back to a stored gh login')
        return 1
    board_token = env.get('BOARD_TOKEN')
    if actions and board_token is None:
        board_token = ''
    board = None
    if board_token is None or board_token:
        board = Board(GitHub(run, board_token, sleep, out), cfg['project']['owner'], cfg['project']['number'])
    else:
        out('::warning::board-sync: the board token is empty (its secret is missing), so the board is not updated; '
            'issues still are. README.md "Token" says which token to make.')
    sync = Sync(cfg, Repo(GitHub(run, env.get('GH_TOKEN'), sleep, out), args.repo), board, args.dry_run, out)
    try:
        if args.command == 'event':
            path = env.get('GITHUB_EVENT_PATH')
            with open(path, encoding='utf-8') as f:
                payload = json.load(f)
            from_event(sync, env.get('GITHUB_EVENT_NAME', ''), payload, args.repo)
        elif args.command == 'issue':
            sync.issue(args.number)
        elif args.command == 'pr':
            sync.pr(args.number)
        else:
            sync.backfill(args.done_days, args.budget_floor)
    except (Unclear, ConfigError) as e:
        out(f'::error::board-sync: {e}')
        return 1
    except (OSError, ValueError, TypeError) as e:
        out(f'::error::board-sync: the event could not be read: {e}')
        return 1
    out(f'board-sync: done, {sync.writes} writes')
    return 0


if __name__ == '__main__':
    sys.exit(cli())
