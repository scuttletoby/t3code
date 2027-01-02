"""gardener.align: keep every project repository and this machine in line with the fork's latest release
(fork-kit/gardener/README.md, fork-align). No model calls; a few git and GitHub API reads per run.

What it looks at, each run:
- the fork's latest CI release: the highest ci/vN tag (`git ls-remote`, no API budget) and the ci-release tip;
- each configured repository: its head (`git ls-remote`); only when the head or the latest release changed, its
  project index (.t3code/project.json: forkCi.tag, forkCi.hold) and its skill folders (one tree read per folder);
- the kits installed on this machine (<libexec>/<kit>/current -> versions/<sha>) and the last kit upgrade record
  that `fork-align kits --apply` (root) wrote;
- the T3 build this user runs (<t3Home>/runtime/service-state.json) against the fork's latest app release.

What it does about it:
- `tick` (the user timer): for a repository behind the latest release, with "bump" on and no hold, runs that
  release's own fork-kit/adopt/project.py `pin --open-pr` in a fresh shallow clone (the same pin pull request a
  project's scheduled workflow would open), once per release; a bump pull request closed without merging is
  reported, never reopened. It also runs, as this user, the release's own installer of each kit in "userKits" that is
  not on that release, unless that release changes nothing in it: from a tree of the protected release tip only, and
  a failed (kit, release) once. A kit whose user-kit.json names kits it "needs" comes after them, and waits while one
  of them is not on that release. On a Mac this is the whole job (a launchd agent, gardener-user-install): the kits
  there belong to the user, and "gardener" in "userKits" keeps this program itself on the release;
- `kits --apply` (root, the system timer): checks the protected release tip once, runs each kit's installer
  from that release and its self-check, and on failure restores the previous copy from disk. A failed (kit, release)
  is not tried again until a newer release.

A hold says "stay on this pin until a date": forkCi.hold {"until": "YYYY-MM-DD", "why": ...} in a project index,
or the machine file's "holds". A hold without an end date is drift (reported as an error), an expired one is
reported
too. Results: <stateDir>/latest.json (read by the gardener check `align` and the caretaker) and report.md.

State: every file is written whole (temporary file, then rename), so a stop half-way leaves the last whole
version; a missing or unreadable state file is an empty one (everything is read again); one run at a time (a
lock), and a run again with nothing changed reads only the heads.
"""
import base64, contextlib, datetime, fcntl, glob, hashlib, json, os, re, shutil, subprocess, sys, tarfile, tempfile
import time, urllib.request

_kit = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PLATFORM = sys.platform   # tests only
_common = os.path.join(_kit, 'common')
sys.path.insert(0, _common if os.path.isfile(os.path.join(_common, 'machine_file.py'))
                else os.path.join(os.path.dirname(_kit), 'common'))
import kit_install, machine_file  # noqa: E402

SECTION = 'fork-align'
MACHINE_PATH = None   # tests only
GITHUB = 'https://github.com/'   # tests only
OWNER_UID = 0         # tests only
GH_APPS = '/etc/gh-apps/apps'     # the gh-apps kit's Apps, one NAME.json each with its "repo"
GH_MINT = '/usr/local/libexec/gh-apps/gh-mint'
TOKEN_RE = re.compile(r'[A-Za-z0-9_.-]{20,4096}')
RESET_MAX = 3700      # GitHub's limits reset within the hour: a later time in an answer is not believed
REQ = machine_file.REQUIRED
MachineFileError = machine_file.MachineFileError
STATE_VERSION = 1
TAG_RE = re.compile(r'^ci/v([0-9]+)$')
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
REPO_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$')
DATE_RE = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
DIR_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
REL_RE = re.compile(r'^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$')
PR_RE = re.compile(r'https://github\.com/([^/\s]+/[^/\s]+)/pull/([0-9]+)')
KITS_UNIT = 'fork-align-kits'      # the system timer and service of `kits --apply` (systemd/)
KITS_MARGIN = datetime.timedelta(minutes=30)   # after its due time: the kits run itself, then the next tick
SKILL_DIRS = ('.claude/skills', '.agents/skills', 'Skills', 'skills')


class Unreadable(Exception):
    pass


class Limited(Unreadable):
    """GitHub's limit for calls without a login (60 an hour, shared by every program behind this address) is used up:
    not a refusal, a wait until `reset`."""

    def __init__(self, reset):
        super().__init__(f"GitHub's anonymous API limit (60 an hour for this address) is used up until {_iso(reset)}")
        self.reset = reset


class Busy(Exception):
    """Another fork-align run is doing what this one would: this one has nothing to add."""


class NotYet(Exception):
    """Git and the protected branch API still show different releases."""


# ---- config ---------------------------------------------------------------------------------------------------

def _repo(v):
    return None if REPO_RE.match(v) and v.split('/')[1] not in ('.', '..') else 'must be OWNER/NAME'


def _path(v):
    return None if (os.path.isabs(v) or v.startswith('~/')) and '\0' not in v else \
        'must be an absolute path or start with "~/"'


def _date(v):
    if not DATE_RE.match(v):
        return 'must be YYYY-MM-DD'
    try:
        datetime.date.fromisoformat(v)
    except ValueError:
        return 'is not a date'
    return None


def _rel(v):
    return None if REL_RE.match(v) and '..' not in v.split('/') else 'must be a relative path in the release'


def _strings(check=None):
    def f(v):
        for x in v:
            if not isinstance(x, str):
                return 'must be a list of strings'
            if check and check(x):
                return f'{x!r} {check(x)}'
        return None
    return f


def parse(section, where):
    s = machine_file.fields(section, {
        'source': (str, REQ, _repo),
        'stateDir': (str, '~/.local/state/fork-align', _path),
        'gh': (str, 'gh', None),
        'git': (str, 'git', None),
        'repos': (list, [], None),
        'skillDirs': (list, list(SKILL_DIRS), _strings(_rel)),
        'holds': (list, [], None),
        'libexec': (str, '/usr/local/libexec', _path),
        'kits': (list, [], None),
        'kitsState': (str, '/var/lib/fork-align/kits.json', _path),
        'userKits': (list, [], None),
        't3Home': (str, '~/.t3', _path),
        'retryMinutes': (int, 60, lambda v: None if 1 <= v <= 10080 else 'must be 1 to 10080'),
    }, where)
    s['repos'] = [machine_file.fields(r, {'repo': (str, REQ, _repo), 'bump': (bool, True, None)},
                                      f'{where}.repos[{i}]') for i, r in enumerate(s['repos'])]
    s['holds'] = [machine_file.fields(h, {
        'what': (str, REQ, lambda v: None if REPO_RE.match(v) or re.match(r'^kit:[a-z0-9][a-z0-9._-]*$', v)
                 else 'must be OWNER/NAME or kit:NAME'),
        'until': (str, REQ, _date), 'why': (str, REQ, None)}, f'{where}.holds[{i}]')
        for i, h in enumerate(s['holds'])]
    s['kits'] = [machine_file.fields(k, {
        'dir': (str, REQ, lambda v: None if DIR_RE.match(v) else 'must be a kit folder name'),
        'bootstrap': (str, 'fork-kit/common/bootstrap.sh', _rel),
        'args': (list, [], _strings(lambda v: None if re.match(r'^--[a-z][a-z-]*$|^[a-z][a-z0-9-]*$', v)
                                    else 'must be an option or a kit name')),
        'selfCheck': (list, [], _strings(lambda v: None if re.match(r'^[A-Za-z0-9._/-]+$', v) else
                                         'must be a plain word')),
    }, f'{where}.kits[{i}]') for i, k in enumerate(s['kits'])]
    if len({k['dir'] for k in s['kits']}) != len(s['kits']):
        raise MachineFileError(f'{where}.kits: a kit is given twice')
    for k in s['kits']:
        for arg in k['args']:
            if arg in ('--repo', '--archive', '--release-branch') or '--source'.startswith(arg) or '--sha'.startswith(arg):
                raise MachineFileError(f'{where}.kits: {k["dir"]}: release and source are set by fork-align')
    s['userKits'] = [machine_file.fields(k, {
        'dir': (str, REQ, lambda v: None if DIR_RE.match(v) else 'must be a kit folder name'),
        'args': (list, [], _strings(lambda v: 'must not uninstall' if re.match(r'--(u|report-u)', v) else
                                    'must be one line' if not v or not v.isprintable() else None)),
    }, f'{where}.userKits[{i}]') for i, k in enumerate(s['userKits'])]
    if len({k['dir'] for k in s['userKits']}) != len(s['userKits']):
        raise MachineFileError(f'{where}.userKits: a kit is given twice')
    names = [r['repo'] for r in s['repos']]
    if len(set(names)) != len(names):
        raise MachineFileError(f'{where}.repos: a repository is given twice')
    return s


