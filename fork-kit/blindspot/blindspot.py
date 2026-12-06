"""blindspot: file what the blind-spot explorer found (#869), once per finding, within a budget, and say so when a run
found nothing new. The explorer (a scheduled agent run, part 2) looks for repeated manual work, tools copied in more
than one place, waste and slow or missing feedback loops, and writes its findings in the format below; this command is
the only part that writes to GitHub.

  check  FINDINGS                       refuse findings that break the format (exit 1, one line per problem)
  plan   FINDINGS --existing ISSUES     what `file` would do, from a saved `gh issue list --json number,state,body`
  file   FINDINGS [--dry-run] [--max N] [--label NAME] [--note-issue N] [--gh GH] [--lock FILE]
                                        file each new finding as one labelled issue, at most N per run (default 5);
                                        a run with nothing new posts one short note on the note issue instead
  every command also takes --deny FILE (or $BLINDSPOT_DENY): project words, one per line, that must never reach a
  public issue; the file lives outside the repository

The issues are public, so every text field and the key are refused when they carry a home path, an IP address, an
email address, something shaped like a token or key, an @-mention, a reference to another repository's issue, or a
word of the deny file (also when written with look-alike letters, entities or zero-width characters); `file` checks
the exact text again just before it posts and posts nothing when any of it fails.

A finding is new when no issue with the label carries its key (open or closed: a closed one was decided). The format
(version 1) is in README.md next to this file. Python standard library only; `file` runs `gh` with the caller's login.
Exit 2: the findings or the deny file cannot be read, or the findings are not JSON.
"""
import argparse, html, ipaddress, json, os, re, subprocess, sys, unicodedata, urllib.parse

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
MARK = re.compile(r'<!-- blindspot:([a-z0-9][a-z0-9-]{2,59}) -->')   # only on a body's first line
NOTE_MARK = '<!-- blindspot-note:{date} -->'
TEXT_MAX = 600
TITLE_MAX = 100
EVIDENCE_MAX = 10
DEFAULT_MAX = 5
DEFAULT_LABEL = 'blindspot'
DENY_ENV = 'BLINDSPOT_DENY'
LOCK_ENV = 'BLINDSPOT_LOCK'

