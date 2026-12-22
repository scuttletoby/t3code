#!/usr/bin/env python3
"""root-cause: does a bug-fix pull request say what really went wrong, and name the test that proves it?

A pull request is a bug fix when it carries a bug label itself, or when its body links an issue of the same repository
with a closing keyword or "Part of" (`Fixes #12`, `Part of #12, #13`, `Closes owner/name#12`, or the issue's URL) and
that issue carries a bug label or is a flaky-test issue (a title that says flaky, flake or flakiness). Links inside a
code block or an HTML comment do not count, and neither do links to another repository or to a pull request.

For a bug fix, the body must have:
  - a Cause part (`Cause:` or `Root cause:`, bold allowed, or a heading with that name) that is not empty
    (`cause`) and points at a real place in the code (`cause location`): `path/file.ext:line`, or a GitHub link to
    this repository ending in `#L<line>`, whose path is a file the pull request changes or a file at its head (a
    shorter path that ends one counts) and whose line is within that file;
  - a Regression test part (`Regression test:` or a heading) that is not empty (`regression test`), names a test
    file, as a path or a GitHub link to this repository (`test file`), and names one this pull request adds or
    changes, not one it deletes (`test not changed`).
A part runs from its label to the next heading or bold label; text in code blocks and HTML comments is skipped, so a
quoted or commented template does not count.

Nothing is stored: every run reads the pull request, its linked issues and its changed files as they are now, so an
edited body or label is judged afresh. A label change on a linked issue starts no pull request event, so `--issue N`
(run on that issue's `labeled`/`unlabeled` event) re-runs the newest finished run of this workflow for each open pull
request whose body links issue N. Only fixed part names, issue numbers and label names leave this script; no body
text reaches the log, the summary or an output.

With --prove true, the regression test files the body names and the pull request adds or changes run in --path, a
checkout of the pull request's head: once as they are, then with the fix taken out (prove.py). That runs the pull
request's code; the proof only ever warns.

  python3 -I root_cause.py --repo OWNER/NAME (--pr N | --issue N) [--mode report|require|off]
      [--labels bug,type:bug] [--title REGEX] [--prove true --command 'TEMPLATE WITH {files}' --path DIR]
Writes status=not-a-fix|ok|lacking|could-not-read, missing=<JSON array of part names>, issues=<JSON array of the
bug issues' numbers>, tests=<JSON array of the named test files the pull request adds or changes> and, with --prove
true, proof=fails-on-base|passes-on-base|could-not-run|skipped and load-error=true|false to $GITHUB_OUTPUT (with
--issue: status=rerun|could-not-read, rerun=<JSON array of the pull requests whose run was re-run> and
failed=<JSON array of those whose re-run failed>; could-not-read when nothing was re-run and a failure was not a run
older than 30 days). report (the default) never fails; require exits 1 when
the status is lacking or could-not-read (and on bad arguments or an unforeseen error); off checks nothing.
"""
import argparse, json, os, re, subprocess, sys
from urllib.parse import quote, unquote

sys.dont_write_bytecode = True   # no __pycache__ in the action folder
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import prove as pv   # noqa: E402 - the action's own folder (python3 -I leaves it off the path)

MODES = ('report', 'require', 'off')
DEFAULT_LABELS = 'bug,type:bug'
DEFAULT_TITLE = r'\bflak(?:y|e|es|iness)\b'
MAX_ISSUES = 20
MAX_LOCATIONS = 10   # the Cause places looked at
MAX_READS = 10   # the files read to count their lines
MAX_RERUNS = 20   # the pull requests re-run for one issue's label change
WORKFLOW_REF = re.compile(r'^[^/]+/[^/]+/(?:[^@]*/)?(?P<file>[^/@]+\.ya?ml)@')
NOT_FOUND = re.compile(r'\(HTTP 404\)')
TOO_OLD = re.compile(r'over a month ago.*\(HTTP 403\)', re.DOTALL | re.IGNORECASE)   # GitHub re-runs no run older than 30 days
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
BLOB = re.compile(r'https://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/blob/(?P<rest>[^\s)#?`<>\]]+)'
                  r'(?:#L(?P<line>[0-9]+))?')   # rest: the ref, then the path (a ref may hold a slash)
LOCATION = re.compile(rf'{BLOB.pattern}|(?<![\w/.-])(?P<path>{PATH}):(?P<n>[0-9]+)\b')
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