def load():
    path = MACHINE_PATH or machine_file.default_path()
    return parse(machine_file.read_section(SECTION, path=path, owner_uid=OWNER_UID), f'{path}: {SECTION}')


def expand(path):
    return os.path.join(os.path.expanduser('~'), path[2:]) if path.startswith('~/') else path


# ---- small helpers --------------------------------------------------------------------------------------------

def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)


def write_json(path, data, mode=0o600):
    """Whole or not at all: a stop half-way keeps the last whole file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.' + os.path.basename(path) + '.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write('\n')
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_text(path, text, mode=0o600):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.' + os.path.basename(path) + '.')
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def read_state(path):
    """The last state, or an empty one when it is missing, unreadable or of another version."""
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {'version': STATE_VERSION}
    if not isinstance(data, dict) or data.get('version') != STATE_VERSION:
        return {'version': STATE_VERSION}
    return data


_clock, _sleep = time.time, time.sleep   # tests replace them
POLL_SECONDS = 5
STEP_SLACK = 300      # the holder's own work between two outside calls


class Lock:
    """One run at a time, for every subcommand that writes. The holder names itself in <path>.holder: its pid, what
    it runs, the release it works on and the time its current step must end by (each outside call moves it on by
    that call's own timeout, Env.step). Another run then skips (Busy) when the holder does the same thing, waits while
    the holder keeps within that time, and stops (Unreadable) for a holder past it, or for a lock held twice in a row
    by a process with no live record (not a fork-align run). A holder that dies releases the flock with it."""

    def __init__(self, path, what='', target=''):
        self.path, self.record = path, path + '.holder'
        self.what, self.target = what, target or ''

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            self._wait()
            self.step('start', 0)
        except BaseException:
            os.close(self.fd)
            raise
        return self

    def _wait(self):
        unnamed, said = 0, None
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                pass
            h = self.holder()
            if h is None:
                unnamed += 1
                if unnamed > 1:
                    raise Unreadable(f'{self.path} is held by a process that is not a fork-align run (no live '
                                     f'record in {self.record}): find it with fuser {self.path}')
            else:
                unnamed = 0
                who = f'pid {h["pid"]} (fork-align {h["what"]} {h["target"][:12]}'.rstrip() + ')'
                if self.target and (h['what'], h['target']) == (self.what, self.target):
                    raise Busy(f'{who} is doing the same')
                if _clock() > h['until']:
                    raise Unreadable(f'{who} is stuck: its step "{h["step"]}" should have ended at '
                                     f'{_iso(h["until"])}; it holds {self.path}')
                if said != (h['pid'], h['step']):
                    said = (h['pid'], h['step'])
                    print(f'fork-align: waiting for {who}, at "{h["step"]}" until {_iso(h["until"])} at the latest',
                          file=sys.stderr, flush=True)
            _sleep(POLL_SECONDS)

    def holder(self):
        """The holder's record, or None when it is missing, broken or names a process that is gone."""
        try:
            with open(self.record, encoding='utf-8') as f:
                h = json.load(f)
            pid, until = h['pid'], float(h['until'])
            if not isinstance(pid, int) or pid <= 0:
                return None
            os.kill(pid, 0)
        except PermissionError:
            pass                                  # alive, as another user
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        return {'pid': pid, 'until': until, 'what': str(h.get('what', '')), 'target': str(h.get('target', '')),
                'step': str(h.get('step', ''))}

    def step(self, name, seconds):
        write_json(self.record, {'pid': os.getpid(), 'what': self.what, 'target': self.target, 'step': name,
                                 'until': _clock() + seconds + STEP_SLACK}, 0o644)

    def __exit__(self, *exc):
        try:
            os.unlink(self.record)
        except OSError:
            pass
        os.close(self.fd)


def _iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')


# ---- the outside world: every network and process call goes through Env (tests replace it) ---------------------

class Env:
    def __init__(self, cfg):
        self.gh, self.git = cfg['gh'], cfg['git']
        self.step = lambda name, seconds: None   # a Lock's step while one is held

    def run(self, args, cwd=None, timeout=600, env=None, text=''):
        """text: the program's stdin (what may not stand on a command line)."""
        self.step(' '.join(os.path.basename(a) for a in args[:2]), timeout)
        e = dict(os.environ, GIT_TERMINAL_PROMPT='0', GH_PROMPT_DISABLED='1', **(env or {}))
        try:
            return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, input=text, env=e)
        except (OSError, subprocess.TimeoutExpired) as ex:
            return subprocess.CompletedProcess(args, 127, '', str(ex))

    def ls_remote(self, repo, *refs):
        r = self.run([self.git, 'ls-remote', f'https://github.com/{repo}', *refs], timeout=120)
        if r.returncode:
            raise Unreadable(f'git ls-remote {repo}: {(r.stderr or "failed").strip()[-200:]}')
        out = {}
        for line in r.stdout.splitlines():
            sha, _, ref = line.partition('\t')
            out[ref] = sha
        return out

    def api(self, path):
        """Parsed JSON, or None for 404."""
        r = self.run([self.gh, 'api', path], timeout=120)
        if r.returncode:
            if 'HTTP 404' in r.stderr or 'Not Found' in r.stderr:
                return None
            raise Unreadable(f'gh api {path}: {(r.stderr or "failed").strip()[-200:]}')
        try:
            return json.loads(r.stdout)
        except ValueError:
            raise Unreadable(f'gh api {path}: not JSON') from None

    def app_token(self, repo):
        """(root) A token of the gh-apps kit's App for `repo`, or '' on a machine without one."""
        for path in sorted(glob.glob(os.path.join(GH_APPS, '*.json'))):
            try:
                with open(path, encoding='utf-8') as f:
                    mine = json.load(f)['repo'].lower() == repo.lower()
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            if not mine:
                continue
            r = self.run(['/usr/sbin/runuser', '-u', 'ghkeys', '--', GH_MINT, '--app', os.path.basename(path)[:-5]],
                         cwd='/', timeout=180, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})
            token = r.stdout.strip()
            if not r.returncode and TOKEN_RE.fullmatch(token):
                return token
            print(f'fork-align: gh-mint gave no App token ({r.stderr.strip()[-200:]}): asking GitHub without a login',
                  file=sys.stderr, flush=True)
        return ''

    def raw(self, repo, sha, rel):
        url = f'https://raw.githubusercontent.com/{repo}/{sha}/{rel}'
        self.step(f'download {rel}', 60)
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                return resp.read()
        except OSError as e:
            raise Unreadable(f'{url}: {e}') from None

    def archive(self, repo, sha, path, mirror):
        """The archive of release `sha` into `path`, whole or not at all, written by git from `mirror`: a bare copy of
        `repo` that only root can change, which gets just that one commit (only what changed since the copy's last
        commit crosses the network, and git checks each object it gets against its hash). One large anonymous
        codeload download per release was refused with 429 (#2543). A copy git cannot read is made again."""
        g = [self.git, '--git-dir', mirror]
        r = self.run([*g, 'rev-parse', '--is-bare-repository'], timeout=60) if os.path.isdir(mirror) else None
        if not r or r.returncode or r.stdout.strip() != 'true':
            new = mirror + '.new'                 # a stop half-way leaves .new, never a half-made mirror
            shutil.rmtree(new, ignore_errors=True)
            r = self.run([self.git, 'init', '--quiet', '--bare', new], timeout=60)
            if not r.returncode:                  # git's own upkeep inside this unit, not left running after it
                r = self.run([self.git, '--git-dir', new, 'config', 'gc.autoDetach', 'false'], timeout=60)
            if r.returncode:
                raise Unreadable(f'git init {new}: {(r.stderr or "failed").strip()[-200:]}')
            os.chmod(new, 0o700)
            shutil.rmtree(mirror, ignore_errors=True)
            os.rename(new, mirror)
        # the ref is written only once the fetch is whole (git checks every object it needs is there)
        if self.run([*g, 'rev-parse', '--verify', '--quiet', f'refs/releases/{sha}^{{commit}}'],
                    timeout=60).returncode:
            self.step(f'fetch {sha[:12]}', 1800)
            r = self.run([*g, 'fetch', '--quiet', '--depth=1', '--no-tags', f'{GITHUB}{repo}',
                          f'+{sha}:refs/releases/{sha}'], timeout=1800)
            if r.returncode:
                if self.run([*g, 'fsck', '--connectivity-only', '--no-dangling'], timeout=600).returncode:
                    shutil.rmtree(mirror, ignore_errors=True)    # damaged: the next run makes it again
                raise Unreadable(f'git fetch {repo} {sha[:12]}: {(r.stderr or "failed").strip()[-200:]}')
        r = self.run([*g, 'archive', '--format=tar.gz', f'--prefix={repo.split("/")[1]}-{sha}/',
                      '-o', path + '.part', sha], timeout=900)
        if r.returncode:
            shutil.rmtree(mirror, ignore_errors=True)            # the commit is there but unreadable: damaged
            raise Unreadable(f'git archive {sha[:12]}: {(r.stderr or "failed").strip()[-200:]}')
        os.replace(path + '.part', path)

    def keep(self, mirror, shas):
        """Only `shas` stay named in the mirror; git's own upkeep drops the rest in time."""
        r = self.run([self.git, '--git-dir', mirror, 'for-each-ref', '--format=%(refname)', 'refs/releases/'],
                     timeout=60)
        for ref in r.stdout.split() if not r.returncode else []:
            if ref.rsplit('/', 1)[1] not in shas:
                self.run([self.git, '--git-dir', mirror, 'update-ref', '-d', ref], timeout=60)


