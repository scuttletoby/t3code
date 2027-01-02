"""owner-questions: lists a repository's open owner questions and, in label mode, keeps the rule's label on exactly
the ones still waiting.

An issue asks by label or title. Only an explicit resolution from a decider settles it after a person last
asked. See packages/contracts/src/forkOwnerQuestions.ts and the shared examples in rule-cases.json.
Each waiting question is also checked against the owner-question template (docs/fork/owner-questions.md;
template-cases.json holds its cases): the step reports the parts a question lacks and never fails or writes for it.
The project's config file (default `.t3code/issues.json`, optional) may name the repositories (`repositories`) and
rename the rule (`ownerQuestions`). GitHub only, through `gh api` with GH_TOKEN. Python standard library only.
Usage: README.md next to this file.
"""
import argparse, datetime, json, os, re, subprocess, sys, urllib.parse

DEFAULT_RULE = {
    'label': 'status:needs-owner-decision',
    'titlePrefixes': ['Owner question'],
    'topicQuestionTitles': True,
    'decisionPrefix': 'Owner decision',
}
# A topic of a few words, then ` Q<n>:` (the same bound as the TypeScript rule).
TOPIC_QUESTION = re.compile(r'^[^\s:][^:\n]{0,80} Q[0-9]{1,3}:')   # ASCII digits, as the page's \d
NOT_FOUND = re.compile(r'\(HTTP 404\)')   # how `gh api` ends its message for a 404
# The day a decision may carry after its prefix (`Owner decision 2026-11-14: ...`).
DECISION_DATE = re.compile(r'^ [0-9]{4}-[0-9]{2}-[0-9]{2}')   # ASCII digits, as the page's \d
REPOSITORY = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
MODES = ('list', 'label')
TEMPLATE_MODES = ('report', 'off')
# The owner-question template's parts, in the order a report names the missing ones (docs/fork/owner-questions.md).
TEMPLATE_PARTS = ('recommendation', 'recommendation first', 'options', 'option costs', 'if no answer', 'not checked',
                  'quick yes')
# A part starts at a line that is its label and a colon (bold and a heading allowed: `**Options:**`, `## If no answer:
# x`), or a heading that is only the label (`## Options`). The web page reads the Recommendation line the same way.
_PART = re.compile(r'^ {0,3}(?P<head>#{1,6}[ \t]+)?(?:\*\*|__)?(?P<name>Question|Recommendation|Options|If no answer|'
                   r'Not checked|Quick yes)'
                   r'(?:\*\*|__)?[ \t]*(?P<colon>:)?(?:\*\*|__)?[ \t]*(?P<rest>.*)$', re.IGNORECASE)
_HEADING = re.compile(r'^ {0,3}#{1,6}(?:[ \t]|$)')
_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})')
_ITEM = re.compile(r'^( *)(?:[-*+]|[0-9]{1,3}[.)])[ \t]+\S')
_ITEM_TEXT = re.compile(r'^( *(?:[-*+]|[0-9]{1,3}[.)]))( +)\S')
_COST = re.compile(r'\bcosts?\b', re.IGNORECASE)
# `Quick yes: yes` puts the question in the page's "Quick yes" group; a copied `yes or no` says nothing.
_YES = re.compile(r'yes\b(?!\s*(?:/|or\b))', re.IGNORECASE)
# Who may decide: GitHub's author_association of the repository's owner, its organisation's members and its
# collaborators. Anyone else can comment on a public repository; their "Owner decision:" answers nothing.
DECIDERS = ('OWNER', 'MEMBER', 'COLLABORATOR')


class ConfigError(Exception):
    pass


def _starts_with_word(text, prefix):
    if text[:len(prefix)].lower() != prefix.lower():
        return False
    # `Owner question:` asks; `Owner questions are...` does not.
    after = text[len(prefix):len(prefix) + 1]
    return not (after.isalpha() or after.isdigit() or after.isnumeric())


def is_owner_question(title, labels, rule):
    label = rule['label'].lower()
    if any(name.lower() == label for name in labels):
        return True
    title = title.strip()
    if any(_starts_with_word(title, prefix) for prefix in rule['titlePrefixes']):
        return True
    return bool(rule['topicQuestionTitles'] and TOPIC_QUESTION.match(title))