def names(name, link):
    """A test of a repository path: does the body's `name` (a path, or a link's ref and path) name it?"""
    if link:
        return lambda p: name.endswith('/' + p)
    name = re.sub(r'^(?:\./)+', '', name)
    return lambda p: p == name or p.endswith('/' + name)


def _ours(m, repo):
    return m.group('repo').lower() == repo.lower()


def test_files(text, repo):
    """The test files the text names: [(name, is a link)]. A link to another repository names none."""
    links = [(unquote(m.group('rest')), True) for m in BLOB.finditer(text) if _ours(m, repo)]
    plain = [(f, False) for f in (m.group(0) for m in FILE.finditer(BLOB.sub(' ', text)))]
    return [(n, link) for n, link in links + plain if is_test_file(n)]


def locations(text, repo):
    """The places the text points at: [(name, line, is a link)], at most MAX_LOCATIONS."""
    out = []
    for m in LOCATION.finditer(text):
        if m.group('path'):
            out.append((m.group('path'), int(m.group('n')), False))
        elif m.group('line') and _ours(m, repo):
            out.append((unquote(m.group('rest')), int(m.group('line')), True))
    return out[:MAX_LOCATIONS]


def named_tests(body, changed, repo):
    """The paths in `changed` that the body's Regression test part names, in the order of `changed`."""
    named = test_files('\n'.join(parts(body).get('test', [])), repo)
    return [p for p in changed if any(names(n, link)(p) for n, link in named)]


def missing(body, changed, repo, located):
    """The part names the body lacks, in a fixed order. `changed` is the paths the pull request adds or changes
    (not the ones it deletes); `located(name, line, link)` says whether a place is a real line of a real file."""
    found, out = parts(body), []
    cause = '\n'.join(found.get('cause', []))
    if not cause.strip():
        out.append('cause')
    elif not any(located(*place) for place in locations(cause, repo)):
        out.append('cause location')
    test = '\n'.join(found.get('test', []))
    if not test.strip():
        out.append('regression test')
        return out
    named = test_files(test, repo)
    if not named:
        out.append('test file')
    elif not any(names(n, link)(p) for n, link in named for p in changed):
        out.append('test not changed')
    return out


def links(text, repo):
    """Each link in the text to an issue of this repository, in order: (match, its numbers). issue-state reads what
    stands after a match, so the two actions agree on what a link is."""
    for m in LINK.finditer(text):
        other = m.group('repo') or m.group('url')
        if not other or other.lower() == repo.lower():
            yield m, [int(n) for n in [m.group('n'), *MORE.findall(m.group('more') or '')]]


def linked(body, repo):
    """The issue numbers the body links in this repository, in order, at most MAX_ISSUES."""
    nums = [n for _, found in links('\n'.join(visible_lines(body)), repo) for n in found]
    return list(dict.fromkeys(nums))[:MAX_ISSUES]


def is_bug(issue, labels, title):
    names = {(lab.get('name') if isinstance(lab, dict) else str(lab)).lower() for lab in issue.get('labels') or []}
    hit = sorted(names & labels)
    if hit:
        return hit[0]
    if title.search(issue.get('title') or ''):
        return 'flaky title'
    return None


def gh_run(*args):
    return subprocess.run(['gh', *args], text=True, errors='replace', capture_output=True)


def _call(gh, path, *args):
    r = gh('api', *args, path)
    if r.returncode:
        if NOT_FOUND.search(r.stderr or ''):
            return None
        raise Unclear(f'gh api {path} failed: {(r.stderr or "").strip()[:200]}')
    return r


def _api(gh, path, jq=None, paginate=False):
    r = _call(gh, path, *(['--paginate'] if paginate else []), *(['--jq', jq] if jq else []))
    if r is None:
        return None
    try:
        return [json.loads(x) for x in r.stdout.splitlines() if x.strip()] if paginate else json.loads(r.stdout)
    except ValueError as e:
        raise Unclear(f'gh api {path}: not JSON ({e})') from e