def _used_up(headers):
    """The time a used-up limit ends, from the answer's X-RateLimit-* headers; None when it was not that."""
    found = {}
    try:
        with open(headers, encoding='latin-1') as f:
            for line in f:
                name, _, value = line.partition(':')
                found[name.strip().lower()] = value.strip()
    except OSError:
        return None
    reset = found.get('x-ratelimit-reset', '')
    return int(reset) if found.get('x-ratelimit-remaining') == '0' and re.fullmatch('[0-9]{1,11}', reset) else None


def protected_branch(env, repo, folder):
    """GitHub's own answer about ci-release, read by root itself over TLS. A login changes only whose limit pays for
    the call, never the answer: the App token where this machine has one, else (or when GitHub refuses it) none."""
    headers = os.path.join(folder, 'headers')
    curl = ['/usr/bin/curl', '-q', '-fsSL', '--proto', '=https', '--tlsv1.2', '--max-redirs', '0', '-D', headers]
    url = f'https://api.github.com/repos/{repo}/branches/ci-release'
    token = env.app_token(repo)
    if token:                                     # on stdin, never on a command line or disk
        r = env.run([*curl, '-K', '-', url], timeout=120, text=f'header = "Authorization: Bearer {token}"\n')
        if not r.returncode:
            return r.stdout
        print(f'fork-align: GitHub did not answer the App token ({r.stderr.strip()[-200:]}): asking without a login',
              file=sys.stderr, flush=True)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(headers)                        # only this call's own headers tell a used-up limit
    r = env.run([*curl, url], timeout=120)
    if r.returncode:
        reset = _used_up(headers)
        if reset is not None:
            raise Limited(reset)
        raise Unreadable(f'cannot read ci-release: {r.stderr.strip()[-200:]}')
    return r.stdout


def users_branch(env, repo, folder):
    """GitHub's answer about ci-release for this user's own kits, read with the user's gh login."""
    return json.dumps(env.api(f'repos/{repo}/branches/ci-release'))


@contextlib.contextmanager
def release_tree(env, repo, parent, latest, tags, root=True):
    """Check the exact protected tip before running any release code. Extract the mirror's archive only once.
    root=False: for this user's own kits, in the user's own state folder. Root never uses that tree."""
    sha = latest['sha']
    folder, mirror = os.path.join(parent, 'releases'), os.path.join(parent, 'mirror.git')
    try:
        if root:
            # The lock lives beside both folders. Check the entire path before using a persistent mirror as root.
            machine_file.read_protected_text(os.path.join(parent, 'kits.lock'), OWNER_UID)
        shutil.rmtree(folder, ignore_errors=True)
        os.mkdir(folder, 0o700)
    except (OSError, MachineFileError) as e:
        raise Unreadable(str(e)) from None
    try:
        # Unlike a standalone bootstrap, align only accepts the tip. Equality proves ancestry without /compare.
        answer = (protected_branch if root else users_branch)(env, repo, folder)
        try:
            branch = json.loads(answer)
            tip = branch['commit']['sha']
            if branch['protected'] is not True or not SHA_RE.fullmatch(sha) or not SHA_RE.fullmatch(tip):
                raise Unreadable(f'{sha} is not the protected ci-release tip')
            if tip != sha:
                if tip in tags and tags[tip][0] < latest['n']:
                    raise NotYet(f'{latest["tag"]} not yet confirmed: protected ci-release still shows {tags[tip][1]}, '
                                 'no kit changed')
                raise Unreadable(f'{sha} is not the protected ci-release tip')
        except (ValueError, KeyError, TypeError):
            raise Unreadable('invalid ci-release branch response') from None
        path = os.path.join(folder, f'{sha}.tar.gz')
        env.archive(repo, sha, path, mirror)
        try:
            top = f'{repo.split("/")[1]}-{sha}'
            with tarfile.open(path, 'r:gz') as t:
                if {m.name.split('/')[0] for m in t.getmembers()} != {top}:
                    raise Unreadable(f'the archive of release {sha[:12]} has the wrong top folder')
                t.extractall(folder, filter='data')
        except (OSError, EOFError, tarfile.TarError) as e:
            raise Unreadable(f'the archive of release {sha[:12]} is broken: {e}') from None
        env.keep(mirror, {sha})
        yield os.path.join(folder, top)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ---- reading ---------------------------------------------------------------------------------------------------

def latest_release(env, source):
    """{'tag', 'sha', 'n', 'releaseTip'}: the highest ci/vN (its commit) and the ci-release branch tip."""
    return releases(env, source)[0]


def releases(env, source):
    """Read the Git tip and all release commits together. An annotated tag names its peeled commit."""
    refs = env.ls_remote(source, 'refs/tags/ci/v*', 'refs/heads/ci-release')
    best, tags = None, {}
    for ref, sha in refs.items():
        name = ref[len('refs/tags/'):] if ref.startswith('refs/tags/') else ''
        peeled = name.endswith('^{}')
        tag = name[:-3] if peeled else name
        m = TAG_RE.fullmatch(tag)
        if not m or ref + '^{}' in refs:
            continue
        n = int(m.group(1))
        tags[sha] = (n, tag)
        if best is None or n > best[0] or (n == best[0] and peeled):
            best = (n, tag, sha)
    if best is None:
        raise Unreadable(f'{source} has no ci/vN tag')
    latest = {'n': best[0], 'tag': best[1], 'sha': best[2], 'releaseTip': refs.get('refs/heads/ci-release', '')}
    return latest, tags


