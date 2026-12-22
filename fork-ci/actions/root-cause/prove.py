"""prove: does a bug-fix pull request's regression test fail on the code from before the fix?

In a checkout of the pull request's head, the named test files run twice with the caller's command: first as they are
(the control: a test that fails here proves nothing about the fix), then with every changed file that is no test file
put back as it was at the merge base (a file the pull request adds is removed, one it deletes or renames comes back
under its old name). The test files stay as they are at the head. A failure then is `fails-on-base` (the test proves
the fix), a pass `passes-on-base` (it does not), anything that stops the comparison `could-not-run`. A base failure
whose output shows the test could not load (a module or export the fix adds) is still a failure, marked load error.

Nothing is stored: the checkout is reset to its head afterwards, so a second run starts from the same tree.
"""
import os, re, secrets, shlex, signal, subprocess

TIMEOUT = 900   # seconds for one run of the tests
TAIL = 40   # output lines kept for the report
WIDTH = 300   # characters kept of one output line
LOAD_ERROR = re.compile(r'ModuleNotFoundError|ImportError|SyntaxError|Cannot find module|ERR_MODULE_NOT_FOUND'
                        r'|does not provide an export named|Failed to (?:load url|resolve import)')
# The test command runs the pull request's code: no token, and none of the runner's files that change later steps.
HIDDEN_ENV = re.compile(r'TOKEN|SECRET|PASSWORD|^ACTIONS_|^GITHUB_(?:ENV|PATH|OUTPUT|STATE|STEP_SUMMARY)$',
                        re.IGNORECASE)


# As git-clean's (git_clean.test.py pins them): no global or system config or attributes, no hooks, fsmonitor,
# commit-graph or replace refs.
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_ATTR_NOSYSTEM': '1'}
GIT_SAFE = ('-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-c', 'core.commitGraph=false',
            '-c', 'core.attributesFile=/dev/null', '--no-replace-objects')


class CouldNotRun(Exception):
    """The comparison could not be made: the proof is could-not-run."""


def _git(path, *args, stdin=None):
    r = subprocess.run(['git', *GIT_SAFE, '--literal-pathspecs', '-C', path, *args], input=stdin, text=True,
                       errors='replace', capture_output=True, env={**os.environ, **GIT_ENV})
    if r.returncode:
        raise CouldNotRun(f'git {args[0]} failed: {(r.stderr or "").strip()[:200]}')
    return r.stdout


def tail(text):
    lines = (text or '').rstrip('\n').split('\n')
    return '\n'.join(line[:WIDTH] for line in lines[-TAIL:])


def run_tests(path, command, files, env):
    """(exit code, output) of the command with {files} replaced by the quoted file names; its whole process group is
    killed when it runs over TIMEOUT."""
    line = command.replace('{files}', ' '.join(shlex.quote(f) for f in files))
    # No bytecode: a .pyc from the head run has the same size and mtime second as a one-character fix taken out,
    # so Python would run the head's code again on the base.
    env = {**{k: v for k, v in env.items() if not HIDDEN_ENV.search(k)}, 'PYTHONDONTWRITEBYTECODE': '1'}
    p = subprocess.Popen(['bash', '-c', line], cwd=path, env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors='replace', start_new_session=True)
    try:
        out, _ = p.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise CouldNotRun(f'the tests ran over {TIMEOUT // 60} minutes')
    return p.returncode, out


def to_take_out(path, base, is_test):
    """(the changed files that are no test files and exist at `base`, those the pull request adds)."""
    items = _git(path, 'diff', '--name-status', '--no-renames', '-z', base, 'HEAD').split('\0')
    back, added = [], []
    for status, name in zip(items[0::2], items[1::2]):
        if name and not is_test(name):
            (added if status == 'A' else back).append(name)
    return back, added


def take_out(path, base, back, added):
    if back:
        _git(path, 'checkout', base, '--pathspec-from-file=-', '--pathspec-file-nul', stdin='\0'.join(back))
    if added:
        _git(path, 'rm', '-q', '-f', '--pathspec-from-file=-', '--pathspec-file-nul', stdin='\0'.join(added))


def prove(path, head, base, files, command, is_test, env):
    """{'proof', 'reason', 'tail', 'load_error'}. `head` is the pull request's head commit, `base` its merge base;
    `files` the test files to run. Raises CouldNotRun."""
    if _git(path, 'rev-parse', 'HEAD').strip() != head:
        raise CouldNotRun('the checkout is not the pull request\'s head commit')
    if _git(path, 'status', '--porcelain', '--untracked-files=no').strip():
        raise CouldNotRun('the checkout has changes of its own')
    _git(path, 'fetch', '-q', '--no-tags', '--depth=1', 'origin', base)
    back, added = to_take_out(path, base, is_test)
    if not back and not added:
        return {'proof': 'skipped', 'reason': 'the pull request changes only test files: no fix to take out'}
    code, out = run_tests(path, command, files, env)
    if code:
        return {'proof': 'could-not-run', 'reason': 'the tests fail on the head too', 'tail': tail(out)}
    try:
        take_out(path, base, back, added)
        code, base_out = run_tests(path, command, files, env)
    finally:
        _git(path, 'reset', '-q', '--hard', 'HEAD')
    return {'proof': 'fails-on-base' if code else 'passes-on-base', 'reason': '', 'tail': tail(base_out),
            'load_error': bool(code and LOAD_ERROR.search(base_out) and not LOAD_ERROR.search(out))}


def log_block(text):
    """Lines for the log that no line of the test output can turn into a workflow command."""
    token = secrets.token_hex(16)
    return [f'::stop-commands::{token}', *text.split('\n'), f'::{token}::']


def fenced(text):
    fence = '`' * max(3, 1 + max((len(m) for m in re.findall(r'`+', text)), default=0))
    return f'{fence}text\n{text}\n{fence}'