def _drop_bold(text):
    return text[2:] if text.startswith('**') or text.startswith('__') else text


def resolution(body, rule):
    """Only explicit records settle a row. A pause must say when to ask again."""
    text = _drop_bold(body.lstrip())
    if re.match(r'waiting list: no open question[.\s]*$', text, re.I):
        return 'no open question'
    if re.match(r'waiting list: no open question\.\s+orchestrator decision:\s*\w', text, re.I):
        return 'technical choice recorded by the orchestrator'
    prefix = rule['decisionPrefix']
    if text[:len(prefix)].lower() != prefix.lower():
        return None
    rest = _drop_bold(DECISION_DATE.sub('', _drop_bold(text[len(prefix):]), count=1))
    answer = re.match(r'(?: \([^)\n]+\))?:(?:\*\*|__)?\s*(.+)', rest, re.S)
    if not answer:
        return None
    value = answer[1].strip().strip('*_').strip()
    # A follow-up question or a URL in the explanation does not retract the decision.
    first = re.split(r'[.!](?=\s|$)|[\r\n]', value, maxsplit=1)[0]
    question = '?' in first and not re.match(r'(?:yes|no)\s*,\s+', first, re.I)
    if not re.search(r'\w', value) or question or re.match(
            r'(?:pending|undecided|unknown|not (?:yet|decided|sure)|no decision|needed|tbd)\b', value, re.I):
        return None
    if re.match(r'(?:later|parked)\b', value, re.I):
        if not re.search(r'\b(?:when|after|until|on|ask again:)\s+#?\w', value, re.I):
            return None
        return 'parked by the owner (see the return event in the linked comment)'
    return 'owner answer recorded'


def is_owner_decision(body, rule):
    return resolution(body, rule) is not None


def is_owner_decision_comment(comment, rule):
    """True when the comment (`body`, `authorAssociation`) answers: the decision's words, from a decider. A source that
    does not say who wrote it (no `authorAssociation` key: T3's page on a tracker other than GitHub) is read by its
    words alone; this action always reads the association, and a missing one (null) decides nothing."""
    if 'authorAssociation' in comment and comment['authorAssociation'] not in DECIDERS:
        return False
    return is_owner_decision(comment.get('body') or '', rule)


def _time(text, unknown):
    # GitHub writes `...Z`, which fromisoformat reads only from Python 3.11 on; a time with no zone is UTC.
    try:
        t = datetime.datetime.fromisoformat(re.sub(r'Z$', '+00:00', text))
    except (TypeError, ValueError):
        return unknown
    return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).timestamp()


def is_answered(labelled, comments, label_events, rule):
    """True when a decision answers the question as it is asked now. A label a person put back after the last decision
    asks again (a re-asked question waits for a newer decision); a label a bot put on (`byBot`) does not. An unlabelled
    question is answered by any decision. A time that cannot be read fails toward waiting: a decision's counts as the
    oldest, an asking's as the newest."""
    decided = [_time(c.get('createdAt'), float('-inf')) for c in comments if is_owner_decision_comment(c, rule)]
    if not decided:
        return False
    if not labelled:
        return True
    label = rule['label'].lower()
    asked = [_time(e.get('createdAt'), float('inf')) for e in label_events
             if not e['byBot'] and (e.get('label') or '').lower() == label]
    return not asked or max(decided) > max(asked)


def load_config(path, default_repo):
    """The repositories and the rule: the file's, or this repository and the defaults when it is absent."""
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return [default_repo], dict(DEFAULT_RULE)
    except (OSError, ValueError) as e:
        raise ConfigError(f'{path} could not be read: {e}') from None
    if not isinstance(raw, dict):
        raise ConfigError(f'{path}: the file must hold one JSON object')
    repos = raw.get('repositories', [default_repo])
    if not isinstance(repos, list) or not all(isinstance(r, str) and REPOSITORY.match(r) for r in repos):
        raise ConfigError(f'{path}: repositories must be a list of owner/repo names')
    if not repos:
        raise ConfigError(f'{path}: repositories is empty: name at least one owner/repo, or leave the key out to read'
                          ' the running repository')
    rule = dict(DEFAULT_RULE)
    override = raw.get('ownerQuestions', {})
    if not isinstance(override, dict):
        raise ConfigError(f'{path}: ownerQuestions must be an object')
    for key, value in override.items():
        if key not in DEFAULT_RULE:
            raise ConfigError(f'{path}: ownerQuestions.{key} is not a rule key ({", ".join(DEFAULT_RULE)})')
        ok = (isinstance(value, bool) if key == 'topicQuestionTitles'
              else isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)
              if key == 'titlePrefixes' else isinstance(value, str) and value.strip() != '')
        if not ok:
            raise ConfigError(f'{path}: ownerQuestions.{key} has the wrong type')
        rule[key] = value
    return list(dict.fromkeys(repos)), rule


