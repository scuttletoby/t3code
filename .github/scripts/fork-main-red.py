#!/usr/bin/env python3
"""Red main: which merge turned main's post-merge check red, and is it a flake or a clash (#862 S6).

Fork tests' `main_red` and `main_red_issue` jobs (.github/workflows/fork-tests.yml), on a push to main only:

  find     main_red (actions, checks, contents: read): the failing test files of this red run, from the fork test
           records (fork-ci-tests.cjs: a record whose run failed), the failed jobs' failure annotations on a test
           file (Vitest's and the fork test runner's) and their logs' FAIL lines (Vitest puts its annotation on the
           top stack frame, often a helper and no test file, #3448), and the merges since L, the newest main commit whose push run
           passed `Main verified` (fork-tested-tree.py's lookup), on main's first-parent line. Writes PLAN.
  bisect   main_red, with no token (the tests are the merged code): runs only the failing files. One merge in the
           range: it is the culprit F. Several: bisects them to the first red merge F whose parent is green.
           L's run may have run no test, or only its change's (#3105), so L counts as green for a file only when
           that file runs green on it here; red there, the search goes back 1, 2, 4... merges before L to a commit
           where every failing file is green. Red as far back as the checkout goes: no merge is named. Then the failing files run once more on F: red again is a clash, green a flake. A file
           that does not exist at a commit cannot fail there. Writes the verdict to the step's output.
  issues   main_red_issue (issues: write; checks out this script and the known-flakes list only, runs no test):
           a clash files one issue per failing file, `Main red: <file> since #<PR>`, found again by that exact title;
           a flake not in .github/fork-known-flakes.json files one `Main flake: <file>` (the known-flakes route: an
           issue and a root fix, then its entry). A green run that passed `Main verified` closes every open Main red
           issue, with a comment linking it. Test names, PR titles and logs are data: in code spans and fences, never
           in a command or a title but the file's path, which must look like a test file path.

No failing test file (a build or setup failure, a lost runner) or no L names no culprit: a summary line, no issue.
A job that failed in a step but names no test file, or whose log is empty or unreadable, is named in that line.
The host conveyor queues one fix writer per culprit, `main-red-<sha12>`, from the open issue's marker (MARKER).

State: nothing is stored here but the issues. Runs again ("Re-run failed jobs"): the same range and verdict, and the
issue is found by its title, so nothing is filed twice. Stops half-way: an issue filed before the stop is found again
and the rest are filed by the next red push (whose range still starts at L). Old state: an open Main red issue on a
main that is green again is closed by the next verified push. Test: fork-main-red.test.py.
"""
import http.client, importlib.util, json, os, re, shlex, signal, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request

sys.dont_write_bytecode = True   # the bisect checks out other commits: no __pycache__ of this one left behind

