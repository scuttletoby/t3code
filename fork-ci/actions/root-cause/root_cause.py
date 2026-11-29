#!/usr/bin/env python3
"""root-cause: does a bug-fix pull request say what really went wrong, and name the test that proves it?

A pull request is a bug fix when it carries a bug label itself, or when its body links an issue of the same repository
with a closing keyword or "Part of" (`Fixes #12`, `Part of #12, #13`, `Closes owner/name#12`, or the issue's URL) and
that issue carries a bug label or is a flaky-test issue (a title that says flaky, flake or flakiness). Links inside a
code block or an HTML comment do not count, and neither do links to another repository or to a pull request.

For a bug fix, the body must have:
  - a Cause part (`Cause:` or `Root cause:`, bold allowed, or a heading with that name) that is not empty
    (`cause`) and points at a place in the code as `path/file.ext:line` or a GitHub link ending in `#L<line>`
    (`cause location`);
  - a Regression test part (`Regression test:` or a heading) that is not empty (`regression test`), names a test
    file (`test file`) and names one this pull request adds or changes (`test not changed`).
A part runs from its label to the next heading or bold label; text in code blocks and HTML comments is skipped, so a
quoted or commented template does not count.

Nothing is stored: every run reads the pull request, its linked issues and its changed files as they are now, so an
edited body or label is judged afresh. Only fixed part names, issue numbers and label names leave this script; no
body text reaches the log, the summary or an output.

  python3 -I root_cause.py --repo OWNER/NAME --pr N [--mode report|require|off] [--labels bug,type:bug]
      [--title REGEX]
Writes status=not-a-fix|ok|lacking|could-not-read, missing=<JSON array of part names> and issues=<JSON array of the
bug issues' numbers> to $GITHUB_OUTPUT. report (the default) never fails; require exits 1 when the status is lacking
or could-not-read (and on bad arguments or an unforeseen error); off checks nothing.
"""
import argparse, json, os, re, subprocess, sys

MODES = ('report', 'require', 'off')
DEFAULT_LABELS = 'bug,type:bug'
DEFAULT_TITLE = r'\bflak(?:y|e|es|iness)\b'
MAX_ISSUES = 20
NOT_FOUND = re.compile(r'\(HTTP 404\)')
REPOSITORY = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')

CAUSE_NAMES = {'cause', 'root cause'}
TEST_NAMES = {'regression test', 'regression tests'}

KEYWORD = r'(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|part\s+of)'
TARGET = (r'(?:(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#|#|https://github\.com/(?P<url>[A-Za-z0-9_.-]+/'
          r'[A-Za-z0-9_.-]+)/issues/)(?P<n>[0-9]+)\b')
LINK = re.compile(rf'(?<![\w-]){KEYWORD}:?\s+{TARGET}(?P<more>(?:\s*(?:,|\band\b)\s*#[0-9]+\b)*)', re.IGNORECASE)
MORE = re.compile(r'#([0-9]+)')

FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})')
COMMENT = re.compile(r'<!--.*?(?:-->|\Z)', re.DOTALL)
HEADING = re.compile(r'^ {0,3}#{1,6}(?:\s+(?P<text>.*?))?\s*$')
BOLD_LABEL = re.compile(r'^ {0,3}(?:\*\*|__)(?P<label>[^*_:\n]{1,60}?)(?::(?:\*\*|__)|(?:\*\*|__)\s*:)\s*(?P<rest>.*)$')
PLAIN_LABEL = re.compile(r'^ {0,3}(?P<label>[A-Za-z][A-Za-z ]{0,30}?)\s*:\s*(?P<rest>.*)$')

PATH = r'(?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z0-9]{1,10}'
LOCATION = re.compile(rf'(?<![\w/.-]){PATH}:[0-9]+\b|/blob/[^\s)#]+#L[0-9]+')
FILE = re.compile(rf'(?<![\w/.-]){PATH}(?![\w/])')
TEST_SEGMENT = re.compile(r'^(?:tests?|__tests__|specs?)$', re.IGNORECASE)
TEST_WORD = re.compile(r'(?:^|[._-])(?:tests?|spec)[._-]', re.IGNORECASE)   # x.test.ts, test_x.py, x_test.go
TEST_SUFFIX = re.compile(r'[a-z0-9](?:Tests?|Spec)\.[A-Za-z0-9]+$')   # FooTest.java, FooSpec.kt


class Unclear(Exception):
    """Something needed could not be read: the status is could-not-read."""