def gh_run(*args, input=None):
    return subprocess.run(['gh', *args], input=input, text=True, capture_output=True)


def _pages(gh, path):
    r = gh('api', '--paginate', path, '--slurp')
    if r.returncode:
        raise RuntimeError(f'gh api {path} failed')
    pages = json.loads(r.stdout)
    if not pages or not all(isinstance(page, list) for page in pages):
        raise RuntimeError(f'incomplete pages for {path}')
    if len(pages[-1]) == 100:
        # Even with no Link header, a full last page may be the first part of the history.
        more = gh('api', f'{path}&page={len(pages) + 1}')
        if more.returncode or json.loads(more.stdout) != []:
            raise RuntimeError(f'incomplete pages for {path}')
    return [row for page in pages for row in page]


def _comments(gh, path, issue):
    if issue['comments'] == 0:
        return []
    rows = _pages(gh, path + '/comments?per_page=100')
    if len({c['id'] for c in rows}) != issue['comments'] or len(rows) != issue['comments']:
        raise RuntimeError(f'incomplete comments for {path}')
    return [{'body': c['body'], 'authorAssociation': c.get('author_association'), 'createdAt': c['created_at'],
             'id': c['id']} for c in rows]


def _events(gh, path, rule):
    events = [e for e in _pages(gh, path + '/events?per_page=100')
              if e['event'] in ('labeled', 'unlabeled') and e['label']['name'].lower() == rule['label'].lower()]
    if not events or events[-1]['event'] != 'labeled':
        raise RuntimeError(f'incomplete label history for {path}')
    if any(not e.get('actor') for e in events if e['event'] == 'labeled'):
        raise RuntimeError('missing label actor')
    labels = [{'label': e['label']['name'], 'createdAt': e['created_at'],
               'byBot': e['actor']['type'] == 'Bot'}
              for e in events if e['event'] == 'labeled']
    return labels, events[-1]['id']


def _width(line):
    """How far a line is indented, a tab taken to the next multiple of 4 (as Markdown does)."""
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(' '))


def _item_column(line):
    """The column a list item's text starts at (where its own paragraphs and sub-items are indented to), or None."""
    m = _ITEM_TEXT.match(line.expandtabs(4))
    return m.end(1) + min(len(m.group(2)), 4) if m else None


def _template_sections(body):
    """{part: [its lines]} and the order the parts first appear in. Text in a code block (fenced, or indented 4 spaces
    or a tab past the list item it is in, after a blank line or a heading) is not read; a heading that is no part
    ends the part before it."""
    sections, order, current, fence = {}, [], None, None
    code, columns, after_break = None, [], True   # columns: the text column of each list item the line may be in
    for line in (body or '').replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        f = _FENCE.match(line)
        if fence is not None:
            if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence):
                fence, after_break = None, True
            continue
        blank, width = not line.strip(), _width(line)
        if code is not None:
            if blank or width >= code:
                continue
            code = None
        if not blank and after_break:
            while columns and columns[-1] > width:
                columns.pop()   # a line after a blank one is in the items it is indented to, no deeper
            if width >= (columns[-1] if columns else 0) + 4:
                code = (columns[-1] if columns else 0) + 4
                continue
        after_break = blank
        if f:
            fence, current, columns = f.group(1), None, []
            continue
        m = _PART.match(line)
        if m and (m.group('colon') or (m.group('head') and not m.group('rest').strip())):
            current, columns = m.group('name').lower(), []
            if current not in sections:
                sections[current], order = [], order + [current]
            sections[current].append(m.group('rest').rstrip('*_ \t'))
            after_break = bool(m.group('head'))
            continue
        if _HEADING.match(line):
            current, columns, after_break = None, [], True
            continue
        column = _item_column(line)
        if column is not None:
            while columns and columns[-1] > width:
                columns.pop()
            columns.append(column)
        if current:
            sections[current].append(line)
    return sections, order