HERE = os.path.dirname(os.path.abspath(__file__))
FOLLOWERS = re.compile(r'^(fork-ci-result|fork-full-result|Main red)\b')   # jobs that fail only because others did
TEST_FILE = re.compile(r'(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9_./+-]*\.test\.[A-Za-z]+')
ANSI = re.compile(r'\x1b\[[0-9;]*m')
LOG_TIME = re.compile(r'^\d{4}-\d\d-\d\dT\S+Z ')
VITEST_ROOT = re.compile(r'^ *RUN +v\S+ +(/\S+)')                                 # " RUN  v5.1.2 /work/packages/ssh"
VITEST_FAIL = re.compile(r'^ *FAIL +(?:.*? )??(\S+\.test\.[A-Za-z]+)(?: > (.+)| \[ .* \])?$')   # a project name first
RUNNER_FAIL = re.compile(r'^##\[error\](\S+) (?:.*? )??(?:failed \(exit [^)]*\)|timed out after \d+ s)(?:: (.+))?$')
LOST = 'lost communication with the server'   # GitHub's annotation on a job whose runner went away
SHA = re.compile(r'[0-9a-f]{40}')
SUBJECT_PR = re.compile(r'\(#(\d+)\)$|^Merge pull request #(\d+) ')
BOT = 'github-actions[bot]'
RED_PREFIX, FLAKE_PREFIX = 'Main red: ', 'Main flake: '
MARKER = '<!-- fork-main-red culprit={sha} pr={pr} -->'
MARKED = re.compile(r'<!-- fork-main-red culprit=[0-9a-f]{40} pr=\d* -->')
FLAKE_MARKER = '<!-- fork-main-flake -->'
MAX_FILES = 10          # failing files bisected (the rest are named in the summary only)
MAX_NAMES = 10          # failing test names kept per file
TIMEOUT = 900           # seconds for one run of one test file
TAIL, WIDTH = 40, 300   # log lines kept per file, characters per line
OTHER = 10              # merges before F that touched the test or a file it imports, named in the issue
ISSUE_PAGES = 10        # pages of 100 open issues read to find one again
# The tests run the merged code: no token, and none of the runner's files that change later steps or outputs.
HIDDEN_ENV = re.compile(r'TOKEN|SECRET|PASSWORD|^ACTIONS_|^GITHUB_(?:ENV|PATH|OUTPUT|STATE|STEP_SUMMARY)$', re.I)
# A change to these between two commits the bisect runs needs a new install of the workspace (INSTALL).
DEPS = re.compile(r'(^|/)package\.json$|^pnpm-lock\.yaml$|^pnpm-workspace\.yaml$|^\.npmrc$|^patches/')
IMPORT = re.compile(r'''(?:from|import|require\()\s*['"](\.{1,2}/[^'"]+)['"]''')
JS_EXT = ('', '.ts', '.tsx', '.js', '.mjs', '.cjs', '/index.ts', '/index.tsx', '/index.js')


def summary(line):
    with open(os.environ.get('GITHUB_STEP_SUMMARY') or os.devnull, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def output(**values):
    with open(os.environ.get('GITHUB_OUTPUT') or os.devnull, 'a', encoding='utf-8') as f:
        for k, v in values.items():
            f.write(f'{k}={v}\n')


class GitHub:
    def __init__(self, token, repo, api):
        self.token, self.repo, self.api = token, repo, api.rstrip('/')

    def call(self, method, path, body=None):
        req = urllib.request.Request(f'{self.api}/repos/{self.repo}/{path}', method=method,
                                     data=None if body is None else json.dumps(body).encode(), headers={
                                         'Accept': 'application/vnd.github+json', 'User-Agent': 'fork-main-red',
                                         'Authorization': f'Bearer {self.token}'})
        with urllib.request.urlopen(req, timeout=20) as r:
            text = r.read()
            return json.loads(text) if text else None

    def get(self, path):
        return self.call('GET', path)

    def log(self, job_id):
        """A job's log; a blip gets two more tries."""
        req = urllib.request.Request(f'{self.api}/repos/{self.repo}/actions/jobs/{job_id}/logs',
                                     headers={'User-Agent': 'fork-main-red'})
        req.add_unredirected_header('Authorization', f'Bearer {self.token}')   # not for the storage host it redirects to
        for left in (2, 1, 0):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.read().decode('utf-8', 'replace')
            except (OSError, http.client.HTTPException) as e:
                if not left or (isinstance(e, urllib.error.HTTPError) and e.code in (404, 410)):
                    raise
                time.sleep(5)


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, timeout=120,
                          check=True).stdout.strip()


