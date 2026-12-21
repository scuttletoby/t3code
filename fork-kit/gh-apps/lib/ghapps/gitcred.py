"""git-credential-gh-apps (/usr/local/bin): a git credential helper that runs as the agent. For an https request to
github.com for a repository that has a GitHub App set up on this host, it answers with a one-hour token for exactly
that repository (username x-access-token), got from the privileged gh-as (--git-credential).

git sends key=value lines on stdin. Only 'get' is answered, and only for protocol=https, host=github.com (no port, no
user name in the URL) and path OWNER/NAME or OWNER/NAME.git (credential.useHttpPath=true). Anything else, another
repository, no App for it, git credentials off on this host, or any refusal: nothing on stdout and exit 0, so git
asks its next helper (the user's own login). 'store' and 'erase' do nothing.

The rest of this file is the git setting: gh-apps-install --git-credential puts, in each agent user's ~/.gitconfig,
  [credential "https://github.com"]  helper = (empty: resets the list)  helper = THIS  helper = <the user's own>
  useHttpPath = true
and self-check reports when git would ask another helper first (gh auth setup-git, run again, resets the list).
"""
import json, os, subprocess, sys

from . import common as c
from .common import Refused

INPUT_LIMIT = 64 * 1024
USERNAME = 'x-access-token'
URL = 'https://github.com'
HELPER_KEY = f'credential.{URL}.helper'
PATH_KEY = f'credential.{URL}.useHttpPath'
SAVED_KEY = 'gh-apps.savedHelpers'   # the user's own list while setup rewrites it (one value: written at once)
TRUE = ('true', 'yes', 'on', '1')


def note(msg):
    print(f'git-credential-gh-apps: {c.redact(msg)}', file=sys.stderr)


def parse_request(data):
    req = {}
    for line in data.decode('utf-8', 'replace').split('\n'):
        if not line.strip():
            break
        key, sep, value = line.partition('=')
        if sep:
            req[key] = value
    return req


def repo_of(req):
    """OWNER/NAME of a request this helper answers, else None."""
    if req.get('protocol') != 'https' or req.get('host') != c.HOST or 'username' in req:
        return None
    path = req.get('path', '')
    if path.endswith('.git'):
        path = path[:-4]
    return path if c.REPO_RE.match(path) else None


def priv_command(repo):
    """The privileged call (tests replace this function)."""
    return [c.SUDO, '-n', '-u', c.RUN_USER, '--', c.PRIV_AS, '--git-credential', '--repo', repo]


def token_for(repo):
    try:
        if not c.load_config()['git_credential']:
            return None
        c.app_for_repo(repo)
    except Refused:
        return None   # no App here for it (or off): git asks the user's own helper, without a word
    proc = subprocess.run(priv_command(repo), stdin=subprocess.DEVNULL, capture_output=True, cwd='/',
                          env={'PATH': c.SAFE_PATH, 'LANG': 'C.UTF-8'}, timeout=150)
    token = proc.stdout.decode('ascii', 'replace').strip()
    if proc.returncode != 0 or not c.TOKEN_RE.match(token):
        why = c.redact(proc.stderr.decode('utf-8', 'replace'), token).strip().splitlines()
        note(f'{repo}: no App token ({why[-1] if why else "no usable answer"}); git asks its next helper')
        return None
    return token


def main(argv):
    try:
        data = sys.stdin.buffer.read(INPUT_LIMIT)   # read for every action, so git never writes into a closed pipe
        if argv != ['get']:
            return 0
        repo = repo_of(parse_request(data))
        token = token_for(repo) if repo else None
        if token:
            sys.stdout.write(f'username={USERNAME}\npassword={token}\n')
    except Exception as e:   # never a traceback, never a half answer: git asks its next helper
        note(f'{type(e).__name__}; git asks its next helper')
    return 0


# ---------- the git setting

def parse_list(out):
    """`git config --null --list` output -> [(key, value)]; a key with no value has None."""
    entries = []
    for item in out.split('\0'):
        if item:
            key, sep, value = item.partition('\n')
            entries.append((key, value if sep else None))
    return entries