def on_release_branch(env, source, latest):
    """True when the release commit is the ci-release tip or behind it (the check project.py makes). Anyone who can
    push a tag can push a ci/vN tag; only what is on the protected ci-release branch is run on this machine."""
    if latest['sha'] and latest['sha'] == latest['releaseTip']:
        return True
    rel = env.api(f'repos/{source}/compare/{latest["sha"]}...ci-release?per_page=1') or {}
    return rel.get('status') in ('ahead', 'identical')


def _tree(env, repo, sha):
    t = env.api(f'repos/{repo}/git/trees/{sha}')
    return {e['path']: e for e in (t or {}).get('tree', [])}


def read_skills(env, repo, head, dirs):
    """{'<dir>/<name>': tree sha} for each <dir>/<name>/SKILL.md: one tree read per folder on the way (cached) and
    one per skill folder that is there. A link (a folder that points elsewhere) is not a skill folder of its own."""
    trees, found = {}, {}

    def entries(path):
        if path not in trees:
            if not path:
                trees[path] = _tree(env, repo, head)
            else:
                parent, _, name = path.rpartition('/')
                e = (entries(parent) or {}).get(name)
                trees[path] = _tree(env, repo, e['sha']) if e and e.get('type') == 'tree' else None
        return trees[path]

    for d in dirs:
        parent, _, name = d.rpartition('/')
        e = (entries(parent) or {}).get(name)
        if not e or e.get('type') != 'tree':
            continue
        t = env.api(f'repos/{repo}/git/trees/{e["sha"]}?recursive=1') or {}
        tops = {x['path']: x for x in t.get('tree', []) if '/' not in x['path'] and x.get('type') == 'tree'}
        for x in t.get('tree', []):
            top, _, rest = x['path'].partition('/')
            if rest == 'SKILL.md' and top in tops:
                found[f'{d}/{top}'] = tops[top]['sha']
    return found


def read_index(env, repo, head):
    c = env.api(f'repos/{repo}/contents/.t3code/project.json?ref={head}')
    if c is None:
        return None
    try:
        return json.loads(base64.b64decode(c.get('content', '')).decode('utf-8'))
    except ValueError:
        raise Unreadable(f'{repo}: .t3code/project.json is not JSON') from None


def hold_state(hold, today):
    """None, or {'until', 'why', 'state': active|expired|no-end}."""
    if not hold:
        return None
    if not isinstance(hold, dict):
        return {'until': '', 'why': str(hold), 'state': 'no-end'}
    until, why = hold.get('until') or '', str(hold.get('why') or '')
    if not isinstance(until, str) or _date(until):
        return {'until': str(until), 'why': why, 'state': 'no-end'}
    return {'until': until, 'why': why, 'state': 'active' if until >= today else 'expired'}


def machine_hold(cfg, what, today):
    for h in cfg['holds']:
        if h['what'] == what:
            return hold_state(h, today)
    return None


def check_repo(env, cfg, repo, latest, cache, today):
    """One repository's record; reads the index and skills again only when its head or the release changed."""
    rec = {'repo': repo}
    try:
        heads = env.ls_remote(repo, 'HEAD')
        head = heads.get('HEAD')
        if not head:
            raise Unreadable(f'{repo}: no HEAD')
        old = cache.get(repo) or {}
        if old.get('head') == head and old.get('latest') == latest['tag'] and 'index' in old:
            index, skills = old['index'], old.get('skills', {})
        else:
            index = read_index(env, repo, head)
            skills = read_skills(env, repo, head, cfg['skillDirs'])
        cache[repo] = {'head': head, 'latest': latest['tag'], 'index': index, 'skills': skills}
    except Unreadable as e:
        rec.update(status='unreadable', error=str(e))
        return rec
    rec.update(head=head, skills=skills)
    fork_ci = (index or {}).get('forkCi') if isinstance(index, dict) else None
    if repo == cfg['source']:
        rec.update(status='source', tag=latest['tag'])
        return rec
    if not isinstance(fork_ci, dict) or not TAG_RE.match(str(fork_ci.get('tag', ''))):
        rec['status'] = 'not-adopted'
        return rec
    m = TAG_RE.match(fork_ci['tag'])
    rec.update(tag=fork_ci['tag'], sha=fork_ci.get('sha', ''), behind=max(0, latest['n'] - int(m.group(1))))
    hold = hold_state(fork_ci.get('hold'), today) or machine_hold(cfg, repo, today)
    if hold:
        rec['hold'] = hold
    if rec['behind'] == 0:
        rec['status'] = 'current'
    elif hold and hold['state'] == 'active':
        rec['status'] = 'held'
    else:
        rec['status'] = 'behind'
    return rec


def check_kits(cfg, latest, today, prefix=''):
    """Each installed kit (a <libexec>/<dir>/current link to versions/<sha>) against the latest release."""
    out, base = [], prefix + cfg['libexec']
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        link = os.path.join(base, name, 'current')
        if not os.path.islink(link):
            continue
        sha = os.path.basename(os.readlink(link).rstrip('/'))
        rec = {'kit': name, 'sha': sha if SHA_RE.match(sha) else '', 'managed': any(k['dir'] == name
                                                                                    for k in cfg['kits'])}
        hold = machine_hold(cfg, f'kit:{name}', today)
        if hold:
            rec['hold'] = hold
        rec['status'] = ('current' if sha == latest['sha'] else
                         'held' if hold and hold['state'] == 'active' else 'behind')
        out.append(rec)
    return out


def _when(text, form=''):
    """A time from a state file (ISO) or, with form, from systemctl; None for none or a broken one."""
    try:
        t = datetime.datetime.strptime(text, form) if form else datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def kits_timer(env):
    """The kits timer as systemd sees it: {'on', 'running', 'last', 'next'}. A timer that is not installed is off.
    None when systemd does not answer (or this machine has none)."""
    r = env.run(['systemctl', 'show', '--property=Id,ActiveState,LastTriggerUSec,NextElapseUSecRealtime', '--',
                 f'{KITS_UNIT}.timer', f'{KITS_UNIT}.service'], timeout=20, env={'TZ': 'UTC', 'LC_ALL': 'C'})
    units = [dict(ln.split('=', 1) for ln in b.splitlines() if '=' in ln) for b in r.stdout.strip().split('\n\n')]
    units = {u.get('Id'): u for u in units}
    timer, service = units.get(f'{KITS_UNIT}.timer'), units.get(f'{KITS_UNIT}.service')
    if r.returncode or not timer or not service:
        return None
    last, due = (_when(timer.get(k), '%a %Y-%m-%d %H:%M:%S %Z') for k in ('LastTriggerUSec', 'NextElapseUSecRealtime'))
    return {'on': timer.get('ActiveState') == 'active', 'running': service.get('ActiveState') == 'activating',
            'last': last, 'next': due}


def kits_wait(latest, record, timer, cache, now):
    """Until when a kit behind only waits for the kits timer (ISO), or '' when it is really behind: the timer ran after
    the release was first seen here, or it is off, or its turn and KITS_MARGIN passed. The due time is the timer's own.
    cache['kitsWait'] starts with the first release the kit record does not know; a newer one does not start it
    again, so releases that follow each other cannot hide a timer that never runs."""
    running, seen = bool(timer and timer['running']), record.get('latest', '')
    if seen == latest['tag'] and not running:
        cache.pop('kitsWait', None)
        return ''
    wait = cache.get('kitsWait')
    if not isinstance(wait, dict) or wait.get('after') != seen or not _when(wait.get('since')):
        wait = cache['kitsWait'] = {'after': seen, 'since': now.isoformat()}
    since, due = _when(wait['since']), _when(wait.get('due'))
    if timer:
        ran = bool(timer['last'] and timer['last'] > since)
        if not timer['on'] or (ran and not running):
            return ''
        if not due and timer['next'] and timer['next'] > now:
            due = timer['next']
            wait['due'] = due.isoformat()
        # no due time yet: a run that began before the release still goes on (systemd bounds it), or is late
        due = due or (now if running and not ran else since)
    end = due and due + KITS_MARGIN
    return end.isoformat() if end and now <= end else ''