def _options(lines):
    """The options of an Options part: its list items at the first item's depth, each with the lines below it. The
    list ends at a blank line followed by text indented less than an option's text (a paragraph after the list)."""
    items, depth, column, after_blank = [], None, None, False
    for line in lines[1:]:   # the label's own line is no item
        blank = not line.strip()
        m = _ITEM.match(line.expandtabs(4))
        if m and (depth is None or len(m.group(1)) <= depth):
            depth = len(m.group(1)) if depth is None else depth
            column = _item_column(line)
            items.append(line)
        elif items and not blank:
            if after_blank and _width(line) < column:
                break
            items[-1] += '\n' + line
        after_blank = blank
    return items


def _first_text(lines):
    return next((re.sub(r'^[-*+][ \t]+', '', line.strip()) for line in lines if line.strip()), '')


def quick_yes(body):
    """True when the question says `Quick yes: yes` and has a recommendation to say yes to (the page's rule too)."""
    sections, _ = _template_sections(body)
    return bool(_first_text(sections.get('recommendation', [])) and _YES.match(_first_text(sections.get('quick yes', []))))


def template_gaps(body):
    """The owner-question template's parts this body lacks, in TEMPLATE_PARTS order ([] when it follows it): a
    Recommendation before the Options, at least two options as a list each naming its cost, what happens If no
    answer, and what was Not checked."""
    sections, order = _template_sections(body)
    has = lambda name: name in sections and any(line.strip() for line in sections[name])   # noqa: E731
    gaps = [] if has('recommendation') else ['recommendation']
    if 'recommendation' in sections and 'options' in sections and order.index('options') < order.index('recommendation'):
        gaps.append('recommendation first')
    options = _options(sections.get('options', []))
    if len(options) < 2:
        gaps.append('options')
    elif not all(_COST.search(o) for o in options):
        gaps.append('option costs')
    gaps += [name for name in ('if no answer', 'not checked') if not has(name)]
    # Optional: left out, the question needs the owner's thought. Written, it must say yes or no.
    quick = _first_text(sections.get('quick yes', []))
    if 'quick yes' in sections and not (_YES.match(quick) or re.match(r'no\b', quick, re.I)):
        gaps.append('quick yes')
    return gaps


def _inspect(gh, repo, issue, rule):
    number = issue['number']
    path = f'repos/{repo}/issues/{number}'
    labelled = any(entry['name'].lower() == rule['label'].lower() for entry in issue['labels'])
    if issue['state'] not in ('open', 'closed'):
        raise RuntimeError(f'unknown issue state for {path}')
    closed = issue['state'] == 'closed'
    comments = _comments(gh, path, issue)
    decisions = [c for c in comments if is_owner_decision_comment(c, rule)]
    answer = decisions[-1] if decisions else None
    events, epoch = [], None
    if labelled and (closed or answer):
        events, epoch = _events(gh, path, rule)
    answered = closed or (answer is not None and _time(answer['createdAt'], None) is not None
                          and is_answered(labelled, decisions, events, rule))
    note = None
    if not closed and answered and labelled:
        reason = f"{resolution(answer['body'], rule)} ([record](#issuecomment-{answer['id']}))"
        note = (f"Off the waiting list — {reason}. To undo, restore `{rule['label']}`.\n\n"
                f"<!-- waiting-list:{epoch} -->")
    return {'repo': repo, 'number': number, 'title': issue['title'], 'url': issue['html_url'],
            'labelled': labelled, 'answered': answered, 'body': issue.get('body'), 'comments': comments,
            'closed': closed, 'epoch': epoch, 'note': note}


def _issues(gh, repo, rule):
    """Complete the listings before writing anything, even when several repositories share the run."""
    path = f'repos/{repo}/issues?state='
    issues = _pages(gh, path + 'open&per_page=100')
    issues += _pages(gh, path + 'closed&labels=' + urllib.parse.quote(rule['label'], safe='') + '&per_page=100')
    return [(repo, i) for i in issues if 'pull_request' not in i]


