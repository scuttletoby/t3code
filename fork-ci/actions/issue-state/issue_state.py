#!/usr/bin/env python3
"""issue-state: a pull request says what it does to issues (check), and merging it updates them (merge).

  python3 -I -B issue_state.py check --repo OWNER/NAME --pr N [--config .t3code/issues.json]
  python3 -I -B issue_state.py check --repo OWNER/NAME --body-file FILE|- [--pr N] [--head BRANCH] [--config ..]
                                 [--files-from FILE]
  python3 -I -B issue_state.py merge --repo OWNER/NAME [--config .t3code/issues.json] [--dry-run]

Off unless the config has a `state` section. The texts are in issue_text.py, the rules in README.md next to this file.
With a `machines` section beside it, `check` also wants the body's `## Machines` section (machines.py).
`check` only reads. `merge` takes no pull request: every run looks at all pull requests merged into the default branch
in the last DAYS days and does what is not done yet, so a run that failed, stopped or never started is made up for by
the next one. What is done is written in the issue itself, in the same write as the change: the block's `applied` line,
or the marker of the one comment. Run one at a time (a concurrency group). Text from GitHub is only ever data here:
gh gets its arguments as a list and bodies on stdin, and no pull request code is read. Python standard library and gh.
"""
import argparse, datetime, fnmatch, json, os, re, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import issue_text as it   # noqa: E402
import machines as mc   # noqa: E402
from issue_text import rc   # noqa: E402

DAYS = 7
MAX_ISSUES = 50   # the issues one pull request may name
MAX_RELATED = 5
MAX_FILES = 1000   # the changed files looked up in the open issues
BATCH = 40   # issues per query
OWNER_LABEL = 'status:needs-owner-decision'
BOTS = ['dependabot', 'renovate', 'github-actions']
TRUSTED = {'OWNER', 'MEMBER', 'COLLABORATOR'}
CONFIG_KEYS = {'mode': 'report', 'requireFrom': 1, 'mergedSince': None, 'ownerLabel': OWNER_LABEL, 'exemptBots': BOTS,
               'exemptBranches': []}
HELP = ['## Issues', 'Fixes #N                     (the whole issue is finished)',
        'Part of #N: done S1, S3      (or `Part of #N: nothing finished`)',
        'new: one line                (only for work this found: a new step of the issue in the line above)',
        'No issue: why                (only when it touches none)']


class Gone(rc.Unclear):
    """The issue was deleted or moved while this ran: nothing is left to do for it."""

    def __init__(self):
        super().__init__('gone since it was read')


class ConfigError(Exception):
    pass