def check_t3(env, cfg, source, cache, now):
    """The T3 build this user runs against the fork's latest app release (read at most once an hour)."""
    try:
        with open(os.path.join(expand(cfg['t3Home']), 'runtime', 'service-state.json'), encoding='utf-8') as f:
            active = json.load(f).get('activeVersion') or ''
    except (OSError, ValueError):
        return {'status': 'unknown', 'error': 'no T3 service state'}
    rel = cache.get('t3Release') or {}
    if not rel.get('at') or now - datetime.datetime.fromisoformat(rel['at']) > datetime.timedelta(hours=1):
        try:
            r = env.api(f'repos/{source}/releases/latest') or {}
            rel = {'at': now.isoformat(), 'tag': str(r.get('tag_name') or '')}
            cache['t3Release'] = rel
        except Unreadable as e:
            return {'status': 'unknown', 'active': active, 'error': str(e)}
    latest = rel.get('tag', '').removeprefix('v')
    return {'active': active, 'latest': latest,
            'status': 'unknown' if not latest else 'current' if active == latest else 'behind'}


def skill_copies(repos):
    """Skills of the same name in more than one repository with different content."""
    by = {}
    for r in repos:
        for path, sha in (r.get('skills') or {}).items():
            by.setdefault(path.rsplit('/', 1)[1], []).append((r['repo'], path, sha))
    return [{'name': n, 'copies': [{'repo': a, 'path': p, 'tree': s} for a, p, s in rows]}
            for n, rows in sorted(by.items()) if len({s for _, _, s in rows}) > 1]


# ---- bump pull requests ---------------------------------------------------------------------------------------

ADOPT_DIR = 'fork-kit/adopt'


def bump(env, cfg, rec, latest, bumps, now, workdir):
    """Open (or find) the pin pull request for one repository behind the latest release, once per release."""
    repo = rec['repo']
    old = bumps.get(repo) or {}
    if old.get('to') == latest['tag']:
        if old.get('state') in ('CURRENT', 'HELD'):
            return
        if old.get('url'):
            r = env.run([env.gh, 'pr', 'view', old['url'], '--json', 'state', '--jq', '.state'], timeout=120)
            if r.returncode == 0 and r.stdout.strip():
                old['state'] = r.stdout.strip()
            rec['pr'] = {'url': old['url'], 'state': old.get('state', '')}
            return
        if old.get('error') and now - datetime.datetime.fromisoformat(old['at']) < \
                datetime.timedelta(minutes=cfg['retryMinutes']):
            rec['pr'] = {'error': old['error']}
            return
    entry = {'to': latest['tag'], 'at': now.isoformat()}
    bumps[repo] = entry
    tmp = tempfile.mkdtemp(prefix='bump-', dir=workdir)
    try:
        # the release's whole adopt folder, as its own scheduled workflow checks it out: project.py imports adopt.py
        kit = os.path.join(tmp, 'fork-kit', 'adopt')
        os.makedirs(kit)
        listing = env.api(f'repos/{cfg["source"]}/contents/{ADOPT_DIR}?ref={latest["sha"]}')
        names = [e['name'] for e in listing or [] if isinstance(e, dict) and e.get('type') == 'file']
        if 'project.py' not in names:
            raise Unreadable(f'{latest["tag"]}: no {ADOPT_DIR}/project.py')
        for name in names:
            with open(os.path.join(kit, name), 'wb') as f:
                f.write(env.raw(cfg['source'], latest['sha'], f'{ADOPT_DIR}/{name}'))
        tool = os.path.join(kit, 'project.py')
        clone = os.path.join(tmp, 'repo')
        r = env.run([env.git, 'clone', '--quiet', '--depth', '1', '--no-tags', f'https://github.com/{repo}', clone],
                    timeout=1800)
        if r.returncode:
            raise Unreadable(f'clone: {(r.stderr or "failed").strip()[-200:]}')
        base = [sys.executable, '-I', '-B', tool, 'pin', '--open-pr', '--root', clone]
        # --service: open it even where the project turned its own scheduled workflow off; --json: the result as
        # the last line. A release older than both knows neither: it is run the old way.
        r = env.run(base + ['--service', '--json'], cwd=clone, timeout=1800)
        if r.returncode == 2 and 'unrecognized arguments' in (r.stderr or ''):
            r = env.run(base, cwd=clone, timeout=1800)
        out = (r.stdout or '').strip()
        last = {}
        if out.splitlines() and out.splitlines()[-1].startswith('{'):
            try:
                last = json.loads(out.splitlines()[-1])
            except ValueError:
                last = {}
        status = last.get('status') if isinstance(last, dict) else None
        m = PR_RE.search(str(last.get('pr') or '') if status else out)
        if r.returncode == 0 and status in ('current', 'held') or (not status and out.startswith('Current')):
            entry['state'] = 'CURRENT' if status != 'held' else 'HELD'
            return
        if r.returncode or not m:
            text = (r.stderr or out or 'no pull request printed').strip()
            raise Unreadable(f'project.py pin --open-pr: {text[-300:]}')
        entry.update(url=m.group(0), state='OPEN')
        rec['pr'] = {'url': entry['url'], 'state': 'OPEN'}
    except Unreadable as e:
        entry['error'] = str(e)
        rec['pr'] = {'error': entry['error']}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- this user's own kits --------------------------------------------------------------------------------------

def user_kit_state(cfg, kit, rec, latest, today):
    """held, failed (at this release with these args: not again), current or behind (also: stopped half-way, never
    installed, or its copy is gone)."""
    hold = machine_hold(cfg, f'kit:{kit["dir"]}', today)
    if hold and hold['state'] == 'active':
        return 'held'
    if (rec.get('sha'), rec.get('args')) != (latest['sha'], kit['args']):
        return 'behind'
    if rec.get('result') == 'failed':
        return 'failed'
    there = os.path.isdir(user_kit_folder(kit['dir'], rec))
    return 'current' if rec.get('result') == 'installed' and there else 'behind'


def user_kit_facts(top, name):
    """What the release's user-kit.json says of the kit (none: nothing special): "needs", the kits that must be on the
    release before this one; "reads", folders of the release its installer copies from besides its own and common/;
    "folder", where below the home folder the copy in use is ('': the usual place, user_kit_folder)."""
    try:
        with open(os.path.join(top, 'fork-kit', name, 'user-kit.json'), encoding='utf-8') as f:
            said = json.load(f)
        facts = {'needs': [str(n) for n in said.get('needs', [])], 'reads': [str(r) for r in said.get('reads', [])],
                 'folder': str(said.get('folder', ''))}
    except FileNotFoundError:
        return {'needs': [], 'reads': [], 'folder': ''}
    except (OSError, ValueError, TypeError, AttributeError) as e:
        raise Unreadable(f'fork-kit/{name}/user-kit.json: {e!r}') from None
    for path in [*facts['reads'], *filter(None, [facts['folder']])]:
        if _rel(path):
            raise Unreadable(f'fork-kit/{name}/user-kit.json: {path!r} {_rel(path)}')
    return facts