def _still_settled(gh, question, rule):
    """Verify immediately before deletion. A new question, reopen or re-applied label wins."""
    repo, number = question['repo'], question['number']
    path = f'repos/{repo}/issues/{number}'
    r = gh('api', path)
    if r.returncode:
        raise RuntimeError(f'could not verify {path}')
    current = _inspect(gh, repo, json.loads(r.stdout), rule)
    if question['closed']:
        return current['closed'] and current['labelled'] and current['epoch'] == question['epoch']
    before = question['comments']
    after = current['comments']
    return (current['note'] == question['note'] and current['body'] == question['body']
            and current['title'] == question['title'] and any(c['body'] == current['note'] for c in after)
            and [c for c in after if c['body'] != current['note']] == [c for c in before if c['body'] != current['note']])


def flags(q):
    text = q['title'] + '\n' + (q['body'] or '')
    if not re.search(r'\w[^?\n]{1,240}\?', text):
        yield 'missing clear question'
    if 'recommendation' in q['gaps']:
        yield 'missing recommendation'
    if re.search(r'\breversible technical (?:choice|decision)\b|technical choice that can be undone', text, re.I):
        yield 'orchestrator to decide and record the reversible technical choice'
    notes = text + '\n' + '\n'.join(c['body'] for c in q['comments'] if c['authorAssociation'] in DECIDERS)
    if re.search(r'\b(?:approved|decided|owner (?:answered|decision)|parked|later)\b', notes, re.I):
        yield 'check again for a decision, chat answer or return event'
    steps = re.findall(r'^[-*] \[ \] (.+)', text, re.M)
    if steps and all(re.search(r'#\d+', step) for step in steps):
        yield 'check again for questions tracked separately'


def relabel(gh, question, rule):
    """label mode: the label on a waiting question, off an answered one. Returns what it did, or None."""
    repo, number = question['repo'], question['number']
    if not question['answered'] and not question['labelled']:
        r = gh('api', '-X', 'POST', f'repos/{repo}/issues/{number}/labels', '--input', '-',
               input=json.dumps({'labels': [rule['label']]}))
        action = 'labelled'
    elif question['answered'] and question['labelled']:
        note = question['note']
        if note is not None and not any(c['body'] == note for c in question['comments']):
            result = gh('api', '-X', 'POST', f'repos/{repo}/issues/{number}/comments', '--input', '-',
                        input=json.dumps({'body': note}))
            if result.returncode:
                raise RuntimeError(f'could not record the reason on {repo}#{number}')
        if not _still_settled(gh, question, rule):
            raise RuntimeError(f'{repo}#{number} changed during cleanup, leaving its label alone')
        r = gh('api', '-X', 'DELETE', f'repos/{repo}/issues/{number}/labels/{urllib.parse.quote(rule["label"], safe="")}')
        action = 'unlabelled'
    else:
        return None
    if r.returncode and action == 'unlabelled' and NOT_FOUND.search(r.stderr or ''):
        return None   # someone took the label off between the read and this write: it is off, as wanted
    if r.returncode:
        raise RuntimeError(f'could not change the label on {repo}#{number}')
    return action


def escape(text):
    """One log or summary line: nothing in an issue title can start a workflow command or break the table."""
    return str(text).replace('%', '%25').replace('\r', ' ').replace('\n', ' ').replace('|', '\\|')


def summary(waiting, changes, rule, mode, gaps=None):
    """`gaps` ({(repo, number): missing parts}) adds the Template column; None (template off) leaves it out."""
    lines = [f'### Owner questions waiting: {len(waiting)}', '']
    if waiting and gaps is None:
        lines += ['| Issue | Title |', '| --- | --- |']
        lines += [f'| [{q["repo"]}#{q["number"]}]({q["url"]}) | {escape(q["title"])} |' for q in waiting]
    elif waiting:
        lines += ['| Issue | Title | Template |', '| --- | --- | --- |']
        for q in waiting:
            missing = gaps[(q['repo'], q['number'])]
            lines.append(f'| [{q["repo"]}#{q["number"]}]({q["url"]}) | {escape(q["title"])} | '
                         + ('lacks: ' + ', '.join(missing) if missing else 'ok') + ' |')
    else:
        lines.append('None.')
    if mode == 'label':
        lines += ['', f'Label `{rule["label"]}`: ' + (', '.join(f'{what} {q["repo"]}#{q["number"]}'
                                                       for q, what in changes) or 'no change') + '.']
    lines += [f'- {q["repo"]}#{q["number"]} — {flag}' for q in waiting for flag in q['flags']]
    return '\n'.join(lines) + '\n'