class Places:
    """Says whether a Cause place is a real line: its path is a file the pull request changes (as it is at the head
    or was on the base) or a file in the head commit's tree, and its line is within that file. Files are read lazily, the
    tree once and only when no changed file fits, and at most MAX_READS files in all."""

    def __init__(self, gh, repo, head, base, files):
        self.gh, self.repo, self.head, self.lines, self.tree, self.reads = gh, repo, head, {}, None, 0
        self.changed = []
        for f in files:
            removed = f.get('status') == 'removed'
            self.changed.append((f['filename'], base if removed else head))
            if f.get('status') in ('modified', 'changed'):
                self.changed.append((f['filename'], base))   # the cause is often a line of the old code
            if f.get('previous_filename'):
                self.changed.append((f['previous_filename'], base))

    def _tree(self):
        if self.tree is None:
            data = _api(self.gh, f'repos/{self.repo}/git/trees/{self.head}?recursive=1')
            if not isinstance(data, dict):
                raise Unclear('the head commit\'s tree was not found')
            # A truncated tree may lack the path: then a plain path is also read as it is written.
            self.tree = ([(e['path'], self.head) for e in data.get('tree') or [] if e.get('type') == 'blob'],
                         bool(data.get('truncated')))
        return self.tree

    def _count(self, path, ref):
        if (path, ref) not in self.lines:
            if self.reads >= MAX_READS:
                return 0
            self.reads += 1
            r = _call(self.gh, f'repos/{self.repo}/contents/{quote(path)}?ref={ref}',
                      '-H', 'Accept: application/vnd.github.raw')
            text = '' if r is None else r.stdout or ''
            self.lines[(path, ref)] = text.count('\n') + (1 if text and not text.endswith('\n') else 0)
        return self.lines[(path, ref)]

    def __call__(self, name, line, link):
        fits = names(name, link)
        if line < 1:
            return False
        if any(fits(p) and line <= self._count(p, ref) for p, ref in self.changed):
            return True
        tree, truncated = self._tree()
        if any(fits(p) and line <= self._count(p, ref) for p, ref in tree):
            return True
        return truncated and not link and line <= self._count(re.sub(r'^(?:\./)+', '', name), self.head)


def judge(gh, repo, pr, labels, title):
    """(status, missing, bug issues as [(number, why)], the named test files it adds or changes, (head, base))."""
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
        return 'not-a-fix', [], [], [], None
    head, base = (data.get('head') or {}).get('sha'), (data.get('base') or {}).get('sha')
    if not head or not base:
        raise Unclear('the pull request names no head or base commit')
    files = _api(gh, f'repos/{repo}/pulls/{pr}/files?per_page=100',
                 '.[] | {filename, status, previous_filename} | @json', paginate=True) or []
    if not all(isinstance(f, dict) and isinstance(f.get('filename'), str) for f in files):
        raise Unclear('the changed files are not a list of files')
    kept = [f['filename'] for f in files if f.get('status') != 'removed']
    lacks = missing(body, kept, repo, Places(gh, repo, head, base, files))
    return ('lacking' if lacks else 'ok'), lacks, bugs, named_tests(body, kept, repo), (head, base)


