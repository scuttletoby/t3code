"""blindspot: file what the blind-spot explorer found (#869), once per finding, within a budget, and say so when a run
found nothing new. The explorer (a scheduled agent run, part 2) looks for repeated manual work, tools copied in more
than one place, waste and slow or missing feedback loops, and writes its findings in the format below; this command is
the only part that writes to GitHub.

  check  FINDINGS                       refuse findings that break the format (exit 1, one line per problem)
  plan   FINDINGS --existing ISSUES     what `file` would do, from a saved `gh issue list --json number,state,body`
  file   FINDINGS [--dry-run] [--max N] [--label NAME] [--note-issue N] [--gh GH]
                                        file each new finding as one labelled issue, at most N per run (default 5);
                                        a run with nothing new posts one short note on the note issue instead

A finding is new when no issue with the label carries its key (open or closed: a closed one was decided). The format
(version 1) is in README.md next to this file. Python standard library only; `file` runs `gh` with the caller's login.
Exit 2: the findings cannot be read or are not JSON.
"""
import argparse, json, re, subprocess, sys

VERSION = 1
KINDS = ('manual-work', 'copies', 'waste', 'feedback-loop')
KIND_WHAT = {'manual-work': 'repeated manual work', 'copies': 'a tool copied in more than one place, or drift',
             'waste': 'waste', 'feedback-loop': 'a slow or missing feedback loop'}
SOURCES = ('transcripts', 'ci', 'repos', 'machines', 'other')
SIZES = ('small', 'medium', 'big')
TYPES = ('bug', 'feature', 'tech-debt', 'ops', 'test', 'docs', 'refactor')

TOP_KEYS = ('version', 'repo', 'date', 'looked', 'findings')
LOOKED_KEYS = ('source', 'what')
FINDING_KEYS = ('key', 'kind', 'title', 'what', 'evidence', 'size', 'type', 'proposal')
EVIDENCE_KEYS = ('what', 'where')

DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
REPO = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
KEY = re.compile(r'^[a-z0-9][a-z0-9-]{2,59}$')
MARK = re.compile(r'<!-- blindspot:([a-z0-9][a-z0-9-]{2,59}) -->')
NOTE_MARK = '<!-- blindspot-note:{date} -->'
TEXT_MAX = 600
TITLE_MAX = 100
EVIDENCE_MAX = 10
DEFAULT_MAX = 5
DEFAULT_LABEL = 'blindspot'


def _text(problems, where, value, required=True, limit=TEXT_MAX):
    if value is None and not required:
        return
    if not isinstance(value, str) or not value.strip():
        problems.append(f'{where} must be text that says something')
    elif len(value) > limit:
        problems.append(f'{where} is longer than {limit} characters: keep it short, link the rest')


def _keys(problems, where, raw, allowed, required):
    if not isinstance(raw, dict):
        problems.append(f'{where} must be an object')
        return False
    problems += [f'{where}: {k} is not a key here ({", ".join(allowed)})' for k in raw if k not in allowed]
    problems += [f'{where}: {k} is missing' for k in required if k not in raw]
    return True


def _one_of(problems, where, value, allowed):
    if value not in allowed:
        problems.append(f'{where} must be one of {", ".join(allowed)} (got {json.dumps(value)})')