def append(path, text):
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(text)


def cli(argv=None, env=None, gh=None, out=print):
    env, gh = os.environ if env is None else env, gh or gh_run
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--config', default='.t3code/issues.json')
    p.add_argument('--repo', required=True, help='this repository, owner/name (used when the config names none)')
    p.add_argument('--mode', choices=MODES, default='list')
    p.add_argument('--template', choices=TEMPLATE_MODES, default='report',
                   help='report: name the template parts each waiting question lacks; off: do not check')
    a = p.parse_args(argv)
    try:
        repos, rule = load_config(a.config, a.repo)
        issues = [item for repo in repos for item in _issues(gh, repo, rule)]
    except (ConfigError, RuntimeError, KeyError, TypeError, ValueError) as e:
        out(f'::error::owner-questions: {escape(e)}')
        return 1
    waiting, changes, skipped = [], [], []
    for repo, issue in issues:
        try:
            if not is_owner_question(issue['title'], [e['name'] for e in issue['labels']], rule):
                continue
            q = _inspect(gh, repo, issue, rule)
            if not q['answered']:
                q['gaps'] = template_gaps(q['body'])
                q['flags'] = list(flags(q))
            if a.mode == 'label':
                what = relabel(gh, q, rule)
                if what is not None:
                    changes.append((q, what))
            elif q['answered'] and q['labelled']:
                reason = 'issue closed' if q['closed'] else q['note'].split('. To undo')[0]
                out(f'would remove: {repo}#{q["number"]} {reason}')
            if not q['answered']:
                waiting.append(q)
        except (RuntimeError, KeyError, TypeError, ValueError, AttributeError) as e:
            # Only our fixed diagnostics may leave the issue. Never log response bodies or stderr.
            number = issue.get('number') if isinstance(issue, dict) else None
            reason = str(e) if isinstance(e, RuntimeError) else 'incomplete or invalid issue data'
            message = f'skipped: {repo}#{number if isinstance(number, int) else "?"} — {reason}'
            skipped.append(message)
            out(f'::error::owner-questions: {escape(message)}')
    # Only the part names (fixed words) and the issue's number leave the body: its text reaches no log or output.
    gaps = None if a.template == 'off' else {(q['repo'], q['number']): q['gaps'] for q in waiting}
    incomplete = [{'repo': q['repo'], 'number': q['number'], 'missing': gaps[(q['repo'], q['number'])]}
                  for q in waiting if gaps and gaps[(q['repo'], q['number'])]]
    for q in waiting:
        out(f'waiting: {q["repo"]}#{q["number"]} {escape(q["title"])}')
        for flag in q['flags']:
            out(f'check: {q["repo"]}#{q["number"]} {flag}')
    for q in incomplete:
        out(f'template: {q["repo"]}#{q["number"]} lacks {", ".join(q["missing"])}')
    for q, what in changes:
        out(f'{what}: {q["repo"]}#{q["number"]}')
    report = summary(waiting, changes, rule, a.mode, gaps)
    if skipped:
        report += '\n### Incomplete scan\n\n' + ''.join(f'- {escape(message)}\n' for message in skipped)
    append(env.get('GITHUB_STEP_SUMMARY'), report)
    if skipped:
        return 1
    keep = ('repo', 'number', 'title', 'url', 'labelled')
    compact = lambda value: json.dumps(value, separators=(',', ':'))   # noqa: E731
    append(env.get('GITHUB_OUTPUT'),
           f'count={len(waiting)}\nchanged={len(changes)}\n'
           f'questions={compact([{k: q[k] for k in keep} for q in waiting])}\nincomplete={compact(incomplete)}\n')
    return 0


if __name__ == '__main__':
    sys.exit(cli())