def visible_lines(body):
    """The body's lines without HTML comments and without fenced code blocks (their fences included)."""
    lines, fence = [], None
    for line in COMMENT.sub('', (body or '').replace('\r\n', '\n').replace('\r', '\n')).split('\n'):
        m = FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not line.strip()[len(m.group(1)):]:
                fence = None
            continue
        if m:
            fence = m.group(1)
            continue
        lines.append(line)
    return lines


def _name(text):
    text = re.sub(r'^(?:\*\*|__)|(?:\*\*|__)$', '', text.strip()).strip()
    return ' '.join(text.rstrip(':').split()).lower()


def parts(body):
    """{'cause': [lines], 'test': [lines]}: the text of each part (a part named twice keeps both)."""
    found, current = {'cause': [], 'test': []}, None
    seen = set()
    for line in visible_lines(body):
        h = HEADING.match(line)
        if h:
            name = _name(h.group('text') or '')
            current = 'cause' if name in CAUSE_NAMES else 'test' if name in TEST_NAMES else None
            if current:
                seen.add(current)
            continue
        m = BOLD_LABEL.match(line) or PLAIN_LABEL.match(line)
        if m:
            name = _name(m.group('label'))
            kind = 'cause' if name in CAUSE_NAMES else 'test' if name in TEST_NAMES else None
            if kind:
                current = kind
                seen.add(kind)
                found[kind].append(m.group('rest'))
                continue
            if m.re is BOLD_LABEL:
                current = None
                continue
        if current:
            found[current].append(line)
    return {k: v for k, v in found.items() if k in seen}


def is_test_file(path):
    *dirs, base = path.split('/')
    return any(TEST_SEGMENT.match(d) for d in dirs) or bool(TEST_SUFFIX.search(base) or TEST_WORD.search(base))


def test_files(text):
    return [f for f in (m.group(0) for m in FILE.finditer(text)) if is_test_file(f)]


def missing(body, changed):
    """The part names the body lacks, in a fixed order. `changed` is the pull request's changed paths (a list)."""
    found, out = parts(body), []
    cause = '\n'.join(found.get('cause', []))
    if not cause.strip():
        out.append('cause')
    elif not LOCATION.search(cause):
        out.append('cause location')
    test = '\n'.join(found.get('test', []))
    if not test.strip():
        out.append('regression test')
        return out
    named = test_files(test)
    if not named:
        out.append('test file')
    elif not any(p == n or p.endswith('/' + n.lstrip('./')) for n in named for p in changed):
        out.append('test not changed')
    return out


def linked(body, repo):
    """The issue numbers the body links in this repository, in order, at most MAX_ISSUES."""
    text, nums = '\n'.join(visible_lines(body)), []
    for m in LINK.finditer(text):
        other = m.group('repo') or m.group('url')
        if other and other.lower() != repo.lower():
            continue
        for n in [m.group('n'), *MORE.findall(m.group('more') or '')]:
            if int(n) not in nums:
                nums.append(int(n))
    return nums[:MAX_ISSUES]


def is_bug(issue, labels, title):
    names = {(lab.get('name') if isinstance(lab, dict) else str(lab)).lower() for lab in issue.get('labels') or []}
    hit = sorted(names & labels)
    if hit:
        return hit[0]
    if title.search(issue.get('title') or ''):
        return 'flaky title'
    return None


def gh_run(*args):
    return subprocess.run(['gh', *args], text=True, capture_output=True)


def _api(gh, path, jq=None, paginate=False):
    r = gh('api', *(['--paginate'] if paginate else []), path, *(['--jq', jq] if jq else []))
    if r.returncode:
        if NOT_FOUND.search(r.stderr or ''):
            return None
        raise Unclear(f'gh api {path} failed: {(r.stderr or "").strip()[:200]}')
    try:
        return [json.loads(x) for x in r.stdout.splitlines() if x.strip()] if paginate else json.loads(r.stdout)
    except ValueError as e:
        raise Unclear(f'gh api {path}: not JSON ({e})') from e