def check(found):
    """Every problem with a findings file, as lines; [] when it holds."""
    problems = []
    if not _keys(problems, 'the findings', found, TOP_KEYS, TOP_KEYS):
        return problems
    if found.get('version') != VERSION or isinstance(found.get('version'), bool):
        problems.append(f'version must be {VERSION}')
    if not isinstance(found.get('repo'), str) or not REPO.match(found['repo']):
        problems.append('repo must be the repository the issues go to, owner/name')
    if not isinstance(found.get('date'), str) or not DATE.match(found['date']):
        problems.append('date must be the day of the run, YYYY-MM-DD')

    looked = found.get('looked')
    if not isinstance(looked, list) or not looked:
        problems.append('looked must list at least one place the run read (a quiet run says what it checked)')
        looked = []
    for i, entry in enumerate(looked):
        where = f'looked[{i}]'
        if _keys(problems, where, entry, LOOKED_KEYS, LOOKED_KEYS):
            _one_of(problems, f'{where}.source', entry.get('source'), SOURCES)
            _text(problems, f'{where}.what', entry.get('what'))

    findings = found.get('findings')
    if not isinstance(findings, list):
        problems.append('findings must be a list (empty for a quiet run)')
        findings = []
    seen = set()
    for i, f in enumerate(findings):
        where = f'findings[{i}]'
        if not _keys(problems, where, f, FINDING_KEYS, ('key', 'kind', 'title', 'what', 'evidence', 'size', 'type')):
            continue
        key = f.get('key')
        if not isinstance(key, str) or not KEY.match(key):
            problems.append(f'{where}.key must be 3-60 lower case letters, digits and -, starting with a letter or '
                            f'digit (the same blind spot keeps the same key on every run)')
        elif key in seen:
            problems.append(f'{where}.key {key} is used twice')
        else:
            seen.add(key)
        _one_of(problems, f'{where}.kind', f.get('kind'), KINDS)
        _text(problems, f'{where}.title', f.get('title'), limit=TITLE_MAX)
        _text(problems, f'{where}.what', f.get('what'))
        _one_of(problems, f'{where}.size', f.get('size'), SIZES)
        _one_of(problems, f'{where}.type', f.get('type'), TYPES)
        _text(problems, f'{where}.proposal', f.get('proposal'), required=False)
        evidence = f.get('evidence')
        if not isinstance(evidence, list) or not evidence:
            problems.append(f'{where}.evidence must list at least one thing seen (a finding without evidence is a '
                            f'guess)')
            evidence = []
        elif len(evidence) > EVIDENCE_MAX:
            problems.append(f'{where}.evidence has more than {EVIDENCE_MAX} entries: keep the strongest')
        for j, e in enumerate(evidence):
            ewhere = f'{where}.evidence[{j}]'
            if _keys(problems, ewhere, e, EVIDENCE_KEYS, EVIDENCE_KEYS):
                _text(problems, f'{ewhere}.what', e.get('what'))
                _text(problems, f'{ewhere}.where', e.get('where'), limit=300)
    return problems


def filed_keys(existing):
    """key -> (number, state) of the issues that already carry a key (the lowest number when two do)."""
    keys = {}
    for issue in existing or ():
        if not isinstance(issue, dict) or not isinstance(issue.get('number'), int):
            continue
        for key in MARK.findall(issue.get('body') or ''):
            if key not in keys or issue['number'] < keys[key][0]:
                keys[key] = (issue['number'], str(issue.get('state') or '').lower())
    return keys


def issue_body(found, f):
    lines = [f'<!-- blindspot:{f["key"]} -->',
             f'**Found by** the blind-spot explorer, run of {found["date"]}: {KIND_WHAT[f["kind"]]}.', '',
             f'**What:** {f["what"].strip()}', '', '**Evidence:**']
    lines += [f'- {e["what"].strip()} ({e["where"].strip()})' for e in f['evidence']]
    if f.get('proposal'):
        lines += ['', f'**Proposal:** {f["proposal"].strip()}']
    lines += ['', f'Size: {f["size"]}. Key `{f["key"]}`: a later run that finds the same blind spot files nothing new.']
    return '\n'.join(lines) + '\n'


def note_body(found, plan_):
    looked = '; '.join(f'{e["source"]}: {e["what"].strip()}' for e in found['looked'])
    lines = [NOTE_MARK.format(date=found['date']),
             f'Blind-spot run of {found["date"]}: nothing new.', '', f'Looked at: {looked}.']
    if plan_['known']:
        lines.append('Found again, already filed: ' + ', '.join(f'#{n}' for _, n, _ in plan_['known']) + '.')
    return '\n'.join(lines) + '\n'


def plan(found, existing, max_issues=DEFAULT_MAX, label=DEFAULT_LABEL):
    """What a run does, from checked findings and the label's issues: file (up to max_issues, in the findings' order),
    known (key, number, state), over (keys left for the next run) and note (the quiet-run text, or None)."""
    keys = filed_keys(existing)
    new, known = [], []
    for f in found['findings']:
        if f['key'] in keys:
            known.append((f['key'],) + keys[f['key']])
        else:
            new.append(f)
    file_ = [{'key': f['key'], 'title': f['title'].strip(), 'labels': [label, f'size:{f["size"]}', f'type:{f["type"]}'],
              'body': issue_body(found, f)} for f in new[:max_issues]]
    out = {'file': file_, 'known': known, 'over': [f['key'] for f in new[max_issues:]], 'note': None}
    if not new:
        out['note'] = note_body(found, out)
    return out


class GhError(Exception):
    pass