def user_kit_waits(cfg, needs, records, latest, today):
    """Why a kit with these needs is not installed now; '' when nothing is in its way."""
    listed = {k['dir']: k for k in cfg['userKits']}
    for n in needs:
        state = user_kit_state(cfg, listed[n], records.get(n) or {}, latest, today) if n in listed else ''
        if state != 'current':
            return f'it needs {n} on this release first, and {n} is {state or "not in userKits"}'
    return ''


def needs_first(kits, needs):
    """The kits in their own order, but each one after those it needs."""
    left = list(kits)
    while left:
        names = {k['dir'] for k in left}
        k = next((k for k in left if not names & set(needs[k['dir']])), left[0])
        left.remove(k)
        yield k


def user_kit_folder(name, rec):
    """The folder with the copy in use: where the release said it is (the record keeps it), else the usual place."""
    return expand('~/' + (rec.get('folder') or f'.local/share/fork-kit/{name}'))


def files_id(*folders):
    """One hash of every file (path, content, executable or not) in `folders`, but not of tests and docs, which no
    installer uses. '' when a folder or file is not there or cannot be read."""
    def unread(error):
        raise error
    h = hashlib.sha256()
    try:
        for top in folders:
            for folder, dirs, names in os.walk(top, onerror=unread):
                dirs[:] = sorted(d for d in dirs if d not in ('tests', '__pycache__'))
                for name in sorted(names):
                    if name.endswith('.md') or name == 'test-select.json':
                        continue
                    path = os.path.join(folder, name)
                    with open(path, 'rb') as f:
                        data = f.read()
                    runs = bool(os.stat(path).st_mode & 0o100)
                    h.update(json.dumps([os.path.relpath(path, top), runs, len(data)]).encode() + data)
            h.update(b'\0')
    except OSError:
        return ''
    return h.hexdigest()


def user_kit_source(top, name, reads):
    """What an install of the kit is made from: its own folder, common/ and what else it reads in the release, and the
    Python that the installers write into units and #! lines."""
    found = files_id(*(os.path.join(top, part) for part in (f'fork-kit/{name}', 'fork-kit/common', *reads)))
    return found and f'{found} {getattr(sys, "_base_executable", None) or sys.executable}'


def check_user_kits(cfg, latest, today, records):
    out = []
    for k in cfg['userKits']:
        rec = records.get(k['dir']) or {}
        row = {'kit': k['dir'], 'sha': rec.get('runs', ''), 'status': user_kit_state(cfg, k, rec, latest, today)}
        held_up = rec.get('waits') or {}
        why = (row['status'] == 'behind' and held_up.get('sha') == latest['sha']
               and user_kit_waits(cfg, held_up['needs'], records, latest, today))
        if why:
            row.update(status='waiting', tried=latest['sha'], at=held_up['at'], error=why)
        elif rec.get('result') == 'failed':
            row.update(tried=rec.get('sha', ''), at=rec.get('at', ''), error=rec.get('error', ''))
        out.append(row)
    return out


def apply_user_kits(env, cfg, latest, tags, records, now, parent, save):
    """Runs, as this user, the latest release's own <kit>-user-install of each configured kit that is not on it. The
    installers check the new copy and the settings before they change anything and put the old copy back on an error,
    so a failure leaves the kit as it was. save() writes `records` before and after each install: a run stopped
    half-way is done again, a failed one waits for a newer release or other args. A release that is made of the same
    files as the last good install, whose copy is still as that install left it, only moves the record (#3388).
    A kit that waits for one it needs keeps its copy and its record, with "waits" added: what it needs at this release,
    so the next ticks see without a download whether it still waits."""
    for gone in set(records) - {k['dir'] for k in cfg['userKits']}:
        del records[gone]
    today = now.date().isoformat()
    if all(row['status'] != 'behind' for row in check_user_kits(cfg, latest, today, records)):
        return
    if os.geteuid() == 0:
        raise Unreadable('root installs no kit of a user: run fork-align tick as the user')
    if latest['sha'] != latest['releaseTip']:
        return                                       # the tag is there before the branch moved: the next tick
    with release_tree(env, cfg['source'], parent, latest, tags, root=False) as top:
        facts = {k['dir']: user_kit_facts(top, k['dir']) for k in cfg['userKits']}
        needs = {name: f['needs'] for name, f in facts.items()}
        for k in needs_first(cfg['userKits'], needs):
            name, was = k['dir'], records.get(k['dir']) or {}
            if user_kit_state(cfg, k, was, latest, today) != 'behind':
                continue
            source, runs = user_kit_source(top, name, facts[name]['reads']), was.get('runs', '')
            if (source and was.get('copy') and (was.get('result'), was.get('args'), was.get('source')) == (
                    'installed', k['args'], source) and was['copy'] == files_id(user_kit_folder(name, was))):
                was.update(sha=latest['sha'], runs=latest['sha'])
                was.pop('waits', None)
                save()
                continue
            if user_kit_waits(cfg, needs[name], records, latest, today):
                if (was.get('waits') or {}).get('sha') != latest['sha']:
                    records[name] = {**was, 'waits': {'sha': latest['sha'], 'needs': needs[name],
                                                      'at': now.isoformat()}}
                    save()
                continue
            rec = records[name] = {'result': 'installing', 'sha': latest['sha'], 'args': k['args'], 'runs': runs,
                                   'at': now.isoformat()}
            if facts[name]['folder']:
                rec['folder'] = facts[name]['folder']
            save()
            tool = os.path.join(top, 'fork-kit', name, 'bin', f'{name}-user-install')
            if not os.path.isfile(tool):
                rec.update(result='failed', error=f'{latest["tag"]} has no fork-kit/{name}/bin/{name}-user-install')
            else:
                r = env.run([sys.executable, '-I', '-B', tool, *map(expand, k['args'])], cwd=top, timeout=1800)
                if r.returncode:
                    rec.update(result='failed', error=(r.stderr or r.stdout or 'failed').strip()[-300:])
                elif not os.path.isdir(user_kit_folder(name, rec)):
                    rec.update(result='failed', error=f'the installer left no {user_kit_folder(name, rec)}')
                else:
                    rec.update(result='installed', runs=latest['sha'], source=source,
                               copy=files_id(user_kit_folder(name, rec)))
            save()


# ---- the user run ---------------------------------------------------------------------------------------------

def run(cfg, env=None, open_prs=False, now=None, prefix=''):
    """One check (and, with open_prs, the bump pull requests). Returns the result written to latest.json."""
    env = env or Env(cfg)
    now = now or now_utc()
    today = now.date().isoformat()
    state_dir = expand(cfg['stateDir'])
    try:
        (latest, tags), errors = releases(env, cfg['source']), []
    except Unreadable as e:
        latest, tags, errors = None, {}, [str(e)]
    with Lock(os.path.join(state_dir, 'lock'), 'tick' if open_prs else 'check', latest and latest['sha']) as lock:
        env.step = lock.step
        cache = read_state(os.path.join(state_dir, 'cache.json'))
        repos_cache = cache.setdefault('repos', {})
        bumps = cache.setdefault('bumps', {})
        result = {'version': STATE_VERSION, 'at': now.isoformat(), 'source': cfg['source'], 'errors': errors}
        result['latest'] = latest
        # before the kits are looked at: a run that ends in between has then already moved them
        result['kitApply'] = read_state(prefix + cfg['kitsState']) if cfg['kits'] else None
        timer = kits_timer(env) if latest and cfg['kits'] else None
        repos, tick = [], open_prs
        if latest and open_prs:
            try:
                if not on_release_branch(env, cfg['source'], latest):
                    result['note'] = f'{latest["tag"]} is not on the ci-release branch: no pin pull request opened'
                    open_prs = False
            except Unreadable as e:
                result['errors'].append(f'{latest["tag"]} on ci-release: {e}')
                open_prs = False
        if latest:
            for r in cfg['repos']:
                rec = check_repo(env, cfg, r['repo'], latest, repos_cache, today)
                if rec['status'] == 'behind':
                    if open_prs and r['bump']:
                        bump(env, cfg, rec, latest, bumps, now, state_dir)
                    elif (bumps.get(r['repo']) or {}).get('to') == latest['tag'] and bumps[r['repo']].get('url'):
                        rec['pr'] = {'url': bumps[r['repo']]['url'], 'state': bumps[r['repo']].get('state', '')}
                repos.append(rec)
            for gone in set(repos_cache) - {r['repo'] for r in cfg['repos']}:
                repos_cache.pop(gone, None)
            result['kits'] = check_kits(cfg, latest, today, prefix)
            wait = kits_wait(latest, result['kitApply'], timer, cache, now) if cfg['kits'] else ''
            for k in result['kits']:
                if wait and k['managed'] and k['status'] == 'behind':
                    k['waitUntil'] = wait
            records = cache.setdefault('userKits', {})
            if tick:
                try:
                    apply_user_kits(env, cfg, latest, tags, records, now, state_dir,
                                    lambda: write_json(os.path.join(state_dir, 'cache.json'), cache))
                except NotYet:
                    pass                             # GitHub's branch answer is a release behind git: the next tick
                except Unreadable as e:
                    result['errors'].append(f'user kits: {e}')
            result['userKits'] = check_user_kits(cfg, latest, today, records)
        result['repos'] = repos
        result['skillCopies'] = skill_copies(repos)
        result['t3'] = check_t3(env, cfg, cfg['source'], cache, now)
        write_json(os.path.join(state_dir, 'cache.json'), cache)
        write_json(os.path.join(state_dir, 'latest.json'), result)
        write_text(os.path.join(state_dir, 'report.md'), report(result))
        return result