# What must never reach a public issue. Each entry: what it is (named in the refusal; the text itself is not echoed)
# and a pattern. Every pattern looks at normalised text (see _norm), so a look-alike letter, a full-width sign, a
# zero-width space, an HTML entity or a %-escape does not hide what GitHub shows.
# A home path: a `home` or `Users` folder with a name after it, or `root`, anywhere in a path that starts at a root
# (`/`, `\`, `\\host`, `X:`, `./`, `../`), behind any folders (`/var/home/NAME`, `/mnt/c/Users/NAME`,
# `\\wsl.localhost\Ubuntu\home\NAME`) and with either slash. A folder named home inside a relative path (`src/home/x`)
# is not one.
_PATH_START = r'(?<![\w~-])(?:[A-Za-z]:)?[\\/]+(?:[^\s\\/]+[\\/]+)*?'
PRIVATE = (
    ('a home path', re.compile(_PATH_START + r'(?:(?:home|Users)[\\/]+[^\\/\s]+|root(?![\w.-]))', re.I)),
    ('an email address', re.compile(r'(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+')),
    ('a GitHub token', re.compile(r'(?<![A-Za-z0-9])(?:gh[pousr]_(?:[A-Za-z0-9]{20,}|[A-Za-z0-9]+_eyJ[A-Za-z0-9_-]{8,})'
                                  r'|github_pat_[A-Za-z0-9_]{20,})')),      # the second form: ghs_APPID_JWT
    ('an API key', re.compile(r'(?<![A-Za-z0-9])sk-(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{16,}')),
    ('an AWS key', re.compile(r'(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])')),
    ('a Slack token', re.compile(r'(?<![A-Za-z0-9])xox[abeoprs]-[A-Za-z0-9-]{10,}')),
    ('a private key', re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----')),
)
HEX = re.compile(r'(?<![0-9A-Za-z])[0-9A-Fa-f]{32,}(?![0-9A-Za-z])')
# A 40 character hex run is allowed only as a word of its own: a commit id after a space, a bracket, a quote or
# `commit/`, and before a space, a bracket, a quote, `,.;:#` or the end. `token=<40 hex>` is a secret.
LONE_COMMIT = re.compile(r'(?:(?<=^)|(?<=[\s(\["\'`])|(?<=commit/)|(?<=commits/))[0-9A-Fa-f]{40}'
                         r'(?=$|[\s)\]"\'`,.;:#])')
BASE64 = re.compile(r'(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{32,}={0,2}')
# IPv4 written with dots or dashes (`ip-10-0-0-5`), glued to a word (`vm10.0.0.5`), leading zeros too.
IPV4 = re.compile(r'(?<![\d.])(?<!\d-)(\d{1,3})([.-])(\d{1,3})\2(\d{1,3})\2(\d{1,3})(?!\d|\.\d)')
IPV6 = re.compile(r'(?<![\w:])[0-9A-Fa-f:]*:[0-9A-Fa-f:]*(?:%\w+)?(?![\w:])')
# A public issue must not ping people nor put a back-link on another repository's issue or pull request (upstream
# included). Text in a `code span` does neither, so it is not looked at for these two.
CODE_SPAN = re.compile(r'`[^`\n]+`')
MENTION = re.compile(r'(?<![\w`])@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:/[A-Za-z0-9_.-]+)?')
XREF = re.compile(r'(?<![\w.-])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#\d+'
                  r'|github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:issues|pull|discussions)/\d+', re.I)

# Look-alikes of the Latin letters, digits and signs the checks look for (Cyrillic and Greek letters that GitHub
# shows the same, and slashes and dots that NFKC keeps). A confusables-lite map, not the whole Unicode table.
LOOKALIKE = str.maketrans(
    'аеорсухіјѕԁһӏԛԝьɡıАВЕКМНОРСТХУЅІЈҮԁαορνυικχϲϳΑΒΕΖΗΙΚΜΝΟΡΤΥΧ∕⁄⧸⧵∖。',
    'aeopcyxijsdhlqwbgiABEKMHOPCTXYSIJYdaopvuikxcjABEZHIKMNOPTYX///\\\\.')


def _norm(text):
    """The text as GitHub shows it, for matching: HTML entities and %-escapes decoded, NFKC (full-width ＠ is @),
    format characters (Cf: zero-width spaces and joiners, soft hyphens, BOM) dropped, look-alike letters mapped."""
    for _ in range(3):   # double-escaped text too
        decoded = urllib.parse.unquote(html.unescape(text))
        if decoded == text:
            break
        text = decoded
    text = unicodedata.normalize('NFKC', text)
    text = ''.join(ch for ch in text if unicodedata.category(ch) != 'Cf')
    return unicodedata.normalize('NFKC', text.translate(LOOKALIKE))


def _is_ip(text, version):
    try:
        return ipaddress.ip_address(text.split('%', 1)[0]).version == version
    except ValueError:
        return False


def _case_changes(run):
    """The share of neighbouring letters that change case: about half in random base64, little in a camelCase path."""
    pairs = [(a, b) for a, b in zip(run, run[1:]) if a.isalpha() and b.isalpha()]
    return sum(a.isupper() != b.isupper() for a, b in pairs) / max(len(pairs), 1)


def _base64_secret(run):
    if not (re.search(r'[a-z]', run) and re.search(r'[A-Z]', run) and re.search(r'\d', run)):
        return False
    # A run with / and no + may be a path (apps/web/src/ChatView2Panel): it counts when 1 in 5 letter pairs or more
    # change case, as in an AWS secret key (wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY).
    return '/' not in run or '+' in run or _case_changes(run) >= 0.2


def private(text, deny=(), repo=None):
    """What in text must not reach a public issue, as names ('a home path', ...); [] when nothing does. repo: the
    repository the issue goes to (owner/name); its own issue references are fine, any other repository's are not."""
    text = _norm(text)
    found = [what for what, pattern in PRIVATE if pattern.search(text)]
    rest = text   # the generic shapes look only at what the named ones did not already name
    for _, pattern in PRIVATE:
        rest = pattern.sub(' ', rest)
    if HEX.search(LONE_COMMIT.sub(' ', rest)):
        found.append('a long hex secret')
    if any(_base64_secret(m) for m in BASE64.findall(rest)):
        found.append('a long base64 secret')
    if any(all(int(m[i]) <= 255 for i in (0, 2, 3, 4)) for m in IPV4.findall(text)):
        found.append('an IPv4 address')
    if any(re.search(r'[0-9A-Fa-f]', m) and _is_ip(m, 6) for m in IPV6.findall(text)):
        found.append('an IPv6 address')
    prose = CODE_SPAN.sub(' ', text)
    if MENTION.search(prose):
        found.append('an @-mention')
    if any((m.group(1) or m.group(2)).lower() != (repo or '').lower() for m in XREF.finditer(prose)):
        found.append('a reference to another repository')
    # A deny word matches anywhere, inside a longer word too (buildbox in mybuildbox2), in any case.
    lines = [n for n, word in deny if _norm(word).casefold() in text.casefold()]
    if lines:
        found.append('a word of the deny file (line ' + ', '.join(map(str, lines)) + ')')
    return found


def _repo_root(path):
    """The checkout path is in (the nearest folder up with a .git), or None."""
    path = os.path.realpath(path)
    while True:
        if os.path.exists(os.path.join(path, '.git')):
            return path
        up = os.path.dirname(path)
        if up == path:
            return None
        path = up


class DenyError(Exception):
    pass


def read_deny(path):
    """(line number, word) of a deny file: one word or phrase per line, # comments and blank lines skipped. The file
    must be outside this repository, so the words are never committed."""
    root = _repo_root(os.path.dirname(os.path.abspath(__file__)))
    real = os.path.realpath(path)
    if root and os.path.commonpath([root, real]) == root:
        raise DenyError(f'{path} is inside the repository; keep the deny file outside it, so it is never committed')
    try:
        with open(path, encoding='utf-8') as fh:
            lines = fh.read().splitlines()
    except (OSError, ValueError) as e:
        raise DenyError(f'cannot read {path}: {e}')
    return [(n, line.strip()) for n, line in enumerate(lines, 1) if line.strip() and not line.strip().startswith('#')]


def _text(problems, where, value, required=True, limit=TEXT_MAX, deny=(), repo=None):
    if value is None and not required:
        return
    if not isinstance(value, str) or not value.strip():
        problems.append(f'{where} must be text that says something')
        return
    if len(value) > limit:
        problems.append(f'{where} is longer than {limit} characters: keep it short, link the rest')
    _private(problems, where, value, deny, repo)


def _private(problems, where, value, deny, repo):
    problems += [f'{where} has {what}: the issue is public, so leave it out (say "the build machine", "a home '
                 f'folder")' for what in private(value, deny, repo)]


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


def check(found, deny=()):
    """Every problem with a findings file, as lines; [] when it holds. deny: (line, word) from read_deny."""
    problems = []
    if not _keys(problems, 'the findings', found, TOP_KEYS, TOP_KEYS):
        return problems
    if found.get('version') != VERSION or isinstance(found.get('version'), bool):
        problems.append(f'version must be {VERSION}')
    if not isinstance(found.get('repo'), str) or not REPO.match(found['repo']):
        problems.append('repo must be the repository the issues go to, owner/name')
    if not isinstance(found.get('date'), str) or not DATE.match(found['date']):
        problems.append('date must be the day of the run, YYYY-MM-DD')
    repo = found['repo'] if isinstance(found.get('repo'), str) else None

    looked = found.get('looked')
    if not isinstance(looked, list) or not looked:
        problems.append('looked must list at least one place the run read (a quiet run says what it checked)')
        looked = []
    for i, entry in enumerate(looked):
        where = f'looked[{i}]'
        if _keys(problems, where, entry, LOOKED_KEYS, LOOKED_KEYS):
            _one_of(problems, f'{where}.source', entry.get('source'), SOURCES)
            _text(problems, f'{where}.what', entry.get('what'), deny=deny, repo=repo)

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
        if isinstance(key, str):   # the key goes into the body (the marker and "Key `...`"), so the same rules
            _private(problems, f'{where}.key', key, deny, repo)
        _one_of(problems, f'{where}.kind', f.get('kind'), KINDS)
        _text(problems, f'{where}.title', f.get('title'), limit=TITLE_MAX, deny=deny, repo=repo)
        _text(problems, f'{where}.what', f.get('what'), deny=deny, repo=repo)
        _one_of(problems, f'{where}.size', f.get('size'), SIZES)
        _one_of(problems, f'{where}.type', f.get('type'), TYPES)
        _text(problems, f'{where}.proposal', f.get('proposal'), required=False, deny=deny, repo=repo)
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
                _text(problems, f'{ewhere}.what', e.get('what'), deny=deny, repo=repo)
                _text(problems, f'{ewhere}.where', e.get('where'), limit=300, deny=deny, repo=repo)
    return problems


def _first_line(body):
    return (body or '').lstrip('\ufeff').strip().split('\n', 1)[0].strip()


def filed_keys(existing):
    """key -> (number, state) of the issues that already carry a key (the lowest number when two do). Only the marker
    on a body's first line counts: a marker quoted further down (in a finding's text, or by a person) is not a key."""
    keys = {}
    for issue in existing or ():
        if not isinstance(issue, dict) or not isinstance(issue.get('number'), int):
            continue
        m = MARK.fullmatch(_first_line(issue.get('body')))
        if m and (m.group(1) not in keys or issue['number'] < keys[m.group(1)][0]):
            keys[m.group(1)] = (issue['number'], str(issue.get('state') or '').lower())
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
    """Every issue with the label, open and closed, page by page (no cut-off), without pull requests."""
    path = f'repos/{repo}/issues?labels={urllib.parse.quote(label, safe="")}&state=all&per_page=100'
    out = gh(cmd, ['api', path, '--paginate', '--jq',
                   '.[] | select(.pull_request == null) | {number, state, body}'])
    issues = [json.loads(line) for line in (out or '').splitlines() if line.strip()]
    if not all(isinstance(i, dict) for i in issues):
        raise GhError('gh api did not return issues')
    return issues


def note_posted(cmd, repo, number, date):
    out = gh(cmd, ['issue', 'view', str(number), '-R', repo, '--json', 'comments'])
    comments = (json.loads(out or '{}') or {}).get('comments') or []
    mark = NOTE_MARK.format(date=date)
    return any(_first_line(c.get('body')) == mark for c in comments if isinstance(c, dict))


def default_lock():
    state = os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'state')
    return os.path.join(state, 'blindspot', 'file.lock')