def gh(cmd, args, data=None):
    try:
        p = subprocess.run([cmd] + args, input=data, capture_output=True, text=True, timeout=120,
                           stdin=None if data is not None else subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GhError(f'{cmd} {args[0]} {args[1]}: {e}')
    if p.returncode != 0:
        raise GhError(f'{cmd} {args[0]} {args[1]} failed ({p.returncode}): {(p.stderr or p.stdout).strip()[:300]}')
    return p.stdout


def existing_issues(cmd, repo, label):
    out = gh(cmd, ['issue', 'list', '-R', repo, '--label', label, '--state', 'all', '--limit', '1000',
                   '--json', 'number,state,body'])
    issues = json.loads(out or '[]')
    if not isinstance(issues, list):
        raise GhError('gh issue list did not return a list')
    return issues


def note_posted(cmd, repo, number, date):
    out = gh(cmd, ['issue', 'view', str(number), '-R', repo, '--json', 'comments'])
    comments = (json.loads(out or '{}') or {}).get('comments') or []
    mark = NOTE_MARK.format(date=date)
    return any(mark in (c.get('body') or '') for c in comments if isinstance(c, dict))


def run_file(found, cmd='gh', max_issues=DEFAULT_MAX, label=DEFAULT_LABEL, note_issue=None, dry_run=False,
             say=print):
    """Read the label's issues, then file and note as the plan says. Returns the exit code."""
    repo = found['repo']
    try:
        p = plan(found, existing_issues(cmd, repo, label), max_issues, label)
    except (GhError, ValueError) as e:
        say(f'blindspot: cannot read the {label} issues of {repo}: {e}', file=sys.stderr)
        return 1
    for key, number, state in p['known']:
        say(f'known {key}: #{number} ({state or "unknown"})')
    for key in p['over']:
        say(f'over budget {key}: left for the next run (--max {max_issues})')
    code = 0
    for item in p['file']:
        if dry_run:
            say(f'would file {item["key"]}: {item["title"]} [{", ".join(item["labels"])}]')
            continue
        args = ['issue', 'create', '-R', repo, '--title', item['title'], '--body-file', '-']
        for name in item['labels']:
            args += ['--label', name]
        try:
            url = gh(cmd, args, data=item['body']).strip()
        except GhError as e:
            say(f'blindspot: filing {item["key"]} failed, the rest waits for the next run: {e}', file=sys.stderr)
            return 1
        say(f'filed {item["key"]}: {url}')
    if p['note'] is not None:
        if note_issue is None or dry_run:
            say(p['note'].split('\n', 1)[1].rstrip())
        else:
            try:
                if note_posted(cmd, repo, note_issue, found['date']):
                    say(f'note for {found["date"]} is already on #{note_issue}')
                else:
                    gh(cmd, ['issue', 'comment', str(note_issue), '-R', repo, '--body-file', '-'], data=p['note'])
                    say(f'noted on #{note_issue}: nothing new')
            except (GhError, ValueError) as e:
                say(f'blindspot: the note on #{note_issue} failed: {e}', file=sys.stderr)
                code = 1
    return code


def _load(path):
    try:
        if path == '-':
            return json.load(sys.stdin)
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError) as e:
        print(f'blindspot: cannot read {path}: {e}', file=sys.stderr)
        raise SystemExit(2)


def _checked(path):
    found = _load(path)
    problems = check(found)
    for line in problems:
        print(f'{path}: {line}', file=sys.stderr)
    return found, not problems


def main(argv=None):
    ap = argparse.ArgumentParser(prog='blindspot', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('check')
    c.add_argument('findings')
    for name in ('plan', 'file'):
        s = sub.add_parser(name)
        s.add_argument('findings')
        s.add_argument('--max', type=int, default=DEFAULT_MAX)
        s.add_argument('--label', default=DEFAULT_LABEL)
        if name == 'plan':
            s.add_argument('--existing', required=True)
        else:
            s.add_argument('--note-issue', type=int)
            s.add_argument('--dry-run', action='store_true')
            s.add_argument('--gh', default='gh')
    a = ap.parse_args(argv)
    found, ok = _checked(a.findings)
    if not ok:
        return 1
    if a.cmd == 'check':
        return 0
    if a.max < 0:
        print('blindspot: --max must be 0 or more', file=sys.stderr)
        return 2
    if a.cmd == 'plan':
        existing = _load(a.existing)
        if not isinstance(existing, list):
            print(f'blindspot: {a.existing} must be the JSON list gh issue list prints', file=sys.stderr)
            return 2
        p = plan(found, existing, a.max, a.label)
        json.dump(p, sys.stdout, indent=2)
        print()
        return 0
    return run_file(found, a.gh, a.max, a.label, a.note_issue, a.dry_run)


if __name__ == '__main__':
    sys.exit(main())