def report(r):
    """The alignment section of a live report (markdown)."""
    lines = ['## Alignment (fork-align)', '']
    latest = r.get('latest')
    lines.append(f'Checked {r["at"][:16]}Z. Latest fork CI release: '
                 + (f'{latest["tag"]} ({latest["sha"][:12]})' if latest else 'unreadable'))
    if r.get('note'):
        lines.append(f'- note: {r["note"]}')
    for e in r.get('errors', []):
        lines.append(f'- error: {e}')
    lines += ['', '| Repository | Pin | State | Pull request |', '| --- | --- | --- | --- |']
    for x in r.get('repos', []):
        state = x['status'] + (f' ({x["behind"]} behind)' if x.get('behind') else '')
        if x.get('hold'):
            h = x['hold']
            state += f'; hold {h["state"]}' + (f' until {h["until"]}' if h['until'] else '') + f': {h["why"]}'
        if x.get('error'):
            state += f': {x["error"]}'
        pr = x.get('pr') or {}
        lines.append(f'| {x["repo"]} | {x.get("tag", "")} | {state} | '
                     f'{pr.get("url", "")} {pr.get("state", "")}{pr.get("error", "")} |')
    kits = r.get('kits') or []
    if kits:
        lines += ['', '| Kit on this machine | Release | State |', '| --- | --- | --- |']
        for k in kits:
            lines.append(f'| {k["kit"]} | {k["sha"][:12]} | {k["status"]}'
                         + (f', waits for the kits timer until {k["waitUntil"][:16]}Z' if k.get('waitUntil') else '')
                         + ('' if k['managed'] else ' (no upgrade configured)') + ' |')
    for k in r.get('userKits') or []:
        lines.append(f'- user kit {k["kit"]}: {k["status"]}, runs {k["sha"][:12] or "an unknown release"}'
                     + (f'; {k["tried"][:12]} was not installed: {k["error"]}'
                        if k['status'] in ('failed', 'waiting') else ''))
    apply = r.get('kitApply') or {}
    for name, a in sorted((apply.get('kits') or {}).items()):
        if a.get('result') not in (None, 'installed', 'current'):
            lines.append(f'- kit {name}: {a["result"]} at {a.get("sha", "")[:12]}: {a.get("error", "")}')
    t3 = r.get('t3') or {}
    lines += ['', f'T3 build: {t3.get("active", "?")} (latest {t3.get("latest", "?")}): {t3.get("status")}']
    if r.get('skillCopies'):
        lines += ['', 'Skills with the same name and different content:']
        for s in r['skillCopies']:
            lines.append(f'- {s["name"]}: ' + ', '.join(f'{c["repo"]}:{c["path"]}' for c in s['copies']))
    return '\n'.join(lines) + '\n'


# ---- the root run: kit upgrades --------------------------------------------------------------------------------

def apply_kits(cfg, env=None, now=None, prefix='', dry_run=False):
    """One round of upgrades (_apply_kits). A used-up anonymous limit comes before any kit is touched: wait, with no
    lock held, for the time GitHub gives, then start the round again from the beginning (by then there may be a newer
    release, or another run has done the work). Once: used up again right after its reset is an error."""
    env = env or Env(cfg)
    try:
        return _apply_kits(cfg, env, now, prefix, dry_run)
    except Limited as e:
        wait = max(0, e.reset - _clock()) + 5
        if wait > RESET_MAX:
            raise Unreadable(f'{e}, longer than any GitHub limit lasts; no kit changed') from None
        print(f'fork-align: {e}: no kit changed yet, this run waits for it', file=sys.stderr, flush=True)
        _sleep(wait)
    try:
        return _apply_kits(cfg, env, now, prefix, dry_run)
    except Limited as e:
        raise Unreadable(f'{e}, again right after its reset; no kit changed') from None


def _apply_kits(cfg, env, now, prefix, dry_run):
    """Install the latest release of each configured kit that is behind (root). The gardener kit (this code) goes
    last. Returns the record written to kitsState."""
    now = now or now_utc()
    today = now.date().isoformat()
    path = prefix + cfg['kitsState']
    if dry_run:
        latest = latest_release(env, cfg['source'])
        have = {k['kit']: k for k in check_kits(cfg, latest, today, prefix)}
        return {'latest': latest['tag'], 'dryRun': True,
                'kits': {k['dir']: {'result': (have.get(k['dir']) or {}).get('status', 'missing'),
                                    'sha': (have.get(k['dir']) or {}).get('sha', '')} for k in cfg['kits']}}
    try:
        latest, tags = releases(env, cfg['source'])
    except Unreadable as e:
        raise Unreadable(f'{e}; no kit changed') from None
    sha, parent = latest['sha'], os.path.dirname(path)
    with Lock(os.path.join(parent, 'kits.lock'), 'kits --apply', sha) as lock, contextlib.ExitStack() as stack:
        env.step = lock.step
        state = read_state(path)
        kits = state.setdefault('kits', {})
        state.update(at=now.isoformat(), latest=latest['tag'])
        if sha != latest['releaseTip']:
            state['note'] = f'{latest["tag"]} is not the ci-release tip: no kit installed'
            write_json(path, state, 0o644)
            return state
        state.pop('note', None)
        installed = {k['kit']: k for k in check_kits(cfg, latest, today, prefix)}
        # Only gh-apps may need GitHub for its own pre-switch token test. Do it before any other switch.
        order = sorted(cfg['kits'], key=lambda k: (k['dir'] != 'gh-apps', k['dir'] == 'gardener'))
        top = None
        for k in order:
            name, have = k['dir'], installed.get(k['dir'])
            rec = kits.get(name) or {}
            if rec.get('result') in ('failed', 'rolled-back') and rec.get('sha') == sha:
                continue                          # not again until a newer release
            pending = rec.get('result') == 'installing'
            if have and have['status'] == 'held' and pending:
                continue  # preserve the interrupted install until the hold ends
            if have and have['status'] in ('current', 'held') and not pending:
                kits[name] = {'result': have['status'], 'sha': have['sha']}
                if rec.get('sha') == have['sha'] and rec.get('from'):
                    kits[name]['from'] = rec['from']
                continue
            if top is None:
                try:
                    top = stack.enter_context(release_tree(env, cfg['source'], parent, latest, tags))
                except Limited:
                    raise
                except Unreadable as e:
                    raise Unreadable(f'{e}; no kit changed') from None
            prev = rec.get('from', '') if pending else (have or {}).get('sha', '')
            kits[name] = {'result': 'installing', 'sha': sha, 'from': prev, 'at': now.isoformat()}
            write_json(path, state, 0o644)       # current may switch before the install record or check finishes
            try:
                err = install_kit(env, cfg, k, sha, top, prefix)
            except Unreadable:
                if rec:
                    kits[name] = rec
                else:
                    del kits[name]
                write_json(path, state, 0o644)
                raise
            if not err:
                kits[name]['result'] = 'installed'
            else:
                back = install_kit(env, cfg, k, prev, top, prefix, rollback=True) if prev else 'no previous version'
                detail = f'roll back failed: {back}' if back else 'rolled back to the previous release'
                kits[name].update(result='failed' if back else 'rolled-back', error=f'{err}; {detail}')
            write_json(path, state, 0o644)
        write_json(path, state, 0o644)
        return state