class Locked(Exception):
    pass


def take_lock(path):
    """An open file holding an exclusive flock on path (kept for the whole run), or Locked when another run holds it."""
    import fcntl
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fh = open(path, 'a')
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise Locked(f'another blindspot run holds {path}; nothing was read or written, run again after it ends')
    return fh


def run_file(found, cmd='gh', max_issues=DEFAULT_MAX, label=DEFAULT_LABEL, note_issue=None, dry_run=False,
             say=print, deny=(), lock=None):
    """Read the label's issues, then file and note as the plan says. Returns the exit code. lock: a file to flock for
    the whole run, so two runs on one machine never both file a key or both post the note."""
    held = None
    if lock is not None and not dry_run:
        try:
            held = take_lock(lock)
        except (Locked, OSError) as e:
            say(f'blindspot: {e}', file=sys.stderr)
            return 1
    try:
        return _run_file(found, cmd, max_issues, label, note_issue, dry_run, say, deny)
    finally:
        if held is not None:
            held.close()


def _run_file(found, cmd, max_issues, label, note_issue, dry_run, say, deny):
    repo = found['repo']
    try:
        p = plan(found, existing_issues(cmd, repo, label), max_issues, label)
    except (GhError, ValueError) as e:
        say(f'blindspot: cannot read the {label} issues of {repo}: {e}', file=sys.stderr)
        return 1
    # The last look before anything public: the exact title, body and note text, checked again.
    refused = [(f'the issue for {item["key"]}', what) for item in p['file']
               for what in private(item['title'] + '\n' + item['body'], deny, repo)]
    if p['note'] is not None:
        refused += [('the quiet-run note', what) for what in private(p['note'], deny, repo)]
    if refused:
        for name, what in refused:
            say(f'blindspot: {name} has {what}; nothing was posted', file=sys.stderr)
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