def load_config(path):
    """The `state` section with its defaults, or None: this repository does not use the action."""
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise ConfigError(f'{path}: {e}') from e
    section, machines = (raw.get('state'), raw.get('machines')) if isinstance(raw, dict) else (raw, None)
    if machines is not None and (wrong := mc.problem_of(machines) or (section is None and 'machines needs the state section')):
        raise ConfigError(f'{path}: {wrong}')
    if section is None:
        return None
    if not isinstance(section, dict) or set(section) - set(CONFIG_KEYS):
        raise ConfigError(f'{path}: state must be an object with only the keys {", ".join(CONFIG_KEYS)}')
    c = {**CONFIG_KEYS, **section}
    if c['mode'] not in ('report', 'require'):
        raise ConfigError(f'{path}: state.mode must be report or require')
    if type(c['requireFrom']) is not int or not isinstance(c['ownerLabel'], str):
        raise ConfigError(f'{path}: state.requireFrom must be a number and state.ownerLabel a label name')
    if not all(isinstance(c[k], list) and all(isinstance(x, str) for x in c[k]) for k in ('exemptBots', 'exemptBranches')):
        raise ConfigError(f'{path}: state.exemptBots and state.exemptBranches must be lists of names')
    if not isinstance(c['mergedSince'], str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', c['mergedSince']):
        raise ConfigError(f'{path}: state.mergedSince must be the day this was switched on, YYYY-MM-DD (pull requests '
                          'merged before it are left alone, so the first run does not comment on a week of old ones)')
    return {**c, 'machines': machines and {**mc.KEYS, **machines}}


def exempt(pr, config):
    """Why this pull request is neither checked nor applied (its body is not written for this repository), or None."""
    author = pr.get('author') or {}
    if author.get('__typename') == 'Bot' and \
            author.get('login', '').removesuffix('[bot]') in [b.removesuffix('[bot]') for b in config['exemptBots']]:
        return f'by the bot {author["login"]}'
    if any(fnmatch.fnmatchcase(pr['headRefName'], glob) for glob in config['exemptBranches']):
        return f'from the branch {pr["headRefName"]}'
    return None


# --- check -----------------------------------------------------------------------------------------------------------
def judge(number, body, repo, issues, owner_label):
    """(problems, what merging will do) of a pull request body. `issues` holds the named issues that exist."""
    claims, no_issue, closing = it.claims(body, repo)
    problems, effects = [], []
    for n, line in closing.items():
        if n in issues and issues[n]['state'] == 'OPEN' and not (n in claims and claims[n].fixes):
            problems.append(f'GitHub itself may close #{n} for the words {it.quoted(line)}, which are not read here. Reword '
                            f'them, or write `Fixes #{n}` on a line of its own')
    if not claims and not no_issue and not problems:
        problems.append('the body does not say what this does to issues')
    if len(claims) > MAX_ISSUES:
        return [f'the body names {len(claims)} issues; at most {MAX_ISSUES} are read'], []
    for n, c in claims.items():
        issue = issues.get(n)
        if issue is None or n == number:
            problems.append(f'#{n} is no issue of this repository (no such number, a pull request, or moved away)')
            continue
        try:
            block = it.read_block(issue['body'])
        except it.Broken as e:
            problems.append(f'the state block of #{n} cannot be read: {e}. Fix it in the issue')
            continue
        problems += [f'#{n}: {p}' for p in _judge_one(n, c, issue, block, owner_label)]
        if not c.unclear:
            effects.append(f'#{n}: ' + _effect(number, c, issue, block, owner_label))
    return problems, effects


def judge_machines(body, files, unread, config):
    """What the body's `## Machines` section lacks for these changed files; `unread` more were not read, so what they
    are is not known: they count as something a person can use."""
    use = mc.usable(files, config)
    lacks = mc.lacking(body, config) if use or unread else []
    if lacks:
        what = use[0] if use else f'{unread} more files than are read'
        lacks[0] += f' (needed because this changes {what}' + (f' and {len(use) - 1} more)' if len(use) > 1 else ')')
    return [f'Machines: {x}' for x in lacks]


def machines_for(number, config):
    """The `machines` config when it counts for this pull request (None: a new one), else None."""
    c = config['machines']
    return c if c and (number is None or number >= c['from']) else None


def _judge_one(n, c, issue, block, owner_label):
    if c.unclear:
        yield c.unclear
        return
    if c.fixes:
        if owner_label in issue['labels'] and issue['state'] == 'OPEN':
            yield f'it waits for the owner ({owner_label}) and `Fixes` would close it. Write `Part of #{n}`'
        return
    if c.new and issue['state'] == 'CLOSED' and (block is None or issue['stateReason'] in ('NOT_PLANNED', 'DUPLICATE')):
        yield 'it is closed, so `new:` would be lost. Name an open issue for that work'
    if block is None:   # one single step: `done S1` is words, a comment, as `what is done` is
        return
    unknown = [s for s in c.done if s not in block.steps]
    if unknown:
        yield f'it has no step {_steps(unknown)}. Its open steps: {_open(block)}'
    ticked = [s for s in c.done if s in block.steps and block.ticked(s)]
    if ticked:
        yield f'{_steps(ticked)} is ticked already. Its open steps: {_open(block)}'
    if not c.done and not c.nothing:
        yield (f'say which steps this finishes: `Part of #{n}: done S1, S3`, or `Part of #{n}: nothing finished`. Its '
               f'open steps: {_open(block)}')


def _steps(numbers):
    return ', '.join(f'S{n}' for n in sorted(numbers))


def _open(block):
    return '; '.join(f'S{n} {block.text(n)}' for n in block.left()) or 'none'


def _effect(number, c, issue, block, owner_label):
    """What the merge job would do if it merged now (GitHub itself closes an issue for `Fixes`)."""
    p = plan(issue, [({'number': number, 'title': '', 'mergedAt': '9999'}, c)], owner_label)
    after = it.read_block(p.body) if p.body else block
    ticks = [s for s in block.left() if after.ticked(s)] if block else []
    did = [f'ticks {_steps(ticks)}'] if ticks else []
    did += [f'adds the step "{t}"' for t in c.new] if block else []
    did += ['a comment says what was done'] if p.notes and not block else []
    closes = p.state == 'closed' or (c.fixes and issue['state'] == 'OPEN')
    return '; '.join(did + (['closes it'] if closes else ['opens it again'] if p.state == 'open' else [])) or 'nothing'


def related(files, issues, named):
    """Open issues whose text names a changed file by its full path and that the body does not name, most files first:
    [(issue number, title, [paths])]."""
    out = []
    for issue in issues:
        if issue['number'] in named:
            continue
        hits = [f for f in files if f in issue['body'] and re.search(
            rf'(?:(?<![\w./-])|(?<![\w.]\./)(?<=\./)|/blob/[^/\s]+/){re.escape(f)}(?!\.?[\w/-])', issue['body'])]
        if hits:
            out.append((issue['number'], issue['title'], hits))
    return sorted(out, key=lambda r: (-len(r[2]), -r[0]))


# --- merge -----------------------------------------------------------------------------------------------------------
class Plan:
    """What to do with one issue: `body` and `state` go out in one write, `notes` are comments ({pull request: text}),
    `kinds` what each is about: one comment per pull request and kind, however often a run plans it."""

    def __init__(self):
        self.body = self.state = None
        self.notes, self.kinds, self.log = {}, {}, []

    def note(self, pr, kind, text):
        self.notes[pr['number']], self.kinds[pr['number']] = text, kind

    def markers(self):
        return {pr: f'<!-- issue-state: #{pr} {kind} -->' for pr, kind in self.kinds.items()}


def plan(issue, merged, owner_label):
    """The Plan for one issue and the pull requests that name it: [(pull request, Claim)], oldest merge first. Pure,
    and a second call on its own result plans no write. Closes only for a clear `Fixes`, or when a pull request itself
    ticks the last open step; what it cannot tell, it leaves alone and says so."""
    p, block, broken = Plan(), None, None
    try:
        block = it.read_block(issue['body'])
    except it.Broken as e:
        broken = e
        p.log.append(f'the state block cannot be read: {e}')
    clear = []
    for pr, c in merged:
        if pr['mergedAt'] <= issue['createdAt']:   # it named a number that was no issue yet
            p.log.append(f'#{pr["number"]} changes nothing: merged before this issue was created')
            continue
        if block and pr['number'] in block.applied:
            continue
        if c.unclear:
            p.note(pr, 'unclear', f'#{pr["number"]} is merged, but what it says about this issue is not clear, so nothing was '
                                  f'changed here: {c.unclear}. Until then, update this issue by hand.')
        elif broken and (c.done or c.new or not c.nothing):
            p.note(pr, 'broken', f'{_said(c, pr)} The state block of this issue cannot be read, so it was left alone: {broken}. '
                                 f'Once that is fixed, the next run works it in (up to {DAYS} days after the merge).')
        else:
            clear.append((pr, c))
    if broken:
        return p
    if block is None:
        return _plan_plain(p, issue, clear, owner_label)
    touched, added, closer = False, False, None
    for pr, c in clear:
        number = pr['number']
        if c.fixes and reopened(issue, pr):
            p.log.append(f'#{number} changes nothing: reopened after it merged')
            if block.left():
                p.note(pr, 'reopened', f'{_said(c, pr)} This issue was opened again after that, so no step was ticked: tick '
                                       'what is finished by hand.')
            continue
        if not (c.fixes or c.done or c.new):
            if not c.nothing:
                p.note(pr, 'said', f'{_said(c, pr)} It does not say which steps are finished: tick them by hand.')
            continue
        named, then = block.left() if c.fixes else c.done, steps_then(issue, pr)
        unknown = [s for s in named if s not in block.steps]
        late = [s for s in named if s in block.steps and not block.ticked(s) and s not in then]
        ticks = [s for s in named if s in block.steps and not block.ticked(s) and s not in late]
        if unknown or late:
            p.note(pr, 'steps', _said(c, pr)
                   + (f' This issue has no step {_steps(unknown)}: tick the right one by hand, and close the issue by hand '
                      'when it is finished.' if unknown else '')
                   + (f' {_steps(late)} came or changed after the merge and was not ticked: tick it by hand if it is '
                      'finished.' if late else ''))
        for s in ticks:
            block.tick(s, number)
        new = c.new if not block.has_from(number) else []
        for text in new:
            p.log.append(f'#{number} adds S{block.add(text, number)}')
        added = added or bool(new)
        block.mark(number)
        touched = True
        if ticks or new or c.fixes:
            closer = pr if not block.left() and not unknown else None
        p.log.append(f'#{number} worked in ({"the whole issue" if c.fixes else "ticks " + (_steps(ticks) or "no step")})')
    if not touched:
        return p
    p.body = block.body()
    if block.left():
        if added and issue['state'] == 'CLOSED' and issue['stateReason'] not in ('NOT_PLANNED', 'DUPLICATE'):
            p.state = 'open'
    elif closer:
        _close(p, issue, closer, owner_label)
    return p


def reopened(issue, pr):
    return (issue['reopenedAt'] or '') > pr['mergedAt']


def steps_then(issue, pr):
    """The steps the issue had when the pull request merged and that still say the same. Any other step is work the pull
    request cannot have meant, also one this run has just added. An older text GitHub no longer has counts as no step."""
    now = then = it.steps_of(issue['body'])
    if (issue['lastEditedAt'] or '') > pr['mergedAt']:
        then = next((it.steps_of(body) for at, body in issue['edits'] if at <= pr['mergedAt']), {})
    return {s for s in now if then.get(s) == now[s]}


def edits_from(issue, merged):
    """The oldest merge whose issue text plan() needs from the edit history, or None."""
    try:
        block = it.read_block(issue['body'])
    except it.Broken:
        return None
    return min((pr['mergedAt'] for pr, c in merged if block and pr['number'] not in block.applied and not c.unclear
                and (c.fixes or c.done) and pr['mergedAt'] < (issue['lastEditedAt'] or '')), default=None)


def _plan_plain(p, issue, merged, owner_label):
    """An issue without a block is one single step: only `Fixes` finishes it, and GitHub closes it then."""
    for pr, c in merged:
        if c.fixes:
            _close(p, issue, pr, owner_label)
        elif c.done or c.new or not c.nothing:
            p.note(pr, 'said', _said(c, pr))
    return p


def _close(p, issue, pr, owner_label):
    if issue['state'] != 'OPEN':
        return
    if owner_label in issue['labels']:
        p.log.append(f'finished, but left open: {owner_label}')
    elif reopened(issue, pr):
        p.log.append(f'finished, but left open: reopened after #{pr["number"]} merged')
    else:
        p.state = 'closed'


def _said(c, pr):
    """The short comment: what the pull request says it did here, else its title."""
    did = [f'done {_steps(c.done)}'] if c.done else []
    did.append(c.text or it.one_line(pr['title']).rstrip('.'))
    return f'#{pr["number"]} is merged: {", ".join(did)}.' + ''.join(f' Still to do: {t}.' for t in c.new)


def due(prs, config, since, default_branch):
    """The pull requests merged since then that a run looks at, oldest merge first, and [(number, why)] of those left
    out with a reason to tell."""
    out, skipped = [], []
    for pr in prs:
        if pr['baseRefName'] != default_branch or pr['mergedAt'] < since or exempt(pr, config):
            continue
        # A body can be edited after the merge. From someone without write access that text was never read by the
        # person who merged, so only the body as it was merged counts.
        if pr['authorAssociation'] not in TRUSTED and (pr['lastEditedAt'] or '') > pr['mergedAt']:
            skipped.append((pr['number'], 'its body was edited after the merge by someone without write access'))
            continue
        out.append(pr)
    return sorted(out, key=lambda p: (p['mergedAt'], p['number'])), skipped


# --- GitHub ----------------------------------------------------------------------------------------------------------
def gh_run(*args, stdin=None):
    return subprocess.run(['gh', *args], text=True, errors='replace', capture_output=True, input=stdin)


ISSUE = ('__typename ... on Issue { number title body state stateReason createdAt lastEditedAt '
         'repository { nameWithOwner } '
         'labels(first: 50) { nodes { name } } '
         'timelineItems(last: 1, itemTypes: [REOPENED_EVENT]) { nodes { ... on ReopenedEvent { createdAt } } } }')
PR = 'number title body author { __typename login } headRefName'


def issue_fields(numbers):
    return ' '.join(f'i{n}: issueOrPullRequest(number: {n}) {{ {ISSUE} }}' for n in numbers)


def issues_in(found, numbers):
    """GitHub.issues() of one query's answer."""
    out = {}
    for n in numbers:
        x = found.get(f'i{n}')
        if x and x['__typename'] == 'Issue' and x['number'] == n \
                and x['repository']['nameWithOwner'] == found['nameWithOwner']:
            reopened = x['timelineItems']['nodes']
            out[n] = {**{k: x[k] for k in ('number', 'title', 'state', 'stateReason', 'createdAt', 'lastEditedAt')},
                      'body': x['body'] or '',
                      'labels': [lab['name'] for lab in x['labels']['nodes']],
                      'reopenedAt': reopened[0]['createdAt'] if reopened else None}
    return out


class GitHub:
    def __init__(self, run, repo):
        self.run, self.repo = run, repo

    def query(self, fields, **variables):
        """The `repository` object of one GraphQL query. A number that does not exist is null, anything else that
        fails is rc.Unclear."""
        owner, name = self.repo.split('/')
        args = [x for k, v in variables.items() if v is not None for x in ('-f', f'{k}={v}')]
        r = self.run('api', 'graphql', '-f', f'owner={owner}', '-f', f'name={name}', *args, '-f',
                     'query=query($owner: String!, $name: String!' + (', $after: String' if '$after' in fields else '')
                     + ') { repository(owner: $owner, name: $name) { nameWithOwner ' + fields + ' } }')
        try:
            data = json.loads(r.stdout)
            errors, found = data.get('errors') or [], (data.get('data') or {}).get('repository')
        except (ValueError, AttributeError):
            errors, found = [], None
        if not isinstance(found, dict) or any(e.get('type') != 'NOT_FOUND' for e in errors) or (r.returncode and not errors):
            raise rc.Unclear(f'GitHub did not answer: {(r.stderr or "no data").strip()[:200]}')
        return found

    def pages(self, fields, name):
        """The nodes of a connection `name(... after: $after)`, page by page."""
        after = None
        while True:
            found = self.query(fields, after=after)
            for part in name.split('.'):
                found = found[part]
                if found is None:
                    raise Gone
            yield found['nodes']
            if not found['pageInfo']['hasNextPage']:
                return
            after = found['pageInfo']['endCursor']

    def issues(self, numbers):
        """{number: issue} of those that are issues of this repository (not a pull request, not moved, not deleted)."""
        out, numbers = {}, sorted(numbers)
        for i in range(0, len(numbers), BATCH):
            out.update(issues_in(self.query(issue_fields(numbers[i:i + BATCH])), numbers[i:i + BATCH]))
        return out

    def with_edits(self, issue, merged):
        """The issue with `edits`: [(time, the body from then on)], newest first, back to the oldest merge that needs it."""
        since, edits = edits_from(issue, merged), []
        for nodes in self.pages(f'issue(number: {issue["number"]}) {{ userContentEdits(first: 50, after: $after) {{ pageInfo '
                                '{ hasNextPage endCursor } nodes { editedAt diff } } }', 'issue.userContentEdits') if since else ():
            edits += [(e['editedAt'], e['diff'] or '') for e in nodes]
            if nodes and nodes[-1]['editedAt'] <= since:
                break
        return {**issue, 'edits': edits}

    def noted(self, wanted, since):
        """{issue: the pull requests of `wanted` ({issue: {number: marker}}) that already have their comment there}."""
        out, numbers = {}, sorted(wanted)
        items = (f'timelineItems(first: 100, %ssince: "{since}", itemTypes: [ISSUE_COMMENT]) {{ pageInfo {{ hasNextPage '
                 'endCursor } nodes { ... on IssueComment { body authorAssociation author { __typename } } } }')
        for i in range(0, len(numbers), BATCH):
            found = self.query(' '.join(f'i{n}: issue(number: {n}) {{ {items % ""} }}' for n in numbers[i:i + BATCH]))
            for n in numbers[i:i + BATCH]:
                if not found.get(f'i{n}'):
                    continue   # gone since it was read
                first = found[f'i{n}']['timelineItems']
                comments = first['nodes'] if not first['pageInfo']['hasNextPage'] else [
                    c for nodes in self.pages(f'issue(number: {n}) {{ {items % "after: $after, "} }}', 'issue.timelineItems')
                    for c in nodes]
                ours = [c['body'] for c in comments if c['authorAssociation'] in TRUSTED
                        or (c['author'] or {}).get('__typename') == 'Bot']
                out[n] = {pr for pr, marker in wanted[n].items() if any(b.startswith(marker) for b in ours)}
        return out

    def send(self, method, path, data):
        r = self.run('api', '-X', method, f'repos/{self.repo}/{path}', '--input', '-', '--silent', stdin=json.dumps(data))
        if r.returncode:
            raise rc.Unclear(f'{method} {path} failed: {(r.stderr or "").strip()[:200]}')


def check(github, number, config):
    """(status, problems with the issues, problems with the machines, effects, related, what was not looked up)."""
    pr = github.query(f'pullRequest(number: {number}) {{ {PR} state changedFiles }}')['pullRequest']
    if not pr:
        raise rc.Unclear(f'no pull request #{number}')
    why = 'closed' if pr['state'] != 'OPEN' else exempt(pr, config)
    if why:
        return f'not checked ({why})', [], [], [], [], ''
    claims, _, closing = it.claims(pr['body'], github.repo)
    named = list(dict.fromkeys([*claims, *closing]))
    issues = github.issues(named[:MAX_ISSUES]) if named else {}
    problems, effects = judge(number, pr['body'], github.repo, issues, config['ownerLabel'])
    files, lacks, machines = None, [], machines_for(number, config)
    if machines:   # decides the result, so a list that cannot be read is could-not-read
        files = changed_files(github, number)
        lacks = judge_machines(pr['body'], files, max(0, pr['changedFiles'] - len(files)), machines)
    try:
        near, unread = nearby(github, changed_files(github, number) if files is None else files, pr['changedFiles'], named)
    except Exception as e:   # noqa: BLE001 - this list only warns, so it never changes the result
        near, unread = [], f'the open issues were not searched for the changed files: {e}'
    return ('lacking' if problems or lacks else 'ok'), problems, lacks, effects, near, unread


def check_body(github, body, number, head, config, files=None):
    """check() of a body that is not on GitHub yet: agent-guards' issues-named-guard runs it before `gh pr create|edit`
    (#2484). One query at most, for the named issues and pull request `number` (None: a new one from the branch
    `head`, which changes `files`; None: not known, so its machines are left to CI). The open issues are not searched
    for the changed files: that part only warns."""
    claims, _, closing = it.claims(body, github.repo)
    named = [] if len(claims) > MAX_ISSUES else list(dict.fromkeys([*claims, *closing]))[:MAX_ISSUES]
    if len(named) > BATCH:
        raise rc.Unclear(f'the body names {len(named)} issues, more than one query reads ({BATCH})')
    machines = machines_for(number, config)
    more = ' changedFiles files(first: 100) { nodes { path } }' if machines else ''
    fields = ([f'pullRequest(number: {number}) {{ {PR} state{more} }}'] if number else []) + ([issue_fields(named)] if named else [])
    found = github.query(' '.join(fields)) if fields else {}
    pr = found.get('pullRequest') if number else {'author': None, 'headRefName': head or '', 'state': 'OPEN'}
    if not pr:
        raise rc.Unclear(f'no pull request #{number}')
    why = 'closed' if pr['state'] != 'OPEN' else exempt(pr, config)
    if why:
        return f'not checked ({why})', [], [], [], [], ''
    problems, effects = judge(number or 0, body, github.repo, issues_in(found, named), config['ownerLabel'])
    lacks, unread = [], ''
    if machines:
        if number:
            files = [f['path'] for f in pr['files']['nodes']]
            files = None if pr['changedFiles'] > len(files) and not mc.usable(files, machines) else files
        if files is None:
            unread = 'the changed files are not known here, so the Machines section was not checked'
        else:
            lacks = judge_machines(body, files, 0, machines)
    return ('lacking' if problems or lacks else 'ok'), problems, lacks, effects, [], unread


def changed_files(github, number):
    """The paths a pull request changes, MAX_FILES or a few more at most."""
    files = []
    for nodes in github.pages(f'pullRequest(number: {number}) {{ files(first: 100, after: $after) {{ pageInfo '
                              '{ hasNextPage endCursor } nodes { path } } }', 'pullRequest.files'):
        files += [f['path'] for f in nodes]
        if len(files) >= MAX_FILES:
            break
    return files


def nearby(github, files, changed, named):
    opened = [i for nodes in github.pages('issues(states: OPEN, first: 100, after: $after) { pageInfo { hasNextPage '
                                          'endCursor } nodes { number title body } }', 'issues') for i in nodes]
    left = max(0, changed - len(files))
    return related(files, opened, named), f'{left} more changed files were not looked up in the open issues' if left else ''


def merge(github, config, now, dry, out):
    """Works every due pull request into its issues; one issue's failure does not stop the others. Returns the number
    of failures."""
    prs, default, failed = [], github.query('defaultBranchRef { name }')['defaultBranchRef']['name'], 0
    since = max((now - datetime.timedelta(days=DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                f'{config["mergedSince"]}T00:00:00Z')
    fields = (f'pullRequests(states: MERGED, first: 100, after: $after, orderBy: {{ field: UPDATED_AT, direction: DESC }}) '
              f'{{ pageInfo {{ hasNextPage endCursor }} nodes {{ {PR} mergedAt updatedAt lastEditedAt baseRefName '
              'authorAssociation } }')
    for nodes in github.pages(fields, 'pullRequests'):
        prs += nodes
        if nodes and nodes[-1]['updatedAt'] < since:   # merged before it was last updated
            break
    prs, skipped = due(list({p['number']: p for p in prs}.values()), config, since, default)
    for number, why in skipped:
        out(f'::warning::issue-state: #{number} was not worked into its issues: {why}')
    merged = {}
    for pr in prs:
        try:
            claims = it.claims(pr['body'], github.repo)[0]
        except Exception as e:   # noqa: BLE001 - as below, for a pull request's body
            failed += 1
            out(f'::error::issue-state: the body of #{pr["number"]}: unexpected {type(e).__name__}: {rc.escape(e)}')
            continue
        for n, claim in list(claims.items())[:MAX_ISSUES]:
            merged.setdefault(n, []).append((pr, claim))
    issues = github.issues(merged) if merged else {}
    for n in sorted(set(merged) - set(issues)):
        out(f'#{n}: no issue of this repository (a pull request, moved or gone), named by '
            + ', '.join(f'#{pr["number"]}' for pr, _ in merged[n]))
    plans = {}
    for n, issue in issues.items():
        try:
            plans[n] = plan(github.with_edits(issue, merged[n]), merged[n], config['ownerLabel'])
        except Exception as e:   # noqa: BLE001 - a body nobody thought of must not stop the other issues
            failed += 1
            out(f'::error::issue-state: #{n}: unexpected {type(e).__name__}: {rc.escape(e)}')
    wanted = {n: p.markers() for n, p in plans.items() if p.notes}
    noted = github.noted(wanted, since) if wanted else {}
    for n, p in plans.items():
        for line in p.log:
            out(f'#{n}: {rc.escape(line)}')
        try:
            _do(github, n, p, merged[n], noted.get(n), config, dry, out)
        except Gone as e:
            out(f'::notice::issue-state: #{n}: {e}, skipped')
        except rc.Unclear as e:
            failed += 1
            out(f'::error::issue-state: #{n}: {rc.escape(e)}')
    out(f'issue-state: {len(prs)} merged pull requests, {len(issues)} issues, {failed} failed')
    return failed


def _do(github, n, p, merged, noted, config, dry, out):
    if p.notes and noted is None:
        raise Gone
    # The comment goes first: after the write, the `applied` line says this pull request is done here.
    for pr in [pr for pr in p.notes if pr not in noted]:
        out(f'#{n}: {"would comment" if dry else "comments"} on #{pr}')
        if not dry:
            github.send('POST', f'issues/{n}/comments', {'body': f'{p.markers()[pr]}\n{p.notes[pr]}'})
    if p.body is None and p.state is None:
        return
    # Read again right before the write: a body somebody edited since is planned afresh, never overwritten.
    issue = github.issues([n]).get(n)
    if issue is None:
        raise Gone
    now = plan(github.with_edits(issue, merged), merged, config['ownerLabel'])
    if set(now.kinds.items()) - set(p.kinds.items()):
        raise rc.Unclear('its state block was changed while this ran; the next run works it in')
    data = {k: v for k, v in (('body', now.body), ('state', now.state)) if v is not None}
    if now.state == 'closed':
        data['state_reason'] = 'completed'
    if data:
        out(f'#{n}: {"would write" if dry else "writes"} {" and ".join(k for k in data if k != "state_reason")}'
            + (f' ({now.state})' if now.state else ''))
        if not dry:
            github.send('PATCH', f'issues/{n}', data)


# --- command line ----------------------------------------------------------------------------------------------------
def cli(argv=None, env=None, gh=None, out=print, now=None):
    env = os.environ if env is None else env
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('command', choices=('check', 'merge'))
    p.add_argument('--repo', required=True)
    p.add_argument('--pr', type=int)
    p.add_argument('--config', default='.t3code/issues.json')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--body-file', help='check only: this body instead of the pull request\'s on GitHub (- is stdin)')
    p.add_argument('--head', help='with --body-file and no --pr: the branch of the new pull request')
    p.add_argument('--files-from', help='with --body-file and no --pr: a file with the paths it changes (`git diff -z`)')
    a = p.parse_args(argv)
    if not rc.REPOSITORY.match(a.repo) or (a.command == 'check' and not a.pr and a.body_file is None):
        p.error('--repo must be owner/name, and check needs --pr or --body-file')
    body = files = None
    if a.command == 'check' and a.body_file is not None:
        try:
            with (open(0, encoding='utf-8', closefd=False) if a.body_file == '-' else
                  open(a.body_file, encoding='utf-8')) as f:
                body = f.read()
            if a.files_from:
                with open(a.files_from, encoding='utf-8', errors='replace') as f:
                    files = [x for x in f.read().split('\0') if x]
        except (OSError, ValueError) as e:
            p.error(f'--body-file, --files-from: {e}')
    try:
        config = load_config(a.config)
    except ConfigError as e:
        out(f'::error::issue-state: {rc.escape(e)}')
        return 1
    if config is None:
        out(f'issue-state: off ({a.config} has no state section)')
        return 0
    github = GitHub(gh or gh_run, a.repo)
    if a.command == 'merge':
        try:
            return 1 if merge(github, config, now or datetime.datetime.now(datetime.timezone.utc), a.dry_run, out) else 0
        except rc.Unclear as e:
            out(f'::error::issue-state: {rc.escape(e)}; the next run makes up for this one')
            return 1
    # a new pull request (no --pr) gets a number past every one so far
    strict = config['mode'] == 'require' and (a.pr or config['requireFrom']) >= config['requireFrom']
    level, which = ('error' if strict else 'warning'), f'#{a.pr}' if a.pr else 'the new pull request'
    try:
        status, problems, lacks, effects, near, unread = (check(github, a.pr, config) if body is None else
                                                          check_body(github, body, a.pr, a.head, config, files))
    except Exception as e:   # noqa: BLE001 - an unforeseen error is a "could not read", never a quiet pass
        why = str(e) if isinstance(e, rc.Unclear) else f'unexpected {type(e).__name__}: {e}'
        status, problems, lacks, effects, near, unread = 'could-not-read', [why], [], [], [], ''
    lines = [f'### issue-state: {which} {status}', '']
    for problem in problems + lacks:
        out(f'::{level}::issue-state: {rc.escape(problem)}')
        lines.append(f'- {problem}')
    if status == 'lacking' and problems:
        out('issue-state: the body needs an Issues part, one line per issue:\n' + '\n'.join(f'  {h}' for h in HELP))
        lines += ['', 'The body needs an Issues part, one line per issue:', '', '```', *HELP, '```']
    if lacks:
        want = mc.help_of(config['machines'])
        out('issue-state: a change people can use needs a Machines part, one line per kind of machine:\n'
            + '\n'.join(f'  {h}' for h in want))
        lines += ['', 'A change people can use needs a Machines part, one line per kind of machine:', '', '```', *want, '```']
    for effect in effects:
        out(f'issue-state: merging does this to {rc.escape(effect)}')
        lines.append(f'- Merging does this to {effect}')
    if near:
        shown = [f'#{n} {title} ({", ".join(files[:2])})' for n, title, files in near[:MAX_RELATED]]
        more = f' and {len(near) - MAX_RELATED} more' if len(near) > MAX_RELATED else ''
        out('::warning::issue-state: these open issues name a file this changes. Is their text still true? '
            + rc.escape('; '.join(shown)) + more)
        lines += ['', 'Open issues that name a file this changes (is their text still true?):', *(f'- {s}' for s in shown)]
    if unread:
        out(f'::notice::issue-state: {rc.escape(unread)}')
    out(f'issue-state: {which} {status}')
    rc.append(env.get('GITHUB_STEP_SUMMARY'), '\n'.join(lines) + '\n')
    rc.append(env.get('GITHUB_OUTPUT'), f'status={status.split(" (")[0].replace(" ", "-")}\n')
    return 1 if strict and (problems or lacks) else 0


if __name__ == '__main__':
    sys.exit(cli())