def merge_base(gh, repo, head, base):
    data = _api(gh, f'repos/{repo}/compare/{base}...{head}?per_page=1')
    sha = ((data or {}).get('merge_base_commit') or {}).get('sha') if isinstance(data, dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise pv.CouldNotRun('the merge base was not found')
    return sha


def proof(gh, a, env, status, tests, commits):
    """prove.prove's answer for this pull request, or skipped with the reason there was nothing to prove."""
    if status == 'could-not-read':
        return {'proof': 'skipped', 'reason': 'the pull request could not be read'}
    if not tests:
        return {'proof': 'skipped', 'reason': 'not a bug fix' if status == 'not-a-fix'
                else 'the body names no regression test file the pull request adds or changes'}
    if a.refused:
        return {'proof': 'could-not-run', 'reason': 'git-clean refused the checkout\'s git config; no git ran'}
    try:
        return pv.prove(a.path, commits[0], merge_base(gh, a.repo, *commits), tests, a.command, is_test_file, env)
    except (pv.CouldNotRun, Unclear) as e:
        return {'proof': 'could-not-run', 'reason': str(e)}
    except Exception as e:   # noqa: BLE001 - never a crash of the report
        return {'proof': 'could-not-run', 'reason': f'unexpected error: {type(e).__name__}: {e}'}


def rerun(gh, repo, issue, workflow_ref):
    """Re-runs this workflow's newest finished pull_request run for each open pull request that links `issue`, so a
    label added to or removed from a linked issue is judged on that pull request's own check. A failure on one pull
    request does not stop the others. Returns (re-run numbers, [(number, reason, too old)] that failed, the number of
    linking pull requests left out by the cap)."""
    m = WORKFLOW_REF.match(workflow_ref or '')
    if not m:
        raise Unclear('GITHUB_WORKFLOW_REF names no workflow file')
    pulls = _api(gh, f'repos/{repo}/pulls?state=open&per_page=100',
                 '.[] | {number, body, sha: .head.sha} | @json', paginate=True) or []
    done, failed, left = [], [], 0
    for p in pulls:
        if not isinstance(p, dict) or not p.get('sha') or issue not in linked(p.get('body') or '', repo):
            continue
        if len(done) + len(failed) >= MAX_RERUNS:
            left += 1
            continue
        try:
            runs = _api(gh, f'repos/{repo}/actions/workflows/{m.group("file")}/runs?event=pull_request'
                            f'&head_sha={p.get("sha")}&per_page=1')
            newest = ((runs or {}).get('workflow_runs') or [None])[0]
            if not isinstance(newest, dict) or newest.get('status') != 'completed':
                continue   # no run yet, or one still to come or running: it reads the labels as they are then
            if newest.get('conclusion') == 'action_required':
                continue   # waits for a maintainer's approval (a first-time contributor): not ours to start
            if _call(gh, f'repos/{repo}/actions/runs/{newest.get("id")}/rerun', '-X', 'POST') is None:
                raise Unclear('the run was not found')
        except Unclear as e:
            failed.append((int(p['number']), str(e), bool(TOO_OLD.search(str(e)))))
            continue
        done.append(int(p['number']))
    return done, failed, left


def escape(text):
    """One log line: nothing in a label name can start a workflow command."""
    return str(text).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


PROOF_TEXT = {
    'fails-on-base': 'fails on the merge base with the fix taken out: it proves the fix',
    'passes-on-base': 'passes on the merge base with the fix taken out: it does not prove the fix',
    'could-not-run': 'could not be compared with the merge base',
}


def render_proof(pr, tests, result):
    if result['proof'] == 'skipped':
        return ['', f'Proof: skipped ({result["reason"]}).']
    lines = ['', f'Proof: `{", ".join(tests)}` {PROOF_TEXT[result["proof"]]}'
             + (f' ({escape(result["reason"])})' if result.get('reason') else '') + '.']
    if result.get('load_error'):
        lines.append('It failed on the merge base because it could not load (load error): check that it fails for '
                     'the cause, not only for a name the fix adds.')
    if result.get('tail'):
        lines += ['', f'<details><summary>Output, last {pv.TAIL} lines</summary>', '', pv.fenced(result['tail']), '',
                  '</details>']
    return lines


def render(pr, status, lacks, bugs, reason, tests=(), result=None):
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
    if result:
        lines += render_proof(pr, tests, result)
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
    p.add_argument('--pr', default='')
    p.add_argument('--issue', default='')
    p.add_argument('--mode', default='report')
    p.add_argument('--labels', default=DEFAULT_LABELS)
    p.add_argument('--title', default=DEFAULT_TITLE)
    p.add_argument('--prove', default='false')
    p.add_argument('--command', default='')
    p.add_argument('--path', default='.')
    p.add_argument('--refused', action='store_true')   # git-clean refused the checkout's git config
    try:
        a = p.parse_args(argv)
        if a.mode not in MODES or not REPOSITORY.match(a.repo) or bool(a.pr) == bool(a.issue) or not (a.pr or a.issue).isdigit():
            raise ValueError('mode, repo, pr or issue')
        if a.prove not in ('true', 'false') or (a.prove == 'true' and '{files}' not in a.command):
            raise ValueError('prove or command')
        title = re.compile(a.title, re.IGNORECASE)
    except (SystemExit, ValueError, re.error):
        out(f'::{"error" if strict else "warning"}::root-cause: bad arguments; nothing was checked')
        return 1 if strict else 0
    if a.mode == 'off':
        out('root-cause: off')
        return 0
    level = 'error' if a.mode == 'require' else 'warning'
    if a.issue:
        return cli_rerun(a, env, gh, out, level)
    labels = {x.strip().lower() for x in a.labels.split(',') if x.strip()}
    status, lacks, bugs, tests, commits, reason = 'could-not-read', [], [], [], None, ''
    try:
        status, lacks, bugs, tests, commits = judge(gh, a.repo, a.pr, labels, title)
    except Unclear as e:
        reason = str(e)
    except Exception as e:   # noqa: BLE001 - an unforeseen error is a "could not read", never a quiet pass
        reason = f'unexpected error: {type(e).__name__}: {e}'
    if status == 'could-not-read':
        out(f'::{level}::root-cause: could not read #{a.pr}: {escape(reason)}')
    elif status == 'lacking':
        out(f'::{level}::root-cause: #{a.pr} is a bug fix and its body lacks: {", ".join(lacks)}'
            ' (a Cause part with file:line, a Regression test part naming the changed test file)')
    elif status == 'ok':   # an annotation, so a review lens can read the result off the head's checks
        out(f'::notice::root-cause: #{a.pr} is a bug fix ({", ".join(f"#{n} {escape(w)}" for n, w in bugs)}) and its '
            'body has every part')
    out(f'root-cause: #{a.pr} {status}' + (f' ({", ".join(f"#{n} {escape(w)}" for n, w in bugs)})' if bugs else ''))
    result = proof(gh, a, env, status, tests, commits) if a.prove == 'true' else None
    if result:
        log_proof(a.pr, result, out)
    try:
        append(env.get('GITHUB_STEP_SUMMARY'), render(a.pr, status, lacks, bugs, reason, tests, result))
        append(env.get('GITHUB_OUTPUT'), f'status={status}\nmissing={json.dumps(lacks)}\n'
               f'issues={json.dumps([n for n, _ in bugs])}\ntests={json.dumps(tests)}\n'
               + (f'proof={result["proof"]}\nload-error={str(result.get("load_error", False)).lower()}\n'
                  if result else ''))
    except OSError as e:
        out(f'::{level}::root-cause: could not write the outputs: {escape(e)}')
    return 1 if a.mode == 'require' and status in ('lacking', 'could-not-read') else 0


def log_proof(pr, result, out):
    """The proof only warns, in either mode: whether it may block a merge is the owner's later decision."""
    kind, why = result['proof'], escape(result.get('reason') or '')
    if kind == 'fails-on-base':
        out(f'::notice::root-cause: #{pr} regression test {PROOF_TEXT[kind]}'
            + (' (load error: check that it fails for the cause)' if result.get('load_error') else ''))
    elif kind == 'passes-on-base':
        out(f'::warning::root-cause: #{pr} regression test {PROOF_TEXT[kind]}')
    elif kind == 'could-not-run':
        out(f'::warning::root-cause: #{pr} regression test {PROOF_TEXT[kind]}: {why}')
    out(f'root-cause: #{pr} proof {kind}' + (' (load error)' if result.get('load_error') else '')
        + (f' ({why})' if kind == 'skipped' else ''))
    if result.get('tail'):
        for line in pv.log_block(result['tail']):
            out(line)


def cli_rerun(a, env, gh, out, level):
    status, done, failed, left, reason = 'could-not-read', [], [], 0, ''
    try:
        (done, failed, left), status = rerun(gh, a.repo, int(a.issue), env.get('GITHUB_WORKFLOW_REF')), 'rerun'
    except Unclear as e:
        reason = str(e)
    except Exception as e:   # noqa: BLE001 - as in cli
        reason = f'unexpected error: {type(e).__name__}: {e}'
    for n, why, old in failed:
        out(f'::warning::root-cause: could not re-run the check of #{n}'
            + (' (its run is older than 30 days; its next push or edit runs it again)' if old else f': {escape(why)}'))
    if left:
        out(f'::warning::root-cause: {left} more open pull requests link issue #{a.issue} and were not re-run'
            f' (at most {MAX_RERUNS} are)')
    if status == 'rerun' and not done and any(not old for _, _, old in failed):
        status, reason = 'could-not-read', 'no run could be re-run'
    if status == 'could-not-read':
        out(f'::{level}::root-cause: could not re-run the checks for issue #{a.issue}: {escape(reason)}')
    out(f'root-cause: issue #{a.issue} changed; re-ran ' + (', '.join(f'#{n}' for n in done) or 'none')
        + (f'; failed {", ".join(f"#{n}" for n, _, _ in failed)}' if failed else ''))
    try:
        append(env.get('GITHUB_OUTPUT'), f'status={status}\nrerun={json.dumps(done)}\n'
               f'failed={json.dumps([n for n, _, _ in failed])}\n')
    except OSError as e:
        out(f'::{level}::root-cause: could not write the outputs: {escape(e)}')
    return 1 if a.mode == 'require' and status == 'could-not-read' else 0


if __name__ == '__main__':
    sys.exit(cli())