def effective_helpers(entries):
    """The helpers git asks for https://github.com, in order: an empty value resets the list."""
    keys = {'credential.helper', HELPER_KEY.lower(), f'credential.{URL}/.helper'.lower()}
    out = []
    for key, value in entries:
        if key.lower() in keys and value is not None:
            out = [] if value == '' else out + [value]
    return out


def uses_http_path(entries):
    keys = {'credential.usehttppath', PATH_KEY.lower(), f'credential.{URL}/.usehttppath'.lower()}
    values = [v for k, v in entries if k.lower() in keys]
    return bool(values) and (values[-1] is None or values[-1].lower() in TRUE)


def must(result, what):
    code, _out, err = result
    if code != 0:
        raise Refused(f'git config {what} failed: {c.redact(err).strip()}')


def read_saved(git):
    """The user's own helper list saved by a run that had not finished rewriting it, or None."""
    code, out, _err = git(['config', '--global', '--get', SAVED_KEY])
    if code != 0:
        return None
    try:
        saved = json.loads(out)
    except ValueError:
        return None
    if not isinstance(saved, list):
        return None
    return [h for h in saved if isinstance(h, str) and h and h != c.GIT_HELPER]


def setup(git):
    """Make the agent's global helper list for github.com: reset, this helper, then the user's own. git(args) runs
    the fixed git as the agent and returns (code, stdout, stderr). Returns what changed (nothing on a second run)."""
    code, out, _err = git(['config', '--global', '--null', '--get-all', HELPER_KEY])
    current = out.split('\0')[:-1] if code == 0 else []   # --get-all --null: each value ends with a NUL
    saved = read_saved(git)
    if saved is not None:   # a run that stopped while it rewrote the list: the user's own list as it was before
        own = saved
    else:
        own = [h for h in current if h and h != c.GIT_HELPER]
        if not own:   # no github.com helper of the user's: keep the general ones git asked before the reset
            code, out, _err = git(['config', '--null', '--get-all', 'credential.helper'])
            values = out.split('\0')[:-1] if code == 0 else []
            own = [h for h in effective_helpers(('credential.helper', v) for v in values) if h != c.GIT_HELPER]
    want = ['', c.GIT_HELPER] + own
    changed = []
    if current != want:
        if saved is None:   # one git config write: the list is kept even if this run stops before the last --add
            must(git(['config', '--global', SAVED_KEY, json.dumps(own)]), SAVED_KEY)
        git(['config', '--global', '--unset-all', HELPER_KEY])
        for value in want:
            must(git(['config', '--global', '--add', HELPER_KEY, value]), f'--add {HELPER_KEY}')
        changed.append(f'{HELPER_KEY}: {", ".join(repr(v) for v in want)}')
    if saved is not None or current != want:
        must(git(['config', '--global', '--unset-all', SAVED_KEY]), f'--unset-all {SAVED_KEY}')
    code, out, _err = git(['config', '--global', '--bool', '--get', PATH_KEY])
    if out.strip() != 'true':
        must(git(['config', '--global', PATH_KEY, 'true']), PATH_KEY)
        changed.append(f'{PATH_KEY}: true')
    return changed


def remove(git):
    """Take this helper out of the agent's global list (the reset and the user's own helpers stay). True if it was
    there."""
    code, _out, _err = git(['config', '--global', '--unset-all', HELPER_KEY, '^' + c.GIT_HELPER + '$'])
    return code == 0


def problems(git):
    """What stops git from asking this helper first for github.com, as the agent outside any repository."""
    code, out, err = git(['config', '--null', '--list', '--includes'])
    if code != 0:
        return [f'cannot read the git settings: {c.redact(err).strip()}']
    entries = parse_list(out)
    found = []
    helpers = effective_helpers(entries)
    if helpers[:1] != [c.GIT_HELPER]:
        found.append(f'git asks {helpers[0] if helpers else "no helper"!r} first for {URL}, not {c.GIT_HELPER} '
                     '(a later "helper =" line resets the list, as gh auth setup-git writes): run the installer '
                     'again with --git-credential')
    if not uses_http_path(entries):
        found.append(f'{PATH_KEY} is not true: git sends no repository, so the App helper cannot answer')
    return found