def judge(gh, repo, pr, labels, title):
    """(status, missing, bug issues as [(number, why)])."""
    data = _api(gh, f'repos/{repo}/pulls/{pr}')
    if not isinstance(data, dict):
        raise Unclear(f'pull request {pr} not found')
    body, bugs = data.get('body') or '', []
    why = is_bug({'labels': data.get('labels')}, labels, re.compile(r'(?!)'))
    if why:
        bugs.append((int(pr), why))
    for n in linked(body, repo):
        if n == int(pr):
            continue
        issue = _api(gh, f'repos/{repo}/issues/{n}')
        if not isinstance(issue, dict) or issue.get('pull_request'):
            continue   # no such issue (a typo), or a pull request: not a bug issue
        why = is_bug(issue, labels, title)
        if why:
            bugs.append((n, why))
    if not bugs:
        return 'not-a-fix', [], []
    changed = _api(gh, f'repos/{repo}/pulls/{pr}/files?per_page=100', '.[] | .filename | @json', paginate=True)
    lacks = missing(body, [str(p) for p in changed or []])
    return ('lacking' if lacks else 'ok'), lacks, bugs


def escape(text):
    """One log line: nothing in a label name can start a workflow command."""
    return str(text).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def render(pr, status, lacks, bugs, reason):
    lines = ['### root-cause', '']
    if status == 'could-not-read':
        lines.append(f'Could not read #{pr}: {escape(reason)}')
    elif status == 'not-a-fix':
        lines.append(f'#{pr} links no bug or flaky-test issue: nothing to check.')
    else:
        lines.append(f'#{pr} is a bug fix: ' + ', '.join(
            f'{"its own label" if n == int(pr) else f"#{n}"} ({escape(w)})' for n, w in bugs) + '.')
        lines.append('')
        lines.append('The body has every part.' if not lacks else 'The body lacks: ' + ', '.join(lacks) + '.')
        if lacks:
            lines += ['', 'A bug-fix body says what really went wrong and where, and which test proves it:', '',
                      '```markdown', '**Cause:** what went wrong, at `path/to/file.ts:42`.',
                      '**Regression test:** `path/to/file.test.ts`, red on the old code.', '```']
    return '\n'.join(lines) + '\n'


def append(path, text):
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(text)


def _wants_require(argv):
    argv = list(sys.argv[1:] if argv is None else argv)
    return '--mode=require' in argv or any(a == '--mode' and argv[i + 1:i + 2] == ['require'] for i, a in
                                           enumerate(argv))


def cli(argv=None, env=None, gh=None, out=print):
    env, gh = os.environ if env is None else env, gh or gh_run
    strict = _wants_require(argv)
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--repo', required=True)
    p.add_argument('--pr', required=True)
    p.add_argument('--mode', default='report')
    p.add_argument('--labels', default=DEFAULT_LABELS)
    p.add_argument('--title', default=DEFAULT_TITLE)
    try:
        a = p.parse_args(argv)
        if a.mode not in MODES or not REPOSITORY.match(a.repo) or not a.pr.isdigit():
            raise ValueError('mode, repo or pr')
        title = re.compile(a.title, re.IGNORECASE)
    except (SystemExit, ValueError, re.error):
        out(f'::{"error" if strict else "warning"}::root-cause: bad arguments; nothing was checked')
        return 1 if strict else 0
    if a.mode == 'off':
        out('root-cause: off')
        return 0
    labels = {x.strip().lower() for x in a.labels.split(',') if x.strip()}
    status, lacks, bugs, reason = 'could-not-read', [], [], ''
    try:
        status, lacks, bugs = judge(gh, a.repo, a.pr, labels, title)
    except Unclear as e:
        reason = str(e)
    except Exception as e:   # noqa: BLE001 - an unforeseen error is a "could not read", never a quiet pass
        reason = f'unexpected error: {type(e).__name__}: {e}'
    level = 'error' if a.mode == 'require' else 'warning'
    if status == 'could-not-read':
        out(f'::{level}::root-cause: could not read #{a.pr}: {escape(reason)}')
    elif status == 'lacking':
        out(f'::{level}::root-cause: #{a.pr} is a bug fix and its body lacks: {", ".join(lacks)}'
            ' (a Cause part with file:line, a Regression test part naming the changed test file)')
    out(f'root-cause: #{a.pr} {status}' + (f' ({", ".join(f"#{n} {escape(w)}" for n, w in bugs)})' if bugs else ''))
    try:
        append(env.get('GITHUB_STEP_SUMMARY'), render(a.pr, status, lacks, bugs, reason))
        append(env.get('GITHUB_OUTPUT'), f'status={status}\nmissing={json.dumps(lacks)}\n'
               f'issues={json.dumps([n for n, _ in bugs])}\n')
    except OSError as e:
        out(f'::{level}::root-cause: could not write the outputs: {escape(e)}')
    return 1 if a.mode == 'require' and status in ('lacking', 'could-not-read') else 0


if __name__ == '__main__':
    sys.exit(cli())
