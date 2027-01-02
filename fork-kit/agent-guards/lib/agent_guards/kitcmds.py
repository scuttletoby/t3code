"""Ready-made commands agents would otherwise rebuild as long pipelines, each costing several turns (COMMANDS.md):
fork-ci-why (why a pull request's required checks fail), fork-clone (a blob-less clone with its dependencies),
fork-precheck (format, lint and test what a change touches), fork-quickfix (format a pull request's changed files and
push them). Python 3 standard library only; each command's
`main(argv)` returns its exit code. Tests: fork-kit/agent-guards/tests/kitcmds.test.py."""
import fcntl, filecmp, hashlib, importlib.util, json, os, re, shlex, shutil, subprocess, sys, tempfile, time
import urllib.parse

from agent_guards import facts

GH = 'gh'        # tests point these at stand-ins
GIT = 'git'
# A git command that still moves data is never ended by the clock (#1891): over http git gives up by itself after
# STALL_SECONDS with under 1 kB/s (a person's own GIT_HTTP_LOW_SPEED_* wins).
STALL_SECONDS = 300


def _run(cmd, cwd=None, timeout=None, capture=True, env=None):
    """(exit code, stdout, stderr); a command that is missing or does not finish in time is exit 127 or 124. env: added
    to the environment."""
    try:
        env = {'GIT_HTTP_LOW_SPEED_LIMIT': '1000', 'GIT_HTTP_LOW_SPEED_TIME': str(STALL_SECONDS), **os.environ,
               **(env or {})}
        r = subprocess.run(cmd, cwd=cwd, timeout=timeout, text=True, errors='replace', env=env,
                           stdout=subprocess.PIPE if capture else None, stderr=subprocess.PIPE if capture else None)
        return r.returncode, r.stdout or '', r.stderr or ''
    except FileNotFoundError:
        return 127, '', f'{cmd[0]}: not found'
    except subprocess.TimeoutExpired:
        return 124, '', f'{cmd[0]}: no answer within {timeout} s'


def _say(prog, text, err=False):
    print(f'{prog}: {text}', file=sys.stderr if err else sys.stdout, flush=True)


# A fork check has no time limit (#1891), but is never silent (#1892): it is named when it starts, said to be still
# running once a minute, and past CHECK_STUCK (the old limit; seconds in CI) a warning says it may be stuck. It goes on.
CHECK_EVERY, CHECK_STUCK = 60, 900