def _checked(path, deny=()):
    found = _load(path)
    problems = check(found, deny)
    for line in problems:
        print(f'{path}: {line}', file=sys.stderr)
    return found, not problems


def main(argv=None):
    ap = argparse.ArgumentParser(prog='blindspot', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('check')
    c.add_argument('findings')
    c.add_argument('--deny')
    for name in ('plan', 'file'):
        s = sub.add_parser(name)
        s.add_argument('findings')
        s.add_argument('--deny')
        s.add_argument('--max', type=int, default=DEFAULT_MAX)
        s.add_argument('--label', default=DEFAULT_LABEL)
        if name == 'plan':
            s.add_argument('--existing', required=True)
        else:
            s.add_argument('--note-issue', type=int)
            s.add_argument('--dry-run', action='store_true')
            s.add_argument('--gh', default='gh')
            s.add_argument('--lock')
    a = ap.parse_args(argv)
    deny_path = a.deny or os.environ.get(DENY_ENV)
    try:
        deny = read_deny(deny_path) if deny_path else []
    except DenyError as e:
        print(f'blindspot: {e}', file=sys.stderr)
        return 2
    found, ok = _checked(a.findings, deny)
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
    lock = a.lock or os.environ.get(LOCK_ENV) or default_lock()
    return run_file(found, a.gh, a.max, a.label, a.note_issue, a.dry_run, deny=deny, lock=lock)


if __name__ == '__main__':
    sys.exit(main())