def tested_tree():
    spec = importlib.util.spec_from_file_location('fork_tested_tree', os.path.join(HERE, 'fork-tested-tree.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def is_test_file(path):
    return isinstance(path, str) and bool(TEST_FILE.fullmatch(path))


# --- find -----------------------------------------------------------------------------------------------------------

def record_failures(folder, run_id, attempt):
    """{test file: []} of every fork test record of this run and attempt whose run failed (fork-ci-tests.cjs)."""
    found = {}
    for root, _, files in os.walk(folder or ''):
        for name in sorted(files):
            try:
                with open(os.path.join(root, name), encoding='utf-8') as f:
                    body = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(body, dict) or body.get('v') != 1 or str(body.get('run_id')) != str(run_id) \
                    or body.get('run_attempt') != attempt or not isinstance(body.get('results'), list):
                continue
            for row in body['results']:
                if isinstance(row, dict) and is_test_file(row.get('test')) and (
                        row.get('status') != 0 or (isinstance(row.get('failed'), int) and row['failed'] > 0)):
                    found.setdefault(row['test'], [])
    return found


def add_failure(found, file, name):
    names = found.setdefault(file, [])
    if name and name[:WIDTH] not in names and len(names) < MAX_NAMES:
        names.append(name[:WIDTH])


def annotation_failures(notes, found):
    """Adds the test files that a failed job's failure annotations are on to {test file: [test names]}."""
    for note in notes:
        path = note.get('path') or ''
        if not is_test_file(path):
            continue
        _, _, name = str(note.get('title') or '').strip().partition(' > ')   # Vitest: "src/x.test.ts > describe > test"
        if not name:   # the fork test runner: "<file> failed (exit N): Class.test_a, Class.test_b"
            m = re.search(r' (?:failed \(exit [^)]*\)|timed out after \d+ s): (.+)$',
                          str(note.get('message') or '').split('\n')[0])
            name = m[1] if m else ''
        add_failure(found, path, name)


def in_package(root, file, tree):
    """The repository path of `file`, which Vitest names from `root`, a package's absolute path on the runner."""
    parts = root.strip('/').split('/')
    for i in range(len(parts) + 1):
        path = '/'.join([*parts[i:], file])
        if path in tree:
            return path
    return None


def log_failures(text, notes, tree, found):
    """Adds the test files a failed job's log names as failed to `found`. Returns [(file, [paths])] of those that are
    in no package of this commit, or in several that the log cannot tell apart (packages tested at the same time)."""
    unclear, seen, group = {}, [], []   # the packages tested so far, and since the last log group began
    for line in text.splitlines():
        line = LOG_TIME.sub('', ANSI.sub('', line)).rstrip()
        if line.startswith('##[group]'):
            group = []
        elif m := VITEST_ROOT.match(line):
            seen.append(m[1])
            group.append(m[1])
        elif (m := RUNNER_FAIL.match(line)) and is_test_file(m[1]) and m[1] in tree:
            add_failure(found, m[1], m[2])
        elif (m := VITEST_FAIL.match(line)) and is_test_file(m[1]):
            paths = []
            for roots in (group, seen):
                paths = paths or sorted({p for p in (in_package(r, m[1], tree) for r in roots) if p})
            if len(paths) > 1:   # the failure's annotation is on a file of its package
                at = [str(n.get('path')) for n in notes if m[1] in str(n.get('title') or '').split(' > ')[0].split()]
                near = [p for p in paths if any(a.startswith(p[:-len(m[1])]) for a in at)]
                paths = near if len(near) == 1 else paths
            if len(paths) == 1:
                add_failure(found, paths[0], m[2])
            else:
                unclear[m[1]] = paths
    return list(unclear.items())


def job_failures(api, run_id, attempt, tree):
    """({test file: [test names]}, [what could not be told]) of this run's failed jobs (the followers left out)."""
    jobs = api.get(f'actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100')
    jobs = jobs.get('jobs') if isinstance(jobs, dict) else None
    if not isinstance(jobs, list):
        raise ValueError(f'the job list of run {run_id} is unreadable')
    found, unknown = {}, []
    for job in jobs:
        if not isinstance(job, dict) or job.get('conclusion') not in ('failure', 'timed_out') \
                or FOLLOWERS.match(str(job.get('name') or '')) or not isinstance(job.get('id'), int):
            continue
        name = job.get('name')
        notes = api.get(f'check-runs/{job["id"]}/annotations?per_page=100')
        notes = [n for n in (notes if isinstance(notes, list) else [])
                 if isinstance(n, dict) and n.get('annotation_level') == 'failure']
        mine, unclear, unread = {}, [], None
        annotation_failures(notes, mine)
        try:
            text = api.log(job['id'])
            if text.strip():
                unclear = log_failures(text, notes, tree, mine)
            else:
                unread = 'is empty'
        except (OSError, http.client.HTTPException) as e:
            unread = f'could not be read ({type(e).__name__}: {e})'
        for file, names in mine.items():
            found.setdefault(file, [])
            for test in names:
                add_failure(found, file, test)
        step = next((s.get('name') for s in job.get('steps') or [] if s.get('conclusion') in ('failure', 'timed_out')),
                    None)
        how = f'failed in its step `{step}`' if step else 'timed out' if job['conclusion'] == 'timed_out' else None
        if any(LOST in str(n.get('message') or '') for n in notes):
            how = None
        for file, paths in unclear:
            unknown.append(f'`{name}` failed in `{file}`, which is in '
                           + (f'several packages ({", ".join(f"`{p}`" for p in paths)})' if paths else
                              'no package of this commit'))
        if how and unread:
            unknown.append(f'`{name}` {how} and its log {unread}')
        elif how and not mine and not unclear:
            unknown.append(f'`{name}` {how} and its log names no test file')
    return found, unknown


def verified_base(env, api, ftt):
    """(L, run) the newest push run of main that passed `Main verified`, not this run; (None, why) when none."""
    runs = api.get(f'actions/workflows/{os.path.basename(ftt.WORKFLOW)}/runs?'
                   + urllib.parse.urlencode({'status': 'success', 'per_page': 100, 'exclude_pull_requests': 'true'}))
    runs = runs.get('workflow_runs') if isinstance(runs, dict) else None
    if not isinstance(runs, list):
        return None, 'the run list is unreadable'
    for run in ftt.pushes(runs, env.get('GITHUB_REPOSITORY', ''), int(env['RUN_ID']))[:ftt.MAX_BASE_READS]:
        if ftt.is_verified(api, run):
            return run['head_sha'], run
    return None, f'no verified push run among the newest {ftt.MAX_BASE_READS} green ones'


def merge_of(sha, subject):
    m = SUBJECT_PR.search(subject)
    pr = int(m[1] or m[2]) if m else None
    title = re.sub(r'\s*\(#\d+\)$', '', subject) if m and m[1] else subject
    return {'sha': sha, 'pr': pr, 'title': title[:WIDTH]}


def find(env, api, records, rev_parse=git, ftt=None):
    """The plan: {'files': {file: [names]}, 'since', 'since_run', 'merges' (oldest first), 'earlier' (`since` and the
    merges before it, newest first, as far as the checkout goes), 'unknown' (what job_failures
    could not tell), 'why'}."""
    ftt = ftt or tested_tree()
    run_id, attempt, sha = int(env['RUN_ID']), int(env.get('RUN_ATTEMPT') or 1), env['SHA']
    tree = set(rev_parse('ls-tree', '-r', '--name-only', sha).splitlines())
    files, unknown = job_failures(api, run_id, attempt, tree)
    for file in record_failures(records, run_id, attempt):
        files.setdefault(file, [])
    plan = {'files': dict(sorted(files.items())), 'since': None, 'since_run': None, 'merges': [], 'sha': sha,
            'unknown': unknown}
    if not files and unknown:
        plan['why'] = 'no failing test file was found, which does not mean that no test failed; no merge is named'
        return plan
    if not files:
        plan['why'] = ('no failing test file in this run (a build or setup step failed, or a runner was lost), so no '
                       'merge is named')
        return plan
    since, run = verified_base(env, api, ftt)
    if since is None:
        plan['why'] = f'{run}, so the merges to bisect are unknown and none is named'
        return plan
    line = rev_parse('rev-list', '--first-parent', f'--max-count={ftt.MAX_RANGE_COMMITS + 1}', sha).split()
    if since not in line:
        plan['why'] = (f'{since[:12]}, the newest verified commit, is not on main\'s first-parent line within '
                       f'{ftt.MAX_RANGE_COMMITS} commits, so no merge is named')
        return plan
    merges = []
    for c in reversed(line[:line.index(since)]):
        merges.append(merge_of(c, rev_parse('log', '-1', '--format=%s', c)))
    log = rev_parse('log', '--first-parent', f'--max-count={ftt.MAX_RANGE_COMMITS + 1}', '--format=%H%x09%s', since)
    earlier = [merge_of(*row.split('\t', 1)) for row in log.splitlines() if '\t' in row]
    plan.update(since=since, since_run=run.get('html_url', ''), merges=merges, earlier=earlier,
                why=f'{len(merges)} merges since {since[:12]}')
    return plan


def find_main(env, api, **kw):
    try:
        plan = find(env, api, env.get('RECORDS', ''), **kw)
    except Exception as e:   # no plan: no culprit is named, never a false one
        plan = {'files': {}, 'since': None, 'merges': [], 'why': f'the lookup failed ({type(e).__name__}: {e})'}
    with open(env['PLAN'], 'w', encoding='utf-8') as f:
        json.dump(plan, f)
    files = list(plan['files'])
    output(bisect='true' if files and plan['merges'] else 'false',
           node='true' if any(not f.endswith(('.py', '.sh')) for f in files) else 'false',
           python='true' if any(f.endswith('.py') for f in files) else 'false',
           browser='true' if any('.browser.test.' in f for f in files) else 'false')
    line = (f'Main red: {len(files)} failing test files ({", ".join(f"`{f}`" for f in files[:5])}'
            f'{", …" if len(files) > 5 else ""}); {plan["why"]}.')
    line += ''.join(f' {u}.' for u in plan.get('unknown') or [])
    print(line)
    summary(line)
    return 0


# --- bisect ---------------------------------------------------------------------------------------------------------

def command_for(file):
    q = shlex.quote(file)
    if file.endswith('.py'):
        return f'python3 {q}'
    if file.endswith('.sh'):
        return f'bash {q}'
    if file.startswith(('.github/', 'fork-ci/', 'fork-kit/')):
        return f'node --test {q}'
    return f'vp test run {q}'


def tail(text):
    lines = (text or '').rstrip('\n').split('\n')
    return '\n'.join(line[:WIDTH] for line in lines[-TAIL:])


class Checkout:
    """Runs test files on a commit of the workspace's checkout: `git checkout` of that commit, a new install
    (INSTALL) when the workspace's dependency files differ from the installed commit's, then each file by its kind."""

    def __init__(self, path, install, env):
        self.path, self.install, self.installed = path, install, None
        self.env = {**{k: v for k, v in env.items() if not HIDDEN_ENV.search(k)}, 'PYTHONDONTWRITEBYTECODE': '1'}

    def git(self, *args):
        return git(*args, cwd=self.path)

    def shell(self, line, timeout):
        p = subprocess.Popen(['bash', '-c', line], cwd=self.path, env=self.env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace',
                             start_new_session=True)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            out, _ = p.communicate()
            return 124, (out or '') + f'\n(stopped after {timeout} s)'
        return p.returncode, out

    def run(self, sha, files):
        """{file: (exit code, log tail)} for each file that exists at `sha` (one that does not cannot fail)."""
        if self.installed is None:
            self.installed = self.git('rev-parse', 'HEAD')
        self.git('checkout', '-q', '-f', '--detach', sha)
        self.git('clean', '-fdq', '-e', 'node_modules')
        changed = self.git('diff', '--name-only', '--no-renames', self.installed, sha).splitlines()
        if self.install and any(DEPS.search(p) for p in changed):
            code, out = self.shell(self.install, TIMEOUT)
            if code:
                raise RuntimeError(f'the install on {sha[:12]} failed (exit {code}): {tail(out)[-500:]}')
            self.installed = sha
        present = set(self.git('ls-tree', '-r', '--name-only', sha, '--', *files).splitlines())
        return {f: self.shell(command_for(f), TIMEOUT) for f in files if f in present}


def red_of(results):
    return sorted(f for f, (code, _) in results.items() if code != 0)


def bisect(plan, run):
    """The verdict from the plan and run(sha, files) -> {file: (code, log)}: {'kind': 'clash' | 'flake' | 'none',
    'culprit', 'files', 'names', 'logs', 'steps', 'since', 'why'}."""
    files = list(plan['files'])[:MAX_FILES]
    merges = plan.get('merges') or []
    base = {'since': plan.get('since'), 'since_run': plan.get('since_run'), 'steps': []}
    earlier = plan.get('earlier') or []
    if not files or not merges or not earlier:
        return {**base, 'kind': 'none', 'why': plan.get('why') or 'nothing to bisect'}
    steps = base['steps']
    since = len(earlier) - 1
    merges = earlier[::-1] + merges   # oldest first; merges[since] is L
    lo, hi, back = since, len(merges) - 1, 1   # merges[hi] red (this push, by its run); lo: green only once it ran so
    while True:
        red = red_of(run(merges[lo]['sha'], files))
        steps.append({'sha': merges[lo]['sha'], 'red': red})
        if not red:
            break
        if lo == 0:
            return {**base, 'kind': 'none', 'why': f'{", ".join(red)} is red as far back as {merges[0]["sha"][:12]}, '
                                                   'the oldest commit read, so no merge is named'}
        lo, hi, back = max(lo - back, 0), lo, back * 2
    while hi - lo > 1:
        mid = (lo + hi) // 2
        red = red_of(run(merges[mid]['sha'], files))
        steps.append({'sha': merges[mid]['sha'], 'red': red})
        if red:
            hi = mid
        else:
            lo = mid
    culprit = merges[hi]
    again = run(culprit['sha'], files)
    red = red_of(again)
    steps.append({'sha': culprit['sha'], 'red': red, 'again': True})
    kind = 'clash' if red else 'flake'
    keep = red if red else files
    return {**base, 'kind': kind, 'culprit': culprit, 'files': keep, 'before_since': hi <= since,
            'names': {f: plan['files'].get(f, []) for f in keep},
            'logs': {f: tail(again[f][1]) for f in keep if f in again},
            'why': (f'red again on {culprit["sha"][:12]}, whose parent is green: a clash' if red else
                    f'green on {culprit["sha"][:12]} the second time: a flake')}


def imports_of(path, sha, show):
    """The files a JS/TS test imports by a relative path (one level), at `sha`."""
    try:
        text = show(f'{sha}:{path}')
    except subprocess.CalledProcessError:
        return []
    out = []
    for spec in IMPORT.findall(text):
        base = os.path.normpath(os.path.join(os.path.dirname(path), spec))
        for ext in JS_EXT:
            candidate = base + ext
            try:
                show(f'{sha}:{candidate}')
            except subprocess.CalledProcessError:
                continue
            out.append(candidate)
            break
    return sorted(set(out))


def other_side(verdict, rev_parse):
    """{file: [merges]}: the newest first-parent merges before the culprit that touched the test or a file it imports."""
    sha = verdict['culprit']['sha']
    out = {}
    for f in verdict['files']:
        paths = [f, *imports_of(f, sha, lambda spec: rev_parse('show', spec))]
        log = rev_parse('log', '--first-parent', f'--max-count={OTHER}', '--format=%H%x09%s', f'{sha}^', '--', *paths)
        out[f] = [merge_of(*line.split('\t', 1)) for line in log.splitlines() if '\t' in line]
    return out


def bisect_main(env, run=None, rev_parse=git):
    with open(env['PLAN'], encoding='utf-8') as f:
        plan = json.load(f)
    try:
        if run is None:
            checkout = Checkout(env.get('GITHUB_WORKSPACE') or '.', env.get('INSTALL', ''), env)
            run = checkout.run
        verdict = bisect(plan, run)
        if verdict['kind'] == 'clash':
            verdict['other'] = other_side(verdict, rev_parse)
    except Exception as e:   # nothing proven: no culprit
        verdict = {'kind': 'none', 'why': f'the bisect failed ({type(e).__name__}: {e})', 'steps': []}
    verdict['run_url'] = env.get('RUN_URL', '')
    verdict['sha'] = plan.get('sha') or env.get('SHA', '')
    output(verdict=json.dumps(verdict, separators=(',', ':')))
    culprit = verdict.get('culprit') or {}
    line = (f'Main red: {verdict["kind"]}'
            + (f', merge `{culprit["sha"][:12]}` (#{culprit.get("pr")})' if culprit else '')
            + f': {verdict["why"]}.')
    print(line)
    summary(line)
    return 0


# --- issues ---------------------------------------------------------------------------------------------------------

def code(text):
    """Inline code that holds any text: no backtick or line break left to end it early."""
    return '`' + re.sub(r'[`\r\n]+', "'", str(text)).strip() + '`'


def fence(text):
    run = max((len(m) for m in re.findall(r'~+', text)), default=0)
    mark = '~' * max(4, run + 1)
    return f'{mark}text\n{text}\n{mark}'


def open_issues(api):
    """The open issues the workflow's token opened (not pull requests)."""
    out = []
    for page in range(1, ISSUE_PAGES + 1):
        got = api.get('issues?' + urllib.parse.urlencode(
            {'state': 'open', 'creator': BOT, 'per_page': 100, 'page': page}))
        if not isinstance(got, list):
            raise ValueError('the issue list is unreadable')
        out += [i for i in got if isinstance(i, dict) and 'pull_request' not in i and isinstance(i.get('number'), int)]
        if len(got) < 100:
            return out
    return out


def red_title(file, culprit):
    return f'{RED_PREFIX}{file} since ' + (f'#{culprit["pr"]}' if culprit.get('pr') else culprit['sha'][:12])


def red_body(verdict, file):
    c = verdict['culprit']
    names = verdict.get('names', {}).get(file) or []
    lines = [
        f'Main\'s post-merge check is red on {code(file)} since '
        + (f'#{c["pr"]} ({code(c["title"])})' if c.get('pr') else code(c['title']))
        + f', merged as {c["sha"]}.', '',
        f'- Red run: {verdict.get("run_url") or "unknown"}, on {verdict.get("sha", "")}.',
        f'- Last verified main commit: {verdict.get("since")} ({verdict.get("since_run") or "its run"})'
        + ('; it did not run this file, which is red there too.' if verdict.get('before_since') else '.'),
        '- Failing: ' + (', '.join(code(n) for n in names) if names else 'the whole file') + '.',
        f'- Bisect: {len([s for s in verdict.get("steps", []) if not s.get("again")])} steps; the merge before it is '
        'green, and the file ran red again on it, so this is a clash, not a flake.',
    ]
    other = (verdict.get('other') or {}).get(file) or []
    if other:
        lines += ['', 'The newest merges before it that touched the test or a file it imports directly:']
        lines += [f'- {m["sha"][:12]} ' + (f'#{m["pr"]} ' if m.get('pr') else '') + code(m['title']) for m in other]
    log = (verdict.get('logs') or {}).get(file)
    if log:
        lines += ['', f'The file run again on {c["sha"][:12]} (its last lines):', '', fence(log)]
    lines += ['', 'Fix it forward through this issue (#862). The next push to main whose post-merge check passes '
                  '(`Main verified`) closes it.', '', MARKER.format(sha=c['sha'], pr=c.get('pr') or '')]
    return '\n'.join(lines)


def flake_body(verdict, file):
    c = verdict['culprit']
    names = verdict.get('names', {}).get(file) or []
    return '\n'.join([
        f'{code(file)} failed in main\'s post-merge check, then passed when run again on {c["sha"]}: a flake, not a '
        'clash, so no merge is blamed.', '',
        f'- Red run: {verdict.get("run_url") or "unknown"}, on {verdict.get("sha", "")}.',
        '- Failing: ' + (', '.join(code(n) for n in names) if names else 'the whole file') + '.', '',
        'Known-flakes route: list it in `.github/fork-known-flakes.json` with this issue, and fix its root cause '
        'through this issue.', '', FLAKE_MARKER])


def valid_verdict(v):
    """The verdict when it has the shape the bisect writes (it ran beside the merged code: data, checked), else None."""
    if not isinstance(v, dict) or v.get('kind') not in ('clash', 'flake'):
        return None
    c = v.get('culprit')
    if not isinstance(c, dict) or not SHA.fullmatch(str(c.get('sha', ''))) \
            or not (c.get('pr') is None or (type(c['pr']) is int and c['pr'] > 0)) or not isinstance(c.get('title'), str):
        return None
    files = v.get('files')
    if not isinstance(files, list) or not files or not all(is_test_file(f) for f in files):
        return None
    return v


def issues(env, api, flakes):
    """Files or closes the issues: (lines for the summary)."""
    result, verified, run_url = env.get('RESULT', ''), env.get('VERIFIED', ''), env.get('RUN_URL', '')
    said = []
    if result == 'success' and verified:
        for issue in open_issues(api):
            if str(issue.get('title', '')).startswith(RED_PREFIX) and MARKED.search(str(issue.get('body') or '')):
                api.call('POST', f'issues/{issue["number"]}/comments', {
                    'body': f'Main is green again: {run_url} passed its post-merge check (`Main verified`) on '
                            f'{env.get("SHA", "")}. Closing.'})
                api.call('PATCH', f'issues/{issue["number"]}', {'state': 'closed', 'state_reason': 'completed'})
                said.append(f'closed #{issue["number"]} (main is green again)')
        return said or ['no open Main red issue to close']
    try:
        verdict = valid_verdict(json.loads(env.get('VERDICT') or 'null'))
    except ValueError:
        verdict = None
    if verdict is None:
        return ['no clash or flake to file (see the Main red job)']
    titles = {i.get('title'): i['number'] for i in open_issues(api)}
    for file in verdict['files']:
        if verdict['kind'] == 'clash':
            title, body = red_title(file, verdict['culprit']), red_body(verdict, file)
        elif file in flakes:
            said.append(f'{file}: a known flake (#{flakes[file]}), no new issue')
            continue
        else:
            title, body = FLAKE_PREFIX + file, flake_body(verdict, file)
        if title in titles:
            said.append(f'{title}: already open as #{titles[title]}')
            continue
        made = api.call('POST', 'issues', {'title': title, 'body': body})
        titles[title] = made.get('number') if isinstance(made, dict) else None
        said.append(f'{title}: opened #{titles[title]}')
    return said


def known_flakes(path):
    try:
        with open(path, encoding='utf-8') as f:
            entries = json.load(f).get('flakes') or []
    except (OSError, ValueError, AttributeError):
        return {}
    return {e['test']: e.get('issue') for e in entries if isinstance(e, dict) and isinstance(e.get('test'), str)}


def issues_main(env, api):
    for line in issues(env, api, known_flakes(os.path.join(HERE, '..', 'fork-known-flakes.json'))):
        print(line)
        summary(f'Main red issue: {line}.')
    return 0


def main():
    env = os.environ
    command = sys.argv[1:]
    if command in (['find'], ['issues']):
        api = GitHub(env.get('GH_TOKEN', ''), env.get('GITHUB_REPOSITORY', ''),
                     env.get('GITHUB_API_URL') or 'https://api.github.com')
        return (find_main if command == ['find'] else issues_main)(env, api)
    if command == ['bisect']:
        return bisect_main(env)
    print(f'::error::usage: {sys.argv[0]} find|bisect|issues')
    return 1


if __name__ == '__main__':
    sys.exit(main())