def _run_check(prog, name, cmd, cwd, every=None, stuck=None):
    """_run for one fork check, with its output captured as _run's: (exit code, stdout, stderr)."""
    every, stuck = every or CHECK_EVERY, stuck or CHECK_STUCK
    _say(prog, f'running the {name} check')
    env = {'GIT_HTTP_LOW_SPEED_LIMIT': '1000', 'GIT_HTTP_LOW_SPEED_TIME': str(STALL_SECONDS), **os.environ}
    try:
        p = subprocess.Popen(cmd, cwd=cwd, text=True, errors='replace', env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
    except FileNotFoundError:
        return 127, '', f'{cmd[0]}: not found'
    start, warned = time.monotonic(), False
    try:
        while True:
            try:
                out, err = p.communicate(timeout=every)     # retried: no output is lost
                return p.returncode, out or '', err or ''
            except subprocess.TimeoutExpired:
                ran = time.monotonic() - start
                if ran >= stuck and not warned:
                    warned = True
                    _say(prog, f'WARNING: the {name} check has run {ran / 60:.0f} min (pid {p.pid}) and takes seconds '
                               'in CI: it may be stuck. It goes on; Ctrl-C stops fork-precheck', err=True)
                else:
                    _say(prog, f'the {name} check is still running ({ran / 60:.0f} min)')
    except BaseException:
        p.kill()
        p.wait()
        raise


# fork-ci-why ----------------------------------------------------------------------------------------------------

ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07')
STAMP = re.compile(r'^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?')
# What counts as an error line in a job log: GitHub's own error annotations, and the words test runners, linters,
# compilers and shells print for a failure. Group markers, lines that only say "0 errors" and passing tests' lines
# (✔ ... error) are not.
ERROR = re.compile(r'##\[error\]|\b(?:error|ERROR|Error|FAIL(?:ED|URE)?|Failed|failed|fatal|Traceback|panicked)\b'
                   r'|AssertionError|✖|✗|×|\bnot ok\b|exit (?:code|status) [1-9]')
NOT_ERROR = re.compile(r'\b0 (?:errors?|failed|failures?)\b|^##\[(?:group|endgroup)\]|--no-error-on|^\s*[✔✓√]')
JOB_LINK = re.compile(r'^https://[^/]+/([^/]+/[^/]+)/actions/runs/\d+/job/(\d+)')
FORK_REPO = 'scuttletoby/t3code'   # the fork: gh is always told the repository (its own pick may be another remote)
CI_WHY_USAGE = """usage: fork-ci-why PR [-R OWNER/REPO] [--all] [--lines N]

The pull request is read from OWNER/REPO, by default the fork (""" + FORK_REPO + """), never from the repository gh
would pick; its URL is the first line printed. For each failing required check on the pull request's head: its
name, its job link, and only the error lines of its job log (ANSI colours and timestamps stripped; at most N lines a
job, 40 by default). A check that is not an Actions job (a status or an app's check) is its name and link alone.
Required: the base branch's rules and branch protection; --all: every failing check, required or not (also used, with
a note, when no required check can be read). Exit 0: none failing; 1: failing checks shown; 2: a wrong call or gh
failed."""


def clean_log(text):
    return [STAMP.sub('', ANSI.sub('', line)).rstrip() for line in text.splitlines()]


def error_lines(lines, limit):
    """(the error lines, at most `limit`, consecutive repeats once; how many more there were)."""
    found = []
    for line in lines:
        if ERROR.search(line) and not NOT_ERROR.search(line):
            line = line.replace('##[error]', '').strip()
            if line and (not found or found[-1] != line):
                found.append(line)
    return found[:limit], max(0, len(found) - limit)


FAILED = {'FAILURE', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'ERROR'}
PR_URL = re.compile(r'^https://[^/]+/([^/]+/[^/]+)/pull/\d+')


def _check(item):
    """One statusCheckRollup item as {name, workflow, link, bucket}: a check run (name, status, conclusion,
    detailsUrl) or a commit status (context, state, targetUrl)."""
    if item.get('__typename') == 'StatusContext' or 'context' in item:
        state = (item.get('state') or '').upper()
        bucket = 'fail' if state in FAILED else 'pending' if state in ('PENDING', 'EXPECTED', '') else 'pass'
        return {'name': item.get('context') or '?', 'workflow': '', 'link': item.get('targetUrl') or '',
                'bucket': bucket}
    conclusion = (item.get('conclusion') or '').upper()
    if (item.get('status') or '').upper() != 'COMPLETED':
        bucket = 'pending'
    else:
        bucket = ('cancel' if conclusion == 'CANCELLED' else 'fail') if conclusion in FAILED else 'pass'
    return {'name': item.get('name') or '?', 'workflow': item.get('workflowName') or '',
            'link': item.get('detailsUrl') or '', 'bucket': bucket}


def _required(repo, base):
    """The status check names the base branch's rules and branch protection require ([] when none can be read)."""
    names = []
    code, out, _ = _run([GH, 'api', f'repos/{repo}/rules/branches/{base}'], timeout=60)
    try:
        for rule in json.loads(out) if code == 0 else []:
            if rule.get('type') == 'required_status_checks':
                names += [c.get('context') for c in rule.get('parameters', {}).get('required_status_checks', [])]
    except (ValueError, AttributeError, TypeError):
        pass
    code, out, _ = _run([GH, 'api', f'repos/{repo}/branches/{base}/protection/required_status_checks'], timeout=60)
    try:
        names += json.loads(out).get('contexts', []) if code == 0 else []
    except (ValueError, AttributeError):
        pass
    return sorted({n for n in names if n})


def ci_why(argv):
    prog = 'fork-ci-why'
    args, repo, every, limit = list(argv), None, False, 40
    if not args or args[0] in ('-h', '--help'):
        print(CI_WHY_USAGE)
        return 0 if args else 2
    pr = None
    while args:
        a = args.pop(0)
        if a == '-R' and args:
            repo = args.pop(0)
        elif a == '--all':
            every = True
        elif a == '--lines' and args and args[0].isdigit() and int(args[0]) > 0:
            limit = int(args.pop(0))
        elif pr is None and not a.startswith('-'):
            pr = a
        else:
            print(CI_WHY_USAGE, file=sys.stderr)
            return 2
    if pr is None:
        print(CI_WHY_USAGE, file=sys.stderr)
        return 2
    repo = repo or FORK_REPO
    code, out, err = _run([GH, 'pr', 'view', str(pr), '--json', 'url,baseRefName,statusCheckRollup', '-R', repo],
                          timeout=60)
    try:
        view = json.loads(out)
        checks = [_check(i) for i in view.get('statusCheckRollup') or []]
        m = PR_URL.match(view.get('url') or '')
        repo = m[1] if m else repo
    except (ValueError, AttributeError):
        _say(prog, f'cannot read the checks of {pr} in {repo}: {(err or out).strip()[:300] or f"gh exit {code}"}',
             err=True)
        return 2
    _say(prog, f'PR {view.get("url") or f"{pr} in {repo}"}')
    missing = []
    if not every:
        required = _required(repo, view.get('baseRefName') or '') if repo else []
        if required:
            reported = {c['name'] for c in checks}
            missing = [n for n in required if n not in reported]
            checks = [c for c in checks if c['name'] in required]
        else:
            _say(prog, 'note: no required check can be read for the base branch: every failing check is shown')
            every = True
    failing = [c for c in checks if c['bucket'] in ('fail', 'cancel')]
    pending = sum(1 for c in checks if c['bucket'] == 'pending') + len(missing)
    kind = 'check' if every else 'required check'
    if missing:
        _say(prog, f'not reported yet (required): {", ".join(missing)}')
    if not failing:
        _say(prog, f'no failing {kind} ({len(checks) + len(missing)} {kind}s, {pending} pending)')
        return 0
    for c in failing:
        link = c['link']
        what = 'cancelled' if c['bucket'] == 'cancel' else 'failed'
        flow = f' ({c["workflow"]})' if c['workflow'] else ''
        print(f'{what.upper()} {c["name"]}{flow}: {link or "no link"}')
        m = JOB_LINK.match(link)
        if not m:
            print('  not an Actions job: no log to read here')
            continue
        code, out, err = _run([GH, 'api', f'repos/{m[1]}/actions/jobs/{m[2]}/logs'], timeout=120)
        if code != 0:
            print(f'  the job log cannot be read: {(err or out).strip()[:200]}')
            continue
        lines = clean_log(out)
        found, more = error_lines(lines, limit)
        if not found:
            print('  no error line found; the log\'s last lines:')
            found = [ln for ln in lines if ln.strip()][-15:]
        for line in found:
            print(f'  {line[:400]}')
        if more:
            print(f'  +{more} more error lines (--lines N shows more)')
    _say(prog, f'{len(failing)} failing {kind}(s) of {len(checks) + len(missing)}, {pending} pending')
    return 1


# fork-clone -----------------------------------------------------------------------------------------------------

NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
PENDING = 'fork-clone-pending'    # in the clone's .git: written before the install, removed once it finished
INSTALLED = 'fork-clone-installed'   # in the clone's .git: the sha256 of the pnpm-lock.yaml last installed
LOCK = 'pnpm-lock.yaml'
CLONE_USAGE = """usage: fork-clone NAME [BRANCH] [--repo URL] [--into DIR]

A blob-less clone (file contents download on demand) at DIR/NAME; DIR is $FORK_WORK_DIR, else ~/work. The repository
is URL, else $FORK_CLONE_REPO, else the origin of the checkout you are in. BRANCH: checked out when the remote has it,
else made from the remote's default branch. With a pnpm-lock.yaml: when another clone in DIR has the same lockfile
and its own installed node_modules, the install is offline from the package store those use (seconds); else one
install, with vp, else pnpm, else corepack's pnpm. Run again: a clone of the same repository at DIR/NAME is fetched
and reused; its checked-out branch is fast-forwarded to the remote's when it has no uncommitted changes and no commits
of its own (else it is left as it was, with a note); the install runs again when it did not finish or when
pnpm-lock.yaml is not the one installed. A folder that is something else is never touched. A clone stopped half-way
is made again."""


# corepack: never a download prompt (it would wait for an answer no one gives)
COREPACK = ['env', 'COREPACK_ENABLE_DOWNLOAD_PROMPT=0', 'corepack', 'pnpm']
NO_INSTALLER = 'none of vp, pnpm or corepack is on PATH: install Node.js (it brings corepack) or pnpm'


def installer():
    """The command that installs a checkout's packages: vp, else pnpm, else corepack's pnpm; None when none is on
    PATH. The one place the kit picks it (fork-clone's install, and fork-precheck's vp when vp is not on PATH)."""
    if shutil.which('vp'):
        return ['vp']
    if shutil.which('pnpm'):
        return ['pnpm']
    return list(COREPACK) if shutil.which('corepack') else None


def vp_cmd(top):
    """vp for fork-precheck: on PATH, else the checkout's own (node_modules/.bin/vp, the vite-plus devDependency an
    install puts there); (None, why) when neither is there."""
    if shutil.which('vp'):
        return ['vp'], None
    own = os.path.join(top, 'node_modules', '.bin', 'vp')
    if os.path.isfile(own) and os.access(own, os.X_OK):
        return [own], None
    inst = installer()
    return None, (f'vp is not on PATH and not installed in {top}/node_modules: ' +
                  (f'run `{shown(inst)} install` there' if inst else NO_INSTALLER))


# The vp a project checks with (#2175): CI runs the checkout's package.json `check` script, so fork-precheck's fmt and
# lint run its `vp check` the same way: with the words before it. In the fork that is `effect-tsgo vp check`, because
# only the Effect build of Oxlint knows the lint config's `effecttsgo` plugin; a plain `vp lint` fails there before it
# lints a file. Like a package script, the first word comes from the checkout's node_modules/.bin, else PATH.
LAUNCHER_WORD = re.compile(r'[A-Za-z0-9@][A-Za-z0-9@._/+:-]*')


def check_launcher(top):
    """The words before `vp check` in the checkout's package.json `check` script ([] for none, no script, or a
    script with no `vp check`), or (None, why) when they are not plain words fork-precheck can run."""
    try:
        with open(os.path.join(top, 'package.json'), encoding='utf-8-sig') as f:
            pkg = json.load(f)
    except (OSError, ValueError):
        return [], None
    scripts = pkg.get('scripts') if isinstance(pkg, dict) else None
    script = scripts.get('check') if isinstance(scripts, dict) else None
    if not isinstance(script, str):
        return [], None
    # sh's rules: a line break ends a command, and `#` starts a comment only as a word's first character
    lex = shlex.shlex(script.replace('\n', ';'), posix=True, punctuation_chars=True)
    lex.whitespace_split, lex.commenters = True, ''
    try:
        words = list(lex)
    except ValueError:
        return None, f"package.json's check script cannot be read as a command: {script[:200]}"
    segment, comment = [], False
    for w in words + [';']:
        comment = comment or w.startswith('#')     # a comment runs to the line's end (a `;` here)
        if w and all(c in '();<>|&' for c in w):     # a command ends: look at it
            comment = False
            for i in range(len(segment) - 1):
                if segment[i:i + 2] == ['vp', 'check']:
                    launcher = segment[:i]
                    if all(LAUNCHER_WORD.fullmatch(x) for x in launcher):
                        return launcher, None
                    return None, (f"package.json's check script runs `{shlex.join(segment[:i + 2])}`: fork-precheck "
                                  'runs only plain words before `vp check`')
            segment = []
        elif not comment:
            segment.append(w)
    return [], None


def check_vp_cmd(top, vp, why):
    """The vp fmt and lint run with: the `check` script's launcher (its first word from node_modules/.bin, else
    PATH) followed by `vp`, else vp_cmd's answer (vp, why)."""
    launcher, problem = check_launcher(top)
    if launcher is None:
        return None, problem
    if not launcher:
        return vp, why
    own = os.path.join(top, 'node_modules', '.bin', launcher[0])
    first = own if os.path.isfile(own) and os.access(own, os.X_OK) else shutil.which(launcher[0])
    if first:
        return [first, *launcher[1:], 'vp'], None
    inst = installer()
    return None, (f"{launcher[0]} (package.json's check script runs `{shlex.join(launcher)} vp check`) is not "
                  f'installed in {top}/node_modules/.bin or on PATH: ' +
                  (f'run `{shown(inst)} install` there' if inst else NO_INSTALLER))


def shown(cmd):
    """A command as a person types it (corepack's without the env prefix)."""
    return ' '.join(cmd[2:] if cmd[:2] == COREPACK[:2] else cmd)


def same_lock_sibling(work, dest):
    """Another clone in `work` with the same pnpm-lock.yaml and its own installed node_modules, or None."""
    lock = os.path.join(dest, LOCK)
    try:
        names = sorted(os.listdir(work))
    except OSError:
        return None
    for n in names:
        other = os.path.join(work, n)
        if n.startswith('.') or os.path.realpath(other) == os.path.realpath(dest):
            continue
        mods = os.path.join(other, 'node_modules')
        try:
            if (os.path.isfile(os.path.join(other, LOCK)) and not os.path.islink(mods)
                    and os.path.isfile(os.path.join(mods, '.modules.yaml'))
                    and filecmp.cmp(lock, os.path.join(other, LOCK), shallow=False)):
                return other
        except OSError:
            continue
    return None


def _install(prog, work, dest):
    """'skipped', 'offline from <clone>'s store', 'installed' or None (failed, said why)."""
    if not os.path.isfile(os.path.join(dest, LOCK)):
        return 'skipped (no pnpm-lock.yaml)'
    mods = os.path.join(dest, 'node_modules')
    if os.path.islink(mods):
        _say(prog, f'{mods} is a link to {os.readlink(mods)}: an install would write into that clone; remove the '
                   'link and run fork-clone again', err=True)
        return None
    inst = installer()
    if inst is None:
        _say(prog, f'cannot install the dependencies: {NO_INSTALLER}; then run fork-clone again', err=True)
        return None
    sib, cmd = same_lock_sibling(work, dest), inst + ['install', '--frozen-lockfile']
    started = time.monotonic()
    if sib:
        code, _, err = _run(cmd + ['--offline'], cwd=dest, capture=False)
        if code == 0:
            return f'offline from the store {os.path.basename(sib)} uses ({time.monotonic() - started:.0f} s)'
        _say(prog, f'note: the offline install failed (exit {code}): installing online')
    code, _, _ = _run(cmd, cwd=dest, capture=False)
    if code != 0:
        _say(prog, f'{shown(cmd)} failed (exit {code}): run fork-clone again to retry', err=True)
        return None
    return f'installed ({time.monotonic() - started:.0f} s)'


def _git(dest, *args, timeout=None):
    return _run([GIT, '-C', dest, *args], timeout=timeout)


def _lock_hash(dest):
    try:
        with open(os.path.join(dest, LOCK), 'rb') as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def _fast_forward(prog, dest):
    """A reused clone's checked-out branch, moved to its remote branch when that is only ahead and nothing is
    uncommitted; else left as it was, with a note."""
    code, up, _ = _git(dest, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}')
    if code != 0 or not up.strip():
        return     # no remote branch (a branch made here)
    up = up.strip()
    if _git(dest, 'merge-base', '--is-ancestor', up, 'HEAD')[0] == 0:
        return     # up to date, or only ahead
    _, cur, _ = _git(dest, 'rev-parse', '--abbrev-ref', 'HEAD')
    code, status, _ = _git(dest, 'status', '--porcelain', '--untracked-files=no')
    if code == 0 and not status.strip() and _git(dest, 'merge', '--ff-only', '-q', up)[0] == 0:
        _say(prog, f'{cur.strip()} fast-forwarded to {up}')
        return
    _say(prog, f'note: {cur.strip()} is left as it was, not at {up} (uncommitted changes or commits of its own)')


def _checkout(prog, dest, branch, reused):
    code, cur, _ = _git(dest, 'rev-parse', '--abbrev-ref', 'HEAD')
    if not branch or code == 0 and cur.strip() == branch:
        if reused:
            _fast_forward(prog, dest)
        return True
    if reused:
        code, status, _ = _git(dest, 'status', '--porcelain')
        if code != 0 or status.strip():
            _say(prog, f'{dest} has uncommitted changes: it stays on {cur.strip()}, not {branch}', err=True)
            return False
    has_local = _git(dest, 'rev-parse', '--verify', '--quiet', f'refs/heads/{branch}')[0] == 0
    has_remote = _git(dest, 'rev-parse', '--verify', '--quiet', f'refs/remotes/origin/{branch}')[0] == 0
    if has_local or has_remote:
        code, _, err = _git(dest, 'checkout', '-q', branch)
    else:
        code, head, _ = _git(dest, 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD')
        base = head.strip() if code == 0 and head.strip() else 'origin/main'
        code, _, err = _git(dest, 'checkout', '-q', '--no-track', '-b', branch, base)
        if code == 0:
            _say(prog, f'new branch {branch} from {base}')
    if code != 0:
        _say(prog, f'cannot check out {branch}: {err.strip()[:300]}', err=True)
        return False
    if reused and has_local:
        _fast_forward(prog, dest)
    return True


def clone(argv, install=True):
    """install=False: no install here (fork-quickfix installs once its clone is at the pull request's head)."""
    prog = 'fork-clone'
    args, repo, into, pos = list(argv), None, None, []
    if not args or args[0] in ('-h', '--help'):
        print(CLONE_USAGE)
        return 0 if args else 2
    while args:
        a = args.pop(0)
        if a == '--repo' and args:
            repo = args.pop(0)
        elif a == '--into' and args:
            into = args.pop(0)
        elif not a.startswith('-'):
            pos.append(a)
        else:
            pos = []
            break
    if not 1 <= len(pos) <= 2 or not NAME.match(pos[0]):
        print(CLONE_USAGE, file=sys.stderr)
        return 2
    name, branch = pos[0], (pos[1] if len(pos) > 1 else None)
    repo = repo or os.environ.get('FORK_CLONE_REPO')
    if not repo:
        code, out, _ = _run([GIT, 'remote', 'get-url', 'origin'], timeout=10)
        repo = out.strip() if code == 0 else ''
    if not repo:
        _say(prog, 'no repository: pass --repo URL, set FORK_CLONE_REPO, or run it in a checkout', err=True)
        return 2
    work = os.path.abspath(os.path.expanduser(into or os.environ.get('FORK_WORK_DIR') or '~/work'))
    os.makedirs(work, exist_ok=True)
    dest, partial = os.path.join(work, name), os.path.join(work, f'.{name}.partial')
    lock = open(os.path.join(work, f'.{name}.lock'), 'a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        _say(prog, f'another fork-clone of {name} is running: wait for it', err=True)
        return 2
    reused = os.path.lexists(dest)
    if reused:
        if os.path.isdir(dest) and not os.path.islink(dest) and not os.listdir(dest):
            os.rmdir(dest)     # an empty folder: as if absent
            reused = False
        elif not os.path.isdir(os.path.join(dest, '.git')):
            _say(prog, f'{dest} is there and is not a git clone: left alone (pick another NAME)', err=True)
            return 2
        else:
            code, out, _ = _git(dest, 'remote', 'get-url', 'origin', timeout=10)
            if code != 0 or facts.remote_key(out) != facts.remote_key(repo):
                _say(prog, f'{dest} is a clone of {out.strip() or "no origin"}, not {repo}: left alone', err=True)
                return 2
    if reused:
        code, _, err = _git(dest, 'fetch', '-q', 'origin')
        if code != 0:
            _say(prog, f'note: fetch failed ({err.strip()[:200]}): the clone is reused as it is')
        _say(prog, f'reusing {dest}' + (' (its last install did not finish: installing again)'
                                         if os.path.exists(os.path.join(dest, '.git', PENDING)) else ''))
    else:
        if os.path.lexists(partial):   # a clone stopped half-way (the lock says none is running): made again
            _say(prog, f'note: removing {partial}, left by a clone stopped half-way')
            shutil.rmtree(partial, ignore_errors=True)
        code, _, err = _run([GIT, 'clone', '-q', '--filter=blob:none', repo, partial])
        if code != 0:
            shutil.rmtree(partial, ignore_errors=True)
            _say(prog, f'git clone failed: {err.strip()[:400]}', err=True)
            return 1
        open(os.path.join(partial, '.git', PENDING), 'w').close()
        os.rename(partial, dest)
    if not _checkout(prog, dest, branch, reused):
        return 1
    pending, record = os.path.join(dest, '.git', PENDING), os.path.join(dest, '.git', INSTALLED)
    mods, lock_hash = os.path.join(dest, 'node_modules'), _lock_hash(dest)
    try:
        with open(record) as f:
            installed = f.read().strip()
    except OSError:
        installed = None
    if not install:
        how = 'left to the caller'
    elif reused and not os.path.exists(pending) and (lock_hash is None or os.path.isdir(mods) and
                                                     installed == lock_hash):
        how = 'kept (already installed)' if lock_hash else 'skipped (no pnpm-lock.yaml)'
    else:
        if reused and not os.path.exists(pending) and os.path.isdir(mods):
            _say(prog, f'{LOCK} is not the one installed: installing again')
        open(pending, 'w').close()
        how = _install(prog, work, dest)
        if how is None:
            return 1
        if lock_hash:
            with open(record, 'w') as f:
                f.write(lock_hash + '\n')
        os.unlink(pending)
    _, head, _ = _git(dest, 'log', '-1', '--format=%h %s')
    _, cur, _ = _git(dest, 'rev-parse', '--abbrev-ref', 'HEAD')
    print(f'{dest}\n  branch {cur.strip()}, at {head.strip()[:100]}\n  dependencies: {how}')
    return 0


# fork-precheck --------------------------------------------------------------------------------------------------

TEST_FILE = re.compile(r'\.test\.(ts|tsx|mts|cts|js|jsx|mjs|cjs|py|sh)$')
NODE_TEST_DIRS = ('.github/', 'fork-ci/', 'fork-kit/')   # node --test there (the fork's runner); vitest elsewhere
SOURCE_EXT = ('.ts', '.tsx', '.mts', '.cts', '.js', '.jsx', '.mjs', '.cjs', '.py', '.sh')
PRECHECK_USAGE = """usage: fork-precheck [--base REF] [--no-tests] [--no-fork-checks] [--kind KIND]
       fork-precheck --push [--base REF]

In a checkout: the files changed against REF (default the remote's default branch, fetched first; the base's commit
and age are printed), from its merge-base: commits, staged, unstaged and new files; deleted ones skipped) are
formatted (vp fmt), then linted (vp lint), with the vp of the checkout's package.json `check` script, which CI runs:
the words before its `vp check` come first (`effect-tsgo vp lint` where it is `effect-tsgo vp check`); the lint, which
type checks where the lint config has typeAware, runs as a heavy job (heavy --kind typecheck.files) where the machine file's
ruleGuard.typecheckJobs is on (never bare: without `heavy` on PATH it fails). Changes to catalog inputs also run
node scripts/i18n-check.ts, including with --push. Then the fork checks behind most "Fork checks" reds run as that workflow
runs them (.github/workflows/fork-checks.yml at REF, with REF's scripts): the schema check, the upstream-files check
and the seam check, on the commits from the merge-base to HEAD (uncommitted changes are not in them); only a failing
check's lines are printed. Their lists are REF's, as on a pull request, unless that workflow skips its checks on this
branch's pull request (the open one, else one the gh user opens, pushed by the gh user), by the check job's if: or its
light-lane step (the owner's or an owner's App bot's): then HEAD's, as Fork tests full judges it once merged. Then the test files the change touches (changed test files, and each changed source file's
own NAME.test.* beside it, else in the nearest tests/ folder: its own folder's, then each one above) run. Changes to
settings schemas include the fork report and docs tests. Changes to kit code or tests include all that kit's tests.
Deletions and both sides of renames count for these checks. Tests run once the
machine's capacity check (t3-capacity [--kind KIND], where it is installed) says OK, each as a heavy job (heavy
--kind test) where the machine file's ruleGuard.testJobs is on. *.test.py: python3 -B;
*.test.sh: bash;
*.test.{js,cjs,mjs} under .github/, fork-ci/ or fork-kit/: node --test; other *.test.*: vp test run.
--no-fork-checks skips the fork checks. A base with neither fork-checks.yml nor a .github/scripts/fork-*.cjs script
is a project without them: a note, not a failure; any other missing check fails.
A project that is not a vp project (its package.json does not name vite-plus and it has no node_modules/.bin/vp)
names its own commands in its project index (.t3code/project.json in the checkout): "precheck": {"lint": [ARGV...],
"test": [ARGV...]}, each a list of argument lists run in order from the checkout's top, with no file names added. A
key, when set, replaces vp's step in any project: lint replaces vp fmt and vp lint (--push runs it too: give commands
that only check), test replaces vp test run (it runs whenever tests run, touched or not; *.test.py, *.test.sh and
node --test files still run by themselves). Not a vp project and no key, or an empty list: a note that no command
is configured, never a failure. An index that cannot be read, or a malformed precheck key, fails.
Each run has its own folder in ~/.local/state/fork-precheck/runs/: removed when nothing failed, else kept and printed
with the commands that rerun only what failed (its rerun.sh; vitest narrowed to the failed files by its report).
fork-cleaner removes a kept one 7 days after it last changed.
Exit 0: all passed; 1: a step failed (each step still runs; also when the capacity check then said NOT OK); 2: a
wrong call, not a checkout, or the capacity check could not answer (any exit but 0 or 1, as a t3-capacity that takes
no --kind gives) when nothing had failed; 3: the capacity check said NOT OK and nothing had failed (fmt, lint and
the fork checks ran, no test did: run it again later).
--push: the step before every push (docs/fork/agent-rules.md), the cheap checks CI would otherwise fail: it fetches
REF first when it is a remote branch (origin/main; a failed fetch fails), then checks the committed changes only
(what the push sends): vp fmt --check (it writes nothing), vp lint and the fork checks; no tests. A checked file with
uncommitted changes fails (fmt and lint read the working tree). Then, where REF has a check record config
(.github/fork-check-record.json), each `fast` part the commits reach (REF's check_record.py affected --fast, the
digests CI uses; no answer: every fast part) runs its command from the checkout's top. For a stacked pull request,
--base its base branch. Exit 1: CI would be red, do not push."""

# The fork checks fork-checks.yml runs on every pull request (37 of 40 "Fork checks" reds were one of these): every
# step of REF's workflow whose run: line is `node .github/scripts/fork-NAME[-check].cjs WORDS` (the workflow is the
# one list; `node --test` is not such a line), named NAME. Each runs from REF's script with the words of its step:
# "$NAME" words come from CI's names for the default branch, the base and the head, or from the workflow's own env
# lines (UPSTREAM_FILES). Fails closed: any other line naming such a script (a `run: |` block, a quoted run:, a
# second command on the line) means the checks cannot run as CI does, so none is skipped unseen.
# Limits: env lines are read across the whole file, first one wins (no step sets a name another step sets
# differently today); a step's if: is not read (a step CI skips would still run here: a false red, never a false
# green).
FORK_CHECK_STEP = re.compile(r'^\s+(?:- )?run: node \.github/scripts/(fork-([\w.-]+?)(?:-check)?\.cjs)((?: .*)?)$')
FORK_CHECK_SCRIPT = re.compile(r'\.github/scripts/fork-[\w.-]+\.cjs')
SHELL_SYNTAX = re.compile(r'[;&|<>`()]|[$][(]')
FORK_CHECKS_WORKFLOW = '.github/workflows/fork-checks.yml'
FORK_SCRIPTS = '.github/scripts/'
LOCAL_REQUIRE = re.compile(r'require\(\s*["\']\./([^"\']+)["\']\s*\)')
FORK_CHECK_LINES = 40     # a failing check's lines printed at most


def _show(top, ref, path):
    code, out, _ = _run([GIT, '-C', top, 'show', f'{ref}:{path}'], timeout=60)
    return out if code == 0 else None


def fork_check_commands(top, ref, values, tmp):
    """[(name, argv)] to run each fork check as REF's fork-checks.yml does, with REF's scripts copied into tmp;
    or (None, problem). values: CI's $NAME words (DEFAULT_SHA, BASE_SHA, HEAD_SHA)."""
    wf = _show(top, ref, FORK_CHECKS_WORKFLOW)
    if wf is None:
        return None, f'{FORK_CHECKS_WORKFLOW} is not in {ref}: the fork checks cannot run (--no-fork-checks skips them)'
    env = dict(values)
    for m in re.finditer(r'^\s+([A-Z_]+): (?![$][{])(.+?)\s*$', wf, re.M):
        env.setdefault(m[1], m[2])
    cmds, steps = [], []
    for n, line in enumerate(wf.splitlines(), 1):
        named = [m for m in FORK_CHECK_SCRIPT.findall(line) if not m.endswith('.test.cjs')]
        if not named or line.lstrip().startswith('#'):
            continue
        m = FORK_CHECK_STEP.match(line)
        if not m or len(named) > 1 or SHELL_SYNTAX.search(m[3]):
            return None, (f'{FORK_CHECKS_WORKFLOW} in {ref}, line {n}: {named[0]} is not in a one-line '
                          f'`run: node {named[0]} WORDS` step: the fork checks cannot run as CI does')
        steps.append(m.groups())
    if not steps:
        return None, f'{FORK_CHECKS_WORKFLOW} in {ref} runs no node {FORK_SCRIPTS}fork-*.cjs check: none can run as CI does'
    for script, name, rest in steps:
        try:
            words = shlex.split(rest)
        except ValueError as e:
            return None, f'{FORK_CHECKS_WORKFLOW} in {ref}: the {script} step cannot be read: {e}'
        argv = []
        for w in words:
            if '$' in w:
                var = re.fullmatch(r'[$]\{?([A-Z_]+)\}?', w)
                if not var or var[1] not in env:
                    return None, f'{FORK_CHECKS_WORKFLOW} in {ref}: the {script} step uses {w}, unknown here'
                w = env[var[1]]
            argv.append(w)
        todo = [script]
        while todo:   # the script and the scripts it requires beside it, as REF has them
            f = todo.pop()
            dest = os.path.join(tmp, FORK_SCRIPTS, f)
            if os.path.exists(dest):
                continue
            text = _show(top, ref, FORK_SCRIPTS + f)
            if text is None:
                return None, f'{FORK_SCRIPTS}{f} is not in {ref}: the {name} check cannot run'
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, 'w') as fh:
                fh.write(text)
            todo += [r if r.endswith(('.cjs', '.js', '.json')) else r + '.cjs' for r in LOCAL_REQUIRE.findall(text)]
        cmds.append((name, ['node', os.path.join(tmp, FORK_SCRIPTS, script), *argv]))
    return cmds, None


def has_fork_checks(top, ref):
    """Whether REF is a project with fork checks: it has fork-checks.yml, or any .github/scripts/fork-*.cjs (a
    workflow lost there is a failure, never a skip). None when REF's files cannot be listed."""
    if _show(top, ref, FORK_CHECKS_WORKFLOW) is not None:
        return True
    code, out, _ = _run([GIT, '-C', top, 'ls-tree', '-r', '--name-only', ref, '--', FORK_SCRIPTS], timeout=60)
    return None if code else any(FORK_CHECK_SCRIPT.fullmatch(f) for f in out.splitlines())


# Which lists judge the change ($DEFAULT_SHA, the checks' --config-ref) is the rule CI applies to this branch's pull
# request: REF's fork-checks.yml job if: (REF's fork_workflow_expr.gh_eval, the evaluator the workflow tests use) on
# the pull request's author and the push the gh user is about to make, then, where the check job has the light-lane
# step (owner 12-18: fork-light-lane.sh, whose skip is in the check steps' if:, which are not read), REF's
# fork-light-lane.py on the same ids with REF's bot list. Checks that run judge it by REF's lists; skipped ones leave it
# to Fork tests full, which judges main by its tip's lists, so HEAD's (a new seam entry with its line passes, #2203).
# Anything unknown: REF's lists (a false red, never a false green).
WORKFLOW_EXPR = '.github/scripts/fork_workflow_expr.py'
LIGHT_LANE_SCRIPT, LIGHT_LANE_STEP = '.github/scripts/fork-light-lane.py', re.compile(r'fork-light-lane\.sh\b')
GITHUB_REMOTE = re.compile(r'github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$')


def _gh_json(path):
    code, out, err = _run([GH, 'api', path], timeout=30)
    if code != 0:
        raise ValueError(f'gh api {path.split("?")[0]}: {(err.strip().splitlines() or [f"exit {code}"])[-1][:160]}')
    return json.loads(out)


def pull_request_event(top, base):
    """(the pull_request_target context of this branch's pull request, who opened it, the branch) for gh_eval: the
    gh user's push to the open one (synchronize), else the one the gh user would open now (opened). Raises ValueError
    when that cannot be told (an App's token cannot read its own account: not told)."""
    remote = base.partition('/')[0]
    code, url, _ = _run([GIT, '-C', top, 'config', '--get', f'remote.{remote}.url'], timeout=10)
    m = GITHUB_REMOTE.search(url.strip()) if code == 0 else None
    if not m:
        raise ValueError(f'{base} is not a GitHub remote\'s branch')
    repo = f'{m[1]}/{m[2]}'
    code, branch, _ = _run([GIT, '-C', top, 'symbolic-ref', '--short', 'HEAD'], timeout=10)
    head = urllib.parse.quote(f'{m[1]}:{branch.strip()}', safe=':')
    pulls = _gh_json(f'repos/{repo}/pulls?state=open&head={head}') if code == 0 else []
    if len(pulls) > 1:
        raise ValueError(f'{len(pulls)} open pull requests from {branch.strip()}')
    me = _gh_json('user')   # who pushes: the event's sender
    me = {'login': me['login'], 'id': me['id']}
    if pulls:
        pr, action = pulls[0], 'synchronize'
        base_repo, who = pr['base']['repo'], f'#{pr["number"]} by {pr["user"]["login"]}'
    else:
        base_repo, action = _gh_json(f'repos/{repo}'), 'opened'
        owner = base_repo['owner']['login']
        # GitHub's association for the one who would open it: only an owner's is certain from here
        pr = {'user': me, 'author_association': 'OWNER' if me['login'].lower() == owner.lower() else 'NONE',
              'head': {'repo': {'full_name': base_repo['full_name']}}}
        who = f'by {me["login"]}, not open yet'
    return {'github': {'event_name': 'pull_request_target', 'repository_id': str(base_repo['id']),
                       'repository': base_repo['full_name'], 'repository_owner': base_repo['owner']['login'],
                       'repository_owner_id': str(base_repo['owner']['id']),
                       'event': {'action': action, 'sender': me, 'pull_request': pr}}}, who, branch.strip()


def light_lane(top, base, tmp, ctx, branch, head):
    """Whether REF's fork-light-lane.py puts the pull request of ctx (pull_request_event's) on the owner's light lane,
    with REF's bot list; the gh user's push is the head commit's. Raises ValueError when it cannot tell."""
    script = _show(top, base, LIGHT_LANE_SCRIPT)
    if script is None:
        raise ValueError(f'{LIGHT_LANE_SCRIPT} is not in {base}')
    path = os.path.join(tmp, os.path.basename(LIGHT_LANE_SCRIPT))
    with open(path, 'w') as fh:
        fh.write(script)
    gh, event = ctx['github'], ctx['github']['event']
    code, out, err = _run([sys.executable, '-I', path, '--config-ref', base, '--repo', gh['repository'],
                           '--owner-id', gh['repository_owner_id'], '--author-id', str(event['pull_request']['user']['id']),
                           '--action', event['action'], '--sender-id', str(event['sender']['id']), '--head-sha', head,
                           '--branch', branch, '--pusher-id', str(event['sender']['id'])],
                          cwd=top, timeout=120, env={'GITHUB_OUTPUT': ''})   # no step output of a CI run's
    m = re.match(r'light=(true|false)\b', out) if code == 0 else None
    if not m:
        raise ValueError(f'{LIGHT_LANE_SCRIPT} at {base}: {(err.strip().splitlines() or [out.strip() or f"exit {code}"])[-1][:160]}')
    return m[1] == 'true'


def config_ref(prog, top, base, default, head, tmp):
    """$DEFAULT_SHA for the fork checks: HEAD when REF's fork-checks.yml skips its checks on this branch's pull
    request (Fork tests full judges it once merged, by its tip's lists), else REF's commit (default)."""
    wf, expr = _show(top, base, FORK_CHECKS_WORKFLOW), _show(top, base, WORKFLOW_EXPR)
    try:
        if expr is None:
            raise ValueError(f'{WORKFLOW_EXPR} is not in {base}')
        ifs, jobs, light_jobs, job = {}, set(), set(), None
        for line in (wf or '').splitlines():
            if (j := re.match(r'  ([\w-]+):\s*$', line)):
                job = j[1]
            elif job and (c := re.match(r'    if: \$\{\{ (.*) \}\}\s*$', line)):
                ifs[job] = c[1]
            elif job and FORK_CHECK_STEP.match(line):
                jobs.add(job)
            elif job and LIGHT_LANE_STEP.search(line):
                light_jobs.add(job)
        conds = {ifs.get(j) for j in jobs}
        if len(conds) != 1 or None in conds:
            raise ValueError(f'the fork check steps in {base}\'s {FORK_CHECKS_WORKFLOW} are not under one job if:')
        path = os.path.join(tmp, 'fork_workflow_expr.py')
        with open(path, 'w') as fh:
            fh.write(expr)
        spec = importlib.util.spec_from_file_location('fork_workflow_expr', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cond = conds.pop()
        ctx, who, branch = pull_request_event(top, base)
        runs = mod.gh_eval(cond, ctx)
        if runs and jobs <= light_jobs:   # every check job's light-lane step can skip its checks
            runs = not light_lane(top, base, tmp, ctx, branch, head)
        # Fork tests full (the nightly audit's dispatch) calls the workflow: no pull request (another repository's id skips
        # both)
        daily = mod.gh_eval(cond, {'github': {**ctx['github'], 'event_name': 'workflow_dispatch', 'event': {}}})
    except Exception as e:     # REF's code and gh's answers: anything unknown keeps REF's lists
        _say(prog, f'note: cannot tell the rule CI applies to this branch\'s pull request ({e}): the lists at {base}')
        return default
    if runs or not daily:
        _say(prog, f'the pull request ({who}) is checked by fork-checks.yml: the lists at {base}' if runs else
             f'note: fork-checks.yml runs neither on the pull request ({who}) nor in Fork tests full here: '
             f'the lists at {base}')
        return default
    _say(prog, f'the pull request ({who}) skips fork-checks.yml; Fork tests full judges it once merged: '
               'the lists at HEAD')
    return head


# The run folder (#2387): on a failure fix in place and rerun only what failed. Each run gets its own folder here: the
# fork checks' scripts as the base has them, a failing check's whole output and vitest's report. It is removed when
# nothing failed, else kept with rerun.sh, the commands of the failed steps only; fork-cleaner's idle rule removes a
# kept one 7 days after it last changed (its built-in entry for this folder, cleaner/lib/cleaner/config.py).
RUNS_DIR = '~/.local/state/fork-precheck/runs'
VITEST_REPORT = 'vitest.json'


class Run:
    def __init__(self):
        root = os.path.expanduser(RUNS_DIR)
        os.makedirs(root, mode=0o700, exist_ok=True)
        self.path = tempfile.mkdtemp(prefix=time.strftime('run-%Y%m%dT%H%M%SZ-', time.gmtime()), dir=root)
        self.reruns = []

    def failed(self, argv, output=None, name=None):
        """A failed step: its command reruns it alone; its whole output, when captured, goes to <n>-<name>.log."""
        self.reruns.append(list(argv))
        if output:
            log = f'{len(self.reruns)}-{re.sub(r"[^A-Za-z0-9._-]", "_", name or "step")}.log'
            with open(os.path.join(self.path, log), 'w', encoding='utf-8') as f:
                f.write(output)

    def end(self, prog, top):
        """Removes the folder when no step with a command failed; else keeps it and says what reruns the failed."""
        if not self.reruns:
            shutil.rmtree(self.path, True)
            return
        lines = [shlex.join(argv) for argv in self.reruns]
        with open(os.path.join(self.path, 'rerun.sh'), 'w', encoding='utf-8') as f:
            f.write('#!/bin/sh\n# what failed in this fork-precheck run, and only that\nset -e\ncd '
                    + shlex.quote(top) + '\n' + '\n'.join(lines) + '\n')
        _say(prog, f'kept the run folder {self.path} (fork-cleaner removes it 7 days after it last changed); rerun '
                   f'only what failed, from {top} (or sh {os.path.join(self.path, "rerun.sh")}):')
        for line in lines:
            print(f'  {line}', flush=True)


def vitest_failed(run, top):
    """The test files vitest's report in the run folder names as failed (relative to top), or None: no report."""
    try:
        with open(os.path.join(run.path, VITEST_REPORT), encoding='utf-8') as f:
            report = json.load(f)
        files = [os.path.relpath(r['name'], top) for r in report['testResults'] if r.get('status') == 'failed']
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return files or None


def fork_checks(prog, top, base, run):
    """Runs the fork checks; returns (the failed steps' names, whether they ran), printing only failing lines. A base
    without them (no fork-checks.yml and no fork check script: a project that uses the fork's CI) is a note. REF's
    scripts are copied into the run folder, so a failed check's rerun runs the script it ran."""
    code, default, err = _run([GIT, '-C', top, 'rev-parse', '--verify', '--quiet', f'{base}^{{commit}}'], timeout=30)
    code2, mb, err2 = _run([GIT, '-C', top, 'merge-base', base, 'HEAD'], timeout=30)
    code3, head, err3 = _run([GIT, '-C', top, 'rev-parse', 'HEAD'], timeout=30)
    if code or code2 or code3:
        _say(prog, f'fork checks: cannot resolve {base}, its merge-base or HEAD: '
                   f'{(err or err2 or err3).strip()[:200]}', err=True)
        return ['fork checks (no base)'], True
    if has_fork_checks(top, base) is False:
        _say(prog, f'no fork checks in this project ({FORK_CHECKS_WORKFLOW} is not in {base}): skipped')
        return [], False
    tmp = os.path.join(run.path, 'fork-checks')
    os.makedirs(tmp, exist_ok=True)
    values = {'DEFAULT_SHA': config_ref(prog, top, base, default.strip(), head.strip(), tmp),
              'BASE_SHA': mb.strip(), 'HEAD_SHA': head.strip()}
    cmds, problem = fork_check_commands(top, base, values, tmp)
    if cmds is None:
        _say(prog, f'fork checks FAILED: {problem}', err=True)
        return ['fork checks (not runnable)'], True
    failed = []
    for name, cmd in cmds:
        code, out, err = _run_check(prog, name, cmd, top)
        if code == 0:
            continue
        lines = [ln for ln in (err or out).splitlines() if ln.strip()] or [f'exit {code}, no output']
        _say(prog, f'{name} check FAILED (exit {code}):', err=True)
        for ln in lines[:FORK_CHECK_LINES]:
            print(f'  {ln}', file=sys.stderr)
        if len(lines) > FORK_CHECK_LINES:
            print(f'  ... +{len(lines) - FORK_CHECK_LINES} more', file=sys.stderr)
        failed.append(f'{name} check (exit {code})')
        run.failed(cmd, out + err, f'{name}-check')
    return failed, True


# --push also runs the `fast` parts of the check record config (fork-ci check-record, #1858) that the commits reach:
# `check_record.py affected --fast`, REF's copy, by the digests CI uses. Advice only (CI never trusts a local result);
# anything unclear (no answer from affected) runs every fast part.
CHECK_RECORD_CONFIG = '.github/fork-check-record.json'
CHECK_RECORD_SCRIPTS = ('fork-ci/actions/check-record/check_record.py', 'fork-ci/actions/git-clean/git_clean.py')


def record_fast_parts(prog, top, base, run):
    """Runs the fast parts REF's check record config names that the commits from the merge-base to HEAD reach;
    returns the failed ones. Nothing when REF has no config."""
    config = _show(top, base, CHECK_RECORD_CONFIG)
    if config is None:
        return []
    tmp = tempfile.mkdtemp(prefix='fork-precheck-record-')
    try:
        for f in CHECK_RECORD_SCRIPTS:
            text = _show(top, base, f)
            if text is None:
                _say(prog, f'check record FAILED: {f} is not in {base}: its fast parts cannot be found', err=True)
                return ['check record (not runnable)']
            os.makedirs(os.path.join(tmp, os.path.dirname(f)), exist_ok=True)
            with open(os.path.join(tmp, f), 'w') as fh:
                fh.write(text)
        code, out, err = _run([sys.executable, '-I', '-B', os.path.join(tmp, CHECK_RECORD_SCRIPTS[0]), '--repo', top,
                               'affected', '--config', CHECK_RECORD_CONFIG, '--base', base, '--fast'], timeout=300)
        if code == 0:
            parts = [tuple(line.split('\t', 1)) if '\t' in line else (line, '') for line in out.splitlines() if line]
        else:
            try:
                cfg = json.loads(config)
                parts = [(n, p.get('command', '')) for n, p in cfg['parts'].items() if p.get('fast')]
            except (ValueError, TypeError, KeyError, AttributeError):
                _say(prog, f'check record FAILED: {CHECK_RECORD_CONFIG} in {base} is not readable', err=True)
                return ['check record (config unreadable)']
            why = (err.strip().splitlines() or [f'exit {code}'])[-1][:200]
            _say(prog, f'note: check record: no answer from affected ({why}): every fast part runs')
    finally:
        shutil.rmtree(tmp, True)
    if not parts:
        _say(prog, 'check record: the commits reach no fast part')
    failed = []
    for name, command in parts:
        try:
            argv = shlex.split(command)
        except ValueError:
            argv = []
        if not argv:
            _say(prog, f'check record part {name} FAILED: no command in {CHECK_RECORD_CONFIG}', err=True)
            failed.append(f'check record part {name} (no command)')
            continue
        _say(prog, f'check record part {name}: {command}')
        code, out, err = _run_check(prog, f'{name} part', argv, top)
        if code != 0:
            lines = [ln for ln in (err + out).splitlines() if ln.strip()] or [f'exit {code}, no output']
            _say(prog, f'check record part {name} FAILED (exit {code}):', err=True)
            for ln in lines[-FORK_CHECK_LINES:]:
                print(f'  {ln}', file=sys.stderr)
            failed.append(f'check record part {name} (exit {code})')
            run.failed(argv, out + err, f'{name}-part')
    return failed


def changed_paths(top, base, committed=False):
    """The files changed against base's merge-base: commits, staged, unstaged and new files; committed: the commits'
    only (what a push sends). Keep deletions and both ends of a rename for checks of the affected source trees."""
    code, mb, err = _run([GIT, '-C', top, 'merge-base', base, 'HEAD'], timeout=30)
    if code != 0:
        return None, f'no merge-base with {base}: {err.strip()[:200]}'
    files = []
    diff = ['diff', '--name-only', '-z', '--no-renames', mb.strip()]
    for cmd in [diff + ['HEAD']] if committed else [diff, ['ls-files', '-z', '--others', '--exclude-standard']]:
        code, out, err = _run([GIT, '-C', top, *cmd], timeout=60)
        if code != 0:
            return None, err.strip()[:200]
        files += [f for f in out.split('\0') if f]
    return list(dict.fromkeys(files)), None


def regular_files(top, files):
    out, real_top = [], os.path.realpath(top)
    for f in files:
        p = os.path.join(top, f)
        # never a link, nor a file under a linked folder: a formatter would rewrite what it points at (outside top)
        if (
            os.path.isfile(p)
            and not os.path.islink(p)
            and os.path.realpath(p) == os.path.join(real_top, os.path.normpath(f))
        ):
            out.append(f)
    return out


# The source globs and catalog destinations of apps/{web,mobile,desktop}/gt.config.json.
CATALOG_CHECK = 'scripts/i18n-check.ts'
CATALOG_INPUT = re.compile(
    r'(?:apps/(?:web|mobile|desktop)/(?:gt\.config\.json|src/i18n/translations/[^/]+\.json)'
    r'|(?:apps/(?:web|mobile|mobile-nitro)|packages/(?:client-runtime|shared))/src/.+\.tsx?'
    r'|apps/desktop/src/.+\.ts)'
)
SETTINGS_SCHEMA = {'packages/contracts/src/' + name for name in ('settings.ts', 'forkSettings.ts', 'forkDefaults.ts')}
SETTINGS_TESTS = ('apps/server/src/golive/forkReport.test.ts', 'packages/shared/src/forkDocs.test.ts')


def changed_kits(paths):
    kits = set()
    for path in paths:
        if path.startswith('fork-kit/') and path.count('/') >= 2:
            _, kit, name = path.split('/', 2)
            if (
                name.startswith('tests/')
                or name.endswith(SOURCE_EXT + ('.ps1', '.cs', '.jq'))
                or not os.path.splitext(name)[1]
            ):
                kits.add(f'fork-kit/{kit}/')
    return kits


def kit_tests(prog, top, kits):
    """Include new tests but never ignored build products or symlink targets."""
    code, out, err = _run(
        [
            GIT,
            '-C',
            top,
            '--literal-pathspecs',
            'ls-files',
            '-z',
            '--cached',
            '--others',
            '--exclude-standard',
            '--',
            *sorted(kits),
        ],
        timeout=60,
    )
    if code != 0:
        return None, f'cannot list tests in {", ".join(sorted(kits))}: {err.strip()[:200]}'
    tests = []
    for path in regular_files(top, sorted(t for t in out.split('\0') if '.test.' in os.path.basename(t))):
        if TEST_FILE.search(path):
            tests.append(path)
        else:
            _say(prog, f'note: skipped {path}: no runner for this test extension')
    return tests, None


def touched_tests(top, files):
    tests = []
    for f in files:
        if TEST_FILE.search(f):
            cands = [f]
        elif f.endswith(SOURCE_EXT):
            exts = ('ts', 'tsx', 'mts', 'js', 'mjs', 'cjs', 'py', 'sh')
            folder, name = os.path.split(f.rsplit('.', 1)[0])
            cands = [c for c in (f'{os.path.join(folder, name)}.test.{e}' for e in exts)
                     if os.path.isfile(os.path.join(top, c))]
            up = folder
            while not cands:    # else the nearest tests/ folder: its own folder's, then each one above (the kit's)
                cands = [c for c in (os.path.join(up, 'tests', f'{name}.test.{e}') for e in exts)
                         if os.path.isfile(os.path.join(top, c))]
                if not up:
                    break
                up = os.path.dirname(up)
        else:
            cands = []
        for c in cands:
            if c not in tests and os.path.isfile(os.path.join(top, c)):
                tests.append(c)
    return tests


def _own_runner(t):
    """The command that runs test file t by itself (python3, bash, node --test), or None: a file vitest runs."""
    ext = TEST_FILE.search(t)[1]
    if ext == 'py':
        return ['python3', '-B', t]
    if ext == 'sh':
        return ['bash', t]
    if ext in ('js', 'cjs', 'mjs') and t.startswith(NODE_TEST_DIRS):
        return ['node', '--test', t]
    return None


def test_commands(tests, vp=('vp',), own=None):
    """The commands that run the touched test files: one `vp test run` for the files vitest runs, or, where the
    project names its own test commands (own: precheck.test, a list of argument lists), those in its place."""
    vitest = [t for t in tests if _own_runner(t) is None]
    first = [list(c) for c in own] if own is not None else [[*vp, 'test', 'run', *vitest]] if vitest else []
    return first + [_own_runner(t) for t in tests if _own_runner(t)]


# A project's own precheck commands (a project that uses the fork's CI but not vp: npm, make, ...): the optional
# `precheck` key of its project index (fork-kit/adopt/README.md), read from the checkout. Each key, when set, replaces
# vp's step: lint (vp fmt and vp lint on the changed files) and test (vp test run on the touched test files). Its
# commands run from the checkout's top, in order, with no file names added. An empty list: nothing to run (a note).
PROJECT_INDEX = '.t3code/project.json'
PRECHECK_KEYS = ('lint', 'test')


def project_precheck(top):
    """({'lint': [argv, ...], 'test': [argv, ...]}, None) with the keys the project index sets ({} for an index
    without them, or none), or (None, problem) when the index or its precheck key cannot be read."""
    try:
        with open(os.path.join(top, PROJECT_INDEX), encoding='utf-8-sig') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as e:
        return None, f'{PROJECT_INDEX} cannot be read: {str(e)[:200]}'
    cfg = raw.get('precheck', {}) if isinstance(raw, dict) else None
    if not isinstance(cfg, dict) or any(k not in PRECHECK_KEYS for k in cfg):
        return None, f'{PROJECT_INDEX}: precheck must be an object with only the keys {", ".join(PRECHECK_KEYS)}'
    for key, cmds in cfg.items():
        if not isinstance(cmds, list) or not all(isinstance(c, list) and c and c[0] and all(
                isinstance(w, str) and '\0' not in w for w in c) for c in cmds):
            return None, f'{PROJECT_INDEX}: precheck.{key} must be a list of nonempty argument lists'
    return cfg, None


def vp_project(top):
    """Whether the checkout is a vp (vite-plus) project: its package.json names vite-plus as a dependency, or it has
    its own node_modules/.bin/vp. A vp on PATH alone does not make one (it would format another project's files)."""
    try:
        with open(os.path.join(top, 'package.json'), encoding='utf-8-sig') as f:
            pkg = json.load(f)
    except (OSError, ValueError):
        pkg = None
    deps = [pkg.get(k) for k in ('dependencies', 'devDependencies')] if isinstance(pkg, dict) else []
    return any(isinstance(d, dict) and 'vite-plus' in d for d in deps) or os.path.isfile(
        os.path.join(top, 'node_modules', '.bin', 'vp'))


def test_job(part='testJobs'):
    """The words before a test command (#1538): `heavy --kind K --mb N --` where the machine file's
    ruleGuard.testJobs is on (heavy works for this machine's agents), [] where it is off, None where it is on and no
    heavy is on PATH (the tests do not run: never bare). part='typecheckJobs': the same for vp's lint, which type
    checks: changed files only, so as rule-guard prices a lint of named files (config.LINT_FILES, #2840)."""
    from agent_guards import config
    settings, _problem = config.load('ruleGuard')
    if not settings[part]:
        return []
    heavy = shutil.which('heavy')
    if not heavy:
        return None
    if part == 'typecheckJobs':
        return [heavy, '--kind', config.LINT_FILES['kind'], '--mb', str(config.LINT_FILES['mb']), '--']
    return [heavy, '--kind', settings['testKind'], '--mb', str(settings['testMb']), '--']


def fetch_base(prog, top, base, push=False):
    """The default base, and --push's: fetched when it names a remote's branch (origin/main), so the merge-base, the
    fork checks' default branch and their scripts are the remote's now, as CI's are. A fetch that fails is a note
    (the last fetch is used), or under --push a failure (returned False): a stale base is what the fetch is for."""
    code, remotes, _ = _run([GIT, '-C', top, 'remote'], timeout=10)
    remote, _, branch = base.partition('/')
    if code != 0 or not branch or remote not in remotes.split():
        return True
    code, _, err = _run([GIT, '-C', top, 'fetch', '-q', '--no-tags', remote,
                         f'+refs/heads/{branch}:refs/remotes/{remote}/{branch}'])
    if code != 0:
        why = (err.strip().splitlines() or [f'exit {code}'])[-1][:200]
        if push:
            _say(prog, f'cannot fetch {base} ({why}): the checks run against it as last fetched, which CI would not',
                 err=True)
            return False
        _say(prog, f'note: cannot fetch {base} ({why}): it is as last fetched')
    return True


def precheck(argv):
    prog = 'fork-precheck'
    args, base, tests_on, kind, fork_on, push, fetch = list(argv), None, True, None, True, False, False
    while args:
        a = args.pop(0)
        if a in ('-h', '--help'):
            print(PRECHECK_USAGE)
            return 0
        if a == '--base' and args:
            base = args.pop(0)
        elif a == '--kind' and args:
            kind = args.pop(0)
        elif a == '--no-tests':
            tests_on = False
        elif a == '--push':
            push, tests_on = True, False
        elif a == '--no-fork-checks':
            fork_on = False
        else:
            print(PRECHECK_USAGE, file=sys.stderr)
            return 2
    code, top, _ = _run([GIT, 'rev-parse', '--show-toplevel'], timeout=10)
    if code != 0:
        _say(prog, 'not in a git checkout', err=True)
        return 2
    top = top.strip()
    if not base:
        code, head, _ = _run([GIT, '-C', top, 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD'], timeout=10)
        base = head.strip() if code == 0 and head.strip() else 'origin/main'
        fetch = True
    fetched = fetch_base(prog, top, base, push) if fetch or push else True
    code, when, _ = _run([GIT, '-C', top, 'log', '-1', '--format=%h, committed %cr', base, '--'], timeout=10)
    if code == 0 and when.strip():
        _say(prog, f'base {base}: {when.strip()}')
    paths, problem = changed_paths(top, base, committed=push)
    if paths is None:
        _say(prog, problem, err=True)
        return 2
    if not paths:
        _say(prog, f'no changed files against {base}: nothing to check')
        return 0
    run = Run()
    try:
        return _precheck_steps(prog, top, base, paths, fetched, push, tests_on, kind, fork_on, run)
    finally:
        run.end(prog, top)


def _precheck_steps(prog, top, base, changed, fetched, push, tests_on, kind, fork_on, run):
    files = regular_files(top, changed)
    catalogs = any(CATALOG_INPUT.fullmatch(f) and not TEST_FILE.search(f) for f in changed) and os.path.isfile(
        os.path.join(top, CATALOG_CHECK)
    )
    kits = changed_kits(changed) if tests_on else set()
    settings = tests_on and not SETTINGS_SCHEMA.isdisjoint(changed)
    if not (files or catalogs or kits or settings):
        _say(prog, f'no files to check against {base}')
        return 0
    _say(prog, f'{len(changed)} changed file(s) against {base}')
    paths = [f if not f.startswith('-') else f'./{f}' for f in files]
    failed, differ = ([] if fetched else [f'base fetch ({base})']), []
    if push and paths:     # fmt and lint read the files on disk, the push sends HEAD
        code, out, err = _run([GIT, '-C', top, 'diff', '--name-only', '-z', 'HEAD', '--', *paths], timeout=60)
        differ = [f for f in out.split('\0') if f] if code == 0 else None
        if differ is None:
            _say(prog, f'cannot compare the checked files with HEAD: {err.strip()[:200]}', err=True)
            failed.append('uncommitted changes (unknown)')
        elif differ:
            _say(prog, f'{len(differ)} checked file(s) differ from the commit ({", ".join(differ[:5])}'
                       f'{", ..." if len(differ) > 5 else ""}): fmt and lint read the working tree, the push sends '
                       'the commit; commit or undo them, then run again', err=True)
            failed.append(f'uncommitted changes to {len(differ)} checked file(s)')
    own, problem = project_precheck(top)
    if own is None:
        _say(prog, problem, err=True)
        failed.append(f'project config ({PROJECT_INDEX})')
        own = {}
    vp_proj = vp_project(top)
    vp, why = vp_cmd(top) if vp_proj else (None, None)
    check_vp, check_why = check_vp_cmd(top, vp, why) if vp_proj and 'lint' not in own else (None, None)
    if not paths:    # vp with no file arguments checks the whole tree
        done = ['no files to format or lint']
    elif 'lint' in own:
        done = [f'lint ({len(own["lint"])} project command(s))']
        if not own['lint']:
            _say(prog, f'note: no lint command configured (precheck.lint in {PROJECT_INDEX} is empty)')
        for step in own['lint']:
            _say(prog, shlex.join(step))
            code, _, _ = _run(step, cwd=top, capture=False)
            if code != 0:
                failed.append(f'lint: {shlex.join(step)} (exit {code})')
                run.failed(step)
    elif not vp_proj:
        done = ['no lint']
        _say(prog, f'note: no lint command configured (not a vp project; set precheck.lint in {PROJECT_INDEX})')
    elif check_vp is None:
        done = ['fmt check, lint' if push else 'fmt, lint']
        _say(prog, check_why, err=True)
        failed.append('fmt and lint (no vp)' if check_why == why else "fmt and lint (package.json's check script)")
    else:
        done = ['fmt check, lint' if push else 'fmt, lint']
        fmt = check_vp + (['fmt', '--check'] if push else ['fmt'])
        lint_job = test_job('typecheckJobs')   # vp lint type checks (typeAware): a heavy job where they must be
        steps = [('fmt check' if push else 'fmt', fmt)]
        if lint_job is None:
            failed.append('lint did not run: this machine runs agents\' type checks as heavy jobs '
                          '(ruleGuard.typecheckJobs) and no `heavy` is on PATH; it never runs bare')
        else:
            steps.append(('lint', lint_job + check_vp + ['lint']))
        for label, step in steps:
            _say(prog, ' '.join(step))
            code, _, _ = _run(step + ['--no-error-on-unmatched-pattern'] + paths, cwd=top, capture=False)
            if code != 0:
                run.failed(step + ['--no-error-on-unmatched-pattern'] + paths)
                failed.append(f'{label} (exit {code}' + (': heavy gave up waiting for memory, heavy.slice is full; '
                                                         'run it again later' if label == 'lint' and lint_job
                                                         and code == 76 else '') + ')')
    if catalogs:
        cmd = ['node', CATALOG_CHECK]
        _say(prog, shlex.join(cmd))
        code, _, _ = _run(cmd, cwd=top, capture=False)
        if code != 0:
            failed.append(f'i18n catalogs (exit {code}): run `vp run i18n:generate` in the affected app')
            run.failed(cmd)
        done.append('i18n catalogs')
    code, dirty, _ = _run([GIT, '-C', top, 'status', '--porcelain', '--untracked-files=no'], timeout=60)
    if push and not differ and code == 0 and dirty.strip():
        _say(prog, 'note: uncommitted changes to other files are not in the push and not checked')
    if fork_on:
        _say(prog, 'fork checks (fork-checks.yml\'s node steps; commits to HEAD)')
        if not push and code == 0 and dirty.strip():
            _say(prog, 'note: uncommitted changes are not in the fork checks (they read commits, as CI does)')
        fork_failed, ran = fork_checks(prog, top, base, run)
        failed += fork_failed
        done += ['fork checks'] if ran else []
    record = push and _show(top, base, CHECK_RECORD_CONFIG) is not None
    if record:
        _say(prog, f'check record: the fast parts the commits reach ({CHECK_RECORD_CONFIG} at {base})')
        failed += record_fast_parts(prog, top, base, run)
        done.append('check record fast parts')
    tests = touched_tests(top, files) if tests_on else []
    if settings:
        tests.extend(t for t in regular_files(top, SETTINGS_TESTS) if t not in tests)
    if kits:
        suite, problem = kit_tests(prog, top, kits)
        if suite is None:
            failed.append(problem)
        else:
            tests.extend(t for t in suite if t not in tests)
    own_tests, skipped = own.get('test') if tests_on else None, []
    if own_tests is None and not vp_proj and any(_own_runner(t) is None for t in tests):
        skipped = [t for t in tests if _own_runner(t) is None]
        tests = [t for t in tests if t not in skipped]
        _say(prog, f'note: no test command configured (not a vp project; set precheck.test in {PROJECT_INDEX}): '
                   f'{len(skipped)} touched test file(s) not run ({", ".join(skipped[:5])}'
                   f'{", ..." if len(skipped) > 5 else ""})')
    elif own_tests == []:
        _say(prog, f'note: no test command configured (precheck.test in {PROJECT_INDEX} is empty)')
    cmds = test_commands(tests, vp or ['vp'], own_tests)
    vitest = [*(vp or ['vp']), 'test', 'run']
    report = ['--reporter=default', '--reporter=json', f'--outputFile.json={os.path.join(run.path, VITEST_REPORT)}']
    what = f'{len(tests)} test file(s)' if own_tests is None else f'{len(cmds)} test command(s)'
    if cmds:
        gate = shutil.which('t3-capacity')
        if gate:
            code, out, err = _run([gate] + (['--kind', kind] if kind else []), timeout=30)
            last = (out.strip().splitlines() or err.strip().splitlines() or [f'exit {code}'])[-1]
            if code not in (0, 1):     # not an answer: a wrong call (exit 2), or no answer in time (124)
                _say(prog, f'capacity check failed (exit {code}): {last[:200]}: the {what} did '
                           'not run' + (f' (exit 2 is a wrong call: this {gate} likely does not take --kind; run '
                                        'fork-precheck without --kind)' if kind and code == 2 else '')
                     + (f'; already failed: {", ".join(failed)}' if failed else ''), err=True)
                if failed:     # a failure already seen wins over the wrong call
                    _say(prog, 'FAILED: ' + '; '.join(failed))
                    return 1
                return 2
            if code == 1 and failed:
                _say(prog, f'capacity check: {last}: the {what} did not run')
                _say(prog, 'FAILED: ' + '; '.join(failed))
                return 1
            if code == 1:
                _say(prog, f'capacity check: {last}: the {what} did not run; run fork-precheck '
                           'again later')
                return 3
            _say(prog, f'capacity check: {last}')
        else:
            _say(prog, 'note: no t3-capacity on this machine: the tests run without a capacity check')
        job = test_job()
        if job is None:
            failed.append(f'the {what} did not run: this machine runs agents\' tests as heavy jobs '
                          '(ruleGuard.testJobs) and no `heavy` is on PATH; they never run bare')
        for cmd in cmds if job is not None else []:
            ours = own_tests is None and cmd[:len(vitest)] == vitest   # vitest's report names the failed files
            cmd = job + cmd
            _say(prog, ' '.join(cmd))
            code, _, _ = _run(cmd + report if ours else cmd, cwd=top, capture=False)
            if code != 0:
                only = vitest_failed(run, top) if ours else None
                run.failed(job + vitest + only if only else cmd)
                failed.append(f'{" ".join(cmd)} (exit {code}' + (': heavy gave up waiting for memory, heavy.slice is '
                                                                 'full; run it again later' if job and code == 76
                                                                 else '') + ')')
    elif tests_on and own_tests is None and not skipped:
        _say(prog, 'no test file is touched by the change')
    if failed:
        _say(prog, 'FAILED: ' + '; '.join(failed))
        return 1
    _say(prog, f'OK: {", ".join(done)}' + (f' and {what}' if cmds else ''))
    return 0


# fork-quickfix --------------------------------------------------------------------------------------------------

QUICKFIX_SUBJECT = 'Format the changed files (fork-quickfix fmt)'
QUICKFIX_PENDING = 'fork-quickfix-pending'   # in the clone's .git, only while fmt runs: JSON {head, files} it got
QUICKFIX_HEADS = 'fork-quickfix-heads'       # in the clone's .git: each PR head it fetched (commits once on origin)
QUICKFIX_KINDS = ('fmt',)
QUICKFIX_USAGE = """usage: fork-quickfix PR fmt [-R OWNER/REPO] [--repo URL] [--into DIR] [--trailer LINE]... [--no-push]

For a mechanical CI red: formats the files the pull request changes against its base (`vp fmt`), commits them as one
commit (""" + QUICKFIX_SUBJECT + """, each --trailer LINE at its end) and pushes it to the pull request's branch as a
plain fast-forward (never forced). The pull request is read from OWNER/REPO, by default the fork (""" + FORK_REPO + """);
only an open one whose branch is in that repository. It works in its own clone, DIR/quickfix-OWNER-REPO-PR
(fork-clone's DIR; URL by default https://github.com/OWNER/REPO, and a URL that names another repository than
OWNER/REPO is refused; a local path or file:// URL is taken as is), never in the checkout you are in. gh and git push use your usual
credentials. Exit 0: pushed, or nothing to format (said so); 1: fmt failed, the branch moved since gh read it, or the
push was refused (run again); 2: a wrong call, gh failed, or a pull request or clone it will not touch (one whose
branch is the repository's default branch, too). A failed fmt or commit undoes fmt's changes in that same run. Run
again: a pushed fix leaves nothing to format; a run killed while fmt ran (its files left formatted, uncommitted) or
before its commit was pushed is done again from the pull request's head, and so is a pull request rebased or
force-pushed since (commits that were on its branch before are dropped); changes or commits in the clone it did not
make are left alone (exit 2), except edits made to the files fmt was formatting when its run was killed. The push
goes only onto the head it read: a branch moved or deleted since is not pushed (exit 1)."""


def _quickfix_args(argv):
    args, opts, pos = list(argv), {'repo': None, 'url': None, 'into': None, 'trailers': [], 'push': True}, []
    while args:
        a = args.pop(0)
        if a == '-R' and args:
            opts['repo'] = args.pop(0)
        elif a == '--repo' and args:
            opts['url'] = args.pop(0)
        elif a == '--into' and args:
            opts['into'] = args.pop(0)
        elif a == '--trailer' and args and args[0].strip() and '\n' not in args[0]:
            opts['trailers'].append(args.pop(0).strip())
        elif a == '--no-push':
            opts['push'] = False
        elif not a.startswith('-'):
            pos.append(a)
        else:
            return None
    if len(pos) != 2 or not pos[0].isdigit() or pos[1] not in QUICKFIX_KINDS:
        return None
    opts['pr'], opts['kind'] = pos
    return opts


def _quickfix_ready(prog, dest, head):
    """The clone at the pull request's head with a clean tree: a killed run's fmt changes are undone (the marker names
    the files fmt got; a change to any other file is not fmt's) and its own unpushed commits dropped; anyone else's
    changes or commits refuse (False)."""
    pending = os.path.join(dest, '.git', QUICKFIX_PENDING)
    if os.path.exists(pending):
        try:
            with open(pending) as f:
                fmt_files = set(json.load(f)['files'])
        except (OSError, ValueError, KeyError, TypeError):
            fmt_files = set()     # unreadable or older: no change is known to be fmt's
        code, out, err = _git(dest, 'diff', '--name-only', '-z', 'HEAD')
        if code != 0:
            _say(prog, f'cannot list the changes a killed run left: {err.strip()[:200]}', err=True)
            return False
        others = [f for f in out.split('\0') if f and f not in fmt_files]
        if others:
            _say(prog, f'{dest} has uncommitted changes fork-quickfix did not make: left alone ({others[0][:120]})',
                 err=True)
            return False
        if out.strip('\0'):
            _say(prog, 'note: a run killed while fmt ran left formatted files uncommitted: undone, formatting again')
        code, _, err = _git(dest, 'reset', '-q', '--hard', 'HEAD')
        if code != 0:
            _say(prog, f'cannot undo them: {err.strip()[:200]}', err=True)
            return False
        os.unlink(pending)
    code, status, err = _git(dest, 'status', '--porcelain', '--untracked-files=no')
    if code != 0 or status.strip():
        first = ((status or err).strip().splitlines() or [f'exit {code}'])[0][:120]
        _say(prog, f'{dest} has uncommitted changes fork-quickfix did not make: left alone ({first})', err=True)
        return False
    code, cur, _ = _git(dest, 'rev-parse', '--abbrev-ref', 'HEAD')
    if code != 0 or cur.strip() != head:
        _say(prog, f'{dest} is on {cur.strip() or "nothing"}, not {head}: left alone', err=True)
        return False
    # Commits on the branch but not at the fetched head: those that once were on origin (a head this command fetched
    # before, or any earlier value of origin/<head> in its reflog: the PR was rebased or force-pushed since) are safe
    # to drop; of the others, only this command's own unpushed commits may be.
    _, seen, _ = _git(dest, 'reflog', 'show', '--format=%H', f'refs/remotes/origin/{head}')
    try:
        with open(os.path.join(dest, '.git', QUICKFIX_HEADS)) as f:
            seen += '\n' + f.read()
    except OSError:
        pass
    once = sorted({o for o in seen.split() if re.fullmatch(r'[0-9a-f]{40,64}', o)})
    code, subjects, err = _git(dest, 'log', '--ignore-missing', '--format=%s', f'refs/remotes/origin/{head}..HEAD',
                               '--not', *once)
    if code != 0:
        _say(prog, f'cannot compare {head} with origin/{head}: {err.strip()[:200]}', err=True)
        return False
    own = [s for s in subjects.splitlines() if s]
    if any(s != QUICKFIX_SUBJECT for s in own):
        _say(prog, f'{dest}: {head} has commits of its own that never were on origin/{head}: left alone', err=True)
        return False
    if own:
        _say(prog, f'note: dropping {len(own)} unpushed fork-quickfix commit(s) of an earlier run')
    # at origin's head: a reused clone's branch may be behind it (fork-clone fast-forwards only a clean one) or, after
    # a rebase or force-push, beside it; only commits once on origin or of its own were found above, so nothing
    # anyone made is lost
    code, _, err = _git(dest, 'reset', '-q', '--hard', f'refs/remotes/origin/{head}')
    if code != 0:
        _say(prog, f'cannot move {head} to origin/{head}: {err.strip()[:200]}', err=True)
        return False
    return True


def _quickfix_install(prog, work, dest):
    """The install again when the pull request's pnpm-lock.yaml is not the one installed (fmt as the branch pins it);
    fork-clone's markers, so a stopped install is done again by either command. False: it failed."""
    lock_hash, record = _lock_hash(dest), os.path.join(dest, '.git', INSTALLED)
    try:
        with open(record) as f:
            installed = f.read().strip()
    except OSError:
        installed = None
    pending = os.path.join(dest, '.git', PENDING)
    if not lock_hash or lock_hash == installed and not os.path.exists(pending):
        return True
    open(pending, 'w').close()
    if _install(prog, work, dest) is None:
        return False
    with open(record, 'w') as f:
        f.write(lock_hash + '\n')
    os.unlink(pending)
    return True


def _quickfix_commit(prog, dest, vp, files, paths, trailers):
    """fmt on the files, then one commit of the pull request's files it changed: (None, how many) when committed,
    else (exit code, 0); the caller undoes fmt's changes either way."""
    _say(prog, f'vp fmt on {len(files)} changed file(s)')
    code, _, _ = _run(vp + ['fmt', '--no-error-on-unmatched-pattern', *paths], cwd=dest, capture=False)
    if code != 0:
        _say(prog, f'vp fmt failed (exit {code}): its changes undone, nothing committed or pushed', err=True)
        return 1, 0
    code, out, err = _git(dest, 'diff', '--name-only', '-z')
    if code != 0:
        _say(prog, f'cannot list the formatted files: {err.strip()[:200]}', err=True)
        return 1, 0
    # only the pull request's files that fmt changed: anything else is not this commit's to push
    changed = [f for f in out.split('\0') if f]
    formatted = [f for f in changed if f in files]
    if len(formatted) < len(changed):
        _say(prog, f'note: {len(changed) - len(formatted)} changed file(s) outside the pull request left out and '
                   'undone')
    if not formatted:
        _say(prog, f'nothing to format: the {len(files)} changed file(s) are formatted already')
        return 0, 0
    message = QUICKFIX_SUBJECT + (('\n\n' + '\n'.join(trailers)) if trailers else '')
    # --no-verify: the repository's pre-commit hook would run this same fmt again, and its lint is not what this
    # commit fixes (a lint red would block a formatting-only fix)
    code, _, err = _git(dest, 'commit', '-q', '--no-verify', '-m', message, '--', *formatted)
    if code != 0:
        _say(prog, f'git commit failed: {err.strip()[:300]}', err=True)
        return 1, 0
    return None, len(formatted)


def quickfix(argv):
    prog = 'fork-quickfix'
    if argv[:1] in (['-h'], ['--help']):
        print(QUICKFIX_USAGE)
        return 0
    o = _quickfix_args(argv)
    if o is None:
        print(QUICKFIX_USAGE, file=sys.stderr)
        return 2
    repo = o['repo'] or FORK_REPO
    local = o['url'] and (o['url'].startswith('file://') or o['url'].startswith('/'))
    if o['url'] and not local and facts.remote_key(o['url']) != facts.remote_key(f'https://github.com/{repo}'):
        _say(prog, f'--repo {o["url"]} is not {repo}: the pull request is read from one and pushed to the other; '
                   'left alone', err=True)
        return 2
    code, out, err = _run([GH, 'pr', 'view', o['pr'], '-R', repo, '--json',
                           'url,number,state,headRefName,headRefOid,baseRefName,isCrossRepository'], timeout=60)
    try:
        view = json.loads(out)
        url, head, oid, base = view['url'], view['headRefName'], view['headRefOid'], view['baseRefName']
    except (ValueError, KeyError, TypeError):
        _say(prog, f'cannot read pull request {o["pr"]} in {repo}: '
                   f'{(err or out).strip()[:300] or f"gh exit {code}"}', err=True)
        return 2
    if view.get('state') != 'OPEN':
        _say(prog, f'{url} is {view.get("state")}, not open: nothing to fix', err=True)
        return 2
    if view.get('isCrossRepository'):
        _say(prog, f'{url}: its branch is in another repository: fork-quickfix pushes only to {repo}', err=True)
        return 2
    if head == base:
        _say(prog, f'{url}: its branch is its base ({base}): left alone', err=True)
        return 2
    remote = o['url'] or f'https://github.com/{repo}'
    code, out, err = _run([GIT, 'ls-remote', '--symref', remote, 'HEAD'])
    default = re.search(r'^ref: refs/heads/(\S+)\s+HEAD$', out, re.M) if code == 0 else None
    if not default:
        _say(prog, f'cannot read the default branch of {repo}: {(err or out).strip()[:200] or f"git exit {code}"}',
             err=True)
        return 1
    if head == default[1]:
        _say(prog, f'{url}: its branch is {repo}\'s default branch ({head}): never pushed to; left alone', err=True)
        return 2
    _say(prog, f'{url}: {head} at {oid[:9]}, base {base}')
    name = f'quickfix-{repo.replace("/", "-")}-{o["pr"]}'
    work = os.path.abspath(os.path.expanduser(o['into'] or os.environ.get('FORK_WORK_DIR') or '~/work'))
    os.makedirs(work, exist_ok=True)
    lock = open(os.path.join(work, f'.{name}.quickfix.lock'), 'a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        _say(prog, f'another fork-quickfix of {o["pr"]} is running: wait for it', err=True)
        return 2
    # no install there: a reused clone's branch can still be the PR's old head (before a force-push), and installing
    # its lockfile could fail every run; the install comes once the clone is at the head just read
    if clone([name, head, '--repo', remote, '--into', work], install=False) != 0:
        return 2
    dest = os.path.join(work, name)
    code, _, err = _git(dest, 'fetch', '-q', '--no-tags', 'origin', f'+refs/heads/{head}:refs/remotes/origin/{head}',
                        f'+refs/heads/{base}:refs/remotes/origin/{base}')
    if code != 0:
        _say(prog, f'cannot fetch {head} and {base}: {err.strip()[:300]}', err=True)
        return 1
    _, now, _ = _git(dest, 'rev-parse', f'refs/remotes/origin/{head}')
    if now.strip() != oid:
        _say(prog, f'{head} moved since gh read it ({oid[:9]} -> {now.strip()[:9]}): nothing done; run again',
             err=True)
        return 1
    with open(os.path.join(dest, '.git', QUICKFIX_HEADS), 'a') as f:
        f.write(oid + '\n')
    if not _quickfix_ready(prog, dest, head):
        return 2
    if not _quickfix_install(prog, work, dest):
        return 1
    # the tree was clean before the install: a tracked file it changed is the install's, never this commit's; undone
    # so that while fmt runs every change is fmt's
    code, out, err = _git(dest, 'status', '--porcelain', '--untracked-files=no')
    if code != 0 or out.strip() and _git(dest, 'reset', '-q', '--hard', 'HEAD')[0] != 0:
        _say(prog, f'cannot undo what the install changed: {err.strip()[:200]}', err=True)
        return 1
    if out.strip():
        _say(prog, 'note: the install changed tracked files: undone')
    changed, problem = changed_paths(dest, f'refs/remotes/origin/{base}', committed=True)
    if changed is None:
        _say(prog, problem, err=True)
        return 2
    files = regular_files(dest, changed)
    if not files:
        _say(prog, f'no changed files against {base}: nothing to format')
        return 0
    vp, why = vp_cmd(dest)
    if vp is None:
        _say(prog, why, err=True)
        return 1
    paths = [f if not f.startswith('-') else f'./{f}' for f in files]
    marker = os.path.join(dest, '.git', QUICKFIX_PENDING)
    with open(marker, 'w') as f:
        json.dump({'head': oid, 'files': files}, f)
    try:
        code, formatted = _quickfix_commit(prog, dest, vp, files, paths, o['trailers'])
    finally:
        # whatever happened (a commit made, fmt failed, an exception or ^C): the tree goes back to clean and the
        # marker goes, so only a killed run leaves one, and the next run never undoes edits made after a failure
        _git(dest, 'reset', '-q', '--hard', 'HEAD')
        os.unlink(marker)
    if code is not None:
        return code
    _, sha, _ = _git(dest, 'rev-parse', 'HEAD')
    sha = sha.strip()
    if not o['push']:
        _say(prog, f'committed {sha[:9]} ({formatted} file(s) formatted) in {dest}: not pushed (--no-push)')
        return 0
    # a fast-forward onto the head that was read and nothing else: the lease refuses a branch deleted (or moved) since,
    # which a plain push would create again
    code, _, err = _git(dest, 'push', '-q', f'--force-with-lease=refs/heads/{head}:{oid}', 'origin',
                        f'HEAD:refs/heads/{head}')
    if code != 0:
        _say(prog, f'push refused, nothing forced ({(err.strip().splitlines() or [f"exit {code}"])[-1][:200]}): '
                   'run fork-quickfix again (a moved branch is formatted again)', err=True)
        return 1
    _say(prog, f'pushed {sha[:9]} to {head} ({formatted} file(s) formatted): {url}')
    return 0