def install_kit(env, cfg, kit, sha, top, prefix, rollback=False):
    """Both the release and the installed copy carry the kit's own installer and its complete --source."""
    name, args = kit['dir'], kit['args'].copy()
    if kit['bootstrap'] == 'fork-kit/common/bootstrap.sh':
        if '--kit' not in args or args.index('--kit') + 1 == len(args):
            return 'missing --kit'
        i = args.index('--kit')
        package = args[i + 1]
        del args[i:i + 2]
    else:
        package = name
        if (kit['bootstrap'] != f'fork-kit/{name}/bootstrap.sh' or
                name not in ('heavy', 'model-guard', 'gh-apps', 'desk')):
            return f'unsupported kit bootstrap: {kit["bootstrap"]}'
    source = os.path.join(top, 'fork-kit', package)
    installer = 'sbin/' + ('clock' if name == 'fork-clock' else name) + '-install'
    root = os.path.join(prefix + cfg['libexec'], name)
    if rollback:
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            return 'invalid rollback sha'
        folder = os.path.join(root, 'versions', sha)
        try:
            machine_file.read_protected_text(os.path.join(folder, 'MANIFEST.sha256'), OWNER_UID)

            class Versions(kit_install.Installer):
                LIBEXEC, ETC, ROOT_UID = root, '', OWNER_UID

            if not Versions()._whole_version(folder):
                return 'incomplete or modified rollback version'
        except (OSError, MachineFileError, ValueError) as e:
            return f'cannot verify previous version: {e}'
        if name != 'gh-apps':
            source = folder
    command = ['/usr/bin/python3', '-I', '-B', os.path.join(source, installer)]
    if rollback and name == 'gh-apps':
        command += ['rollback', '--sha', sha]  # the previous installer would try to mint an App token
    else:
        command += ['install', '--source', top if name == 'desk' else source, '--sha', sha, *args]
    safe = {'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'}
    r = env.run(command, cwd=top, timeout=1800, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})
    if name == 'gh-apps' and not rollback and r.returncode == 75:
        raise Unreadable('gh-apps could not verify an App token with GitHub; no kit changed')
    if r.returncode:
        return f'installer: {(r.stderr or r.stdout or "failed").strip()[-300:]}'
    if name != 'desk' and os.path.realpath(os.path.join(root, 'current')) != os.path.join(root, 'versions', sha):
        return f'current does not point to {sha}'
    if kit['selfCheck']:
        r = env.run(kit['selfCheck'], cwd=top, timeout=600, env=safe)
        if r.returncode:
            return f'self-check: {(r.stderr or r.stdout or "failed").strip()[-300:]}'
    return ''


# ---- command line ---------------------------------------------------------------------------------------------

USAGE = """fork-align: keep project repositories and this machine in line with the fork's latest release.

  fork-align check          read everything, write <stateDir>/latest.json and report.md, print the report
  fork-align tick           check, open the pin pull request of each repository behind, and install the latest
                            release of each kit in "userKits" as this user (the user timer)
  fork-align kits [--apply] (root) list kit upgrades; --apply installs them (the system timer)
  fork-align report         print the last report
  fork-align settings       read the settings, look for the programs they name, change nothing

Settings: the machine file's "fork-align" section (fork-kit/gardener/README.md, fork-align)."""

KITS_HELP = kit_install.ROOT_HELP + ' Leave fork-align kits to that timer too.'
USAGE += '\n' + KITS_HELP


def settings_problem(cfg):
    """Why these settings cannot work on this machine, '' when they can. No network."""
    if PLATFORM == 'darwin':
        if cfg['kits']:
            return '"kits" are root\'s and need systemd: on macOS list each kit in "userKits"'
        if 'gardener' not in [k['dir'] for k in cfg['userKits']]:
            return '"userKits" must list "gardener": without it fork-align itself does not follow new releases'
    for key in ('gh', 'git'):
        if not shutil.which(cfg[key]):
            return f'{cfg[key]} is not found on PATH ({os.environ.get("PATH", "")}): give its full path as "{key}"'
    return ''


def main(argv):
    if not hasattr(tarfile, 'data_filter'):       # the safe way to unpack a release (3.12; later 3.9 to 3.11 have it)
        print(f'fork-align: needs Python 3.12 or newer, and {sys.executable} is {sys.version.split()[0]}. Nothing was '
              'changed.', file=sys.stderr)
        return 1
    if not argv or argv[0] in ('-h', '--help', 'help') or argv in (['kits', '-h'], ['kits', '--help']):
        print(USAGE)
        return 0
    if argv[0] == 'kits' and PLATFORM == 'darwin':
        print('fork-align: root\'s kits need systemd, which macOS does not have. Nothing was changed. On a Mac each kit '
              'belongs to the user: list it in "userKits".', file=sys.stderr)
        return 1
    if argv[0] == 'kits' and os.geteuid() != 0:
        print('fork-align: kits runs as root. ' + KITS_HELP, file=sys.stderr)
        return 1
    try:
        cfg = load()
    except MachineFileError as e:
        print(f'fork-align: {e}', file=sys.stderr)
        return 1
    cmd = argv[0]
    try:
        if cmd in ('check', 'tick') and len(argv) == 1:
            r = run(cfg, open_prs=cmd == 'tick')
            print(report(r), end='')
            return 2 if any(k.get('at') == r['at'] for k in r.get('userKits', [])) else 0    # once per failure
        if cmd == 'settings' and len(argv) == 1:
            problem = settings_problem(cfg)
            print(f'fork-align: {problem}' if problem else 'fork-align: the settings work here. Kits of this user: '
                  + (', '.join(k['dir'] for k in cfg['userKits']) or 'none'), file=sys.stderr if problem else sys.stdout)
            return 1 if problem else 0
        if cmd == 'report' and len(argv) == 1:
            try:
                with open(os.path.join(expand(cfg['stateDir']), 'report.md'), encoding='utf-8') as f:
                    print(f.read(), end='')
            except OSError:
                print('fork-align: no report yet (run fork-align check)', file=sys.stderr)
                return 1
            return 0
        if cmd == 'kits' and argv[1:] in ([], ['--apply']):
            s = apply_kits(cfg, dry_run=not argv[1:])
            print(json.dumps(s, indent=1, sort_keys=True))
            return 2 if any(k.get('result') in ('failed', 'rolled-back') and k.get('at') == s.get('at')
                            for k in s.get('kits', {}).values()) else 0
    except NotYet as e:
        print(f'fork-align: {e}')
        return 0
    except Busy as e:
        print(f'fork-align: skipped, run in progress: {e}')
        return 0
    except Unreadable as e:
        print(f'fork-align: {e}', file=sys.stderr)
        return 1
    print(USAGE, file=sys.stderr)
    return 1
