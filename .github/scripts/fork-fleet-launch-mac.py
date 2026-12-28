#!/usr/bin/env python3
"""Fork only: the release pool's launcher on the owner's Mac (.github/fork-fleet.md, "The release pool").

The Mac's desk agent (fork-fleet-desk-agent.py, a LaunchAgent of the owner's user) runs each verb the dispatcher sends
over the desk link as `python3 -I THIS VERB ARGS`; fork-fleet-desk-wire.py has checked every argument and the `start`
input before. One file is both the Mac's launcher and its "walls" (the agent's `WALLS check` before each start).

  active        the names of this Mac's running runners, one per line
  fits MB       exit 0 when a release job may start now: on AC power (a job on battery drains it, and caffeinate
                keeps the Mac awake only on AC), MB of memory to spare (vm_stat: free, inactive and speculative pages,
                less RESERVE_MB for the owner) and DISK_GB free beside ROOT; else 1, with why on stderr
  ready VERSION exit 0 when the template's runner (TEMPLATE/.fork-fleet-version) is not older than VERSION; when
                the desk agent could not follow the host's kit (ROOT/kit-stays), it prints why, for the heartbeat
  refresh-net   nothing to do here (the Mac has no network walls: only the owner's own release runs reach it): exit 0
  start NAME    stdin: ACTIONS_RUNNER_INPUT_JITCONFIG=, FORK_FLEET_RUN= and FORK_FLEET_ATTEMPT=, nothing else. Clones
                the template (APFS copy-on-write) to RUNS/NAME and starts its run.sh in a session of its own under
                `caffeinate -i -s` (no idle or system sleep while the job runs on AC), with HOME and TMPDIR inside the
                copy and the job-started hook (the kit's fork-fleet-hook.sh: `fork-fleet.py gate`) set. FORK_FLEET_SHARED
                names SHARED, the one folder that outlives a job: its pnpm store and the macOS build the signature
                check takes (fork-setup-ci-deps, fork-release-handoff.sh)
  stop NAME     ends that runner (its process group, then anything still running from its copy) and removes its copy
  prune         removes the copies of runners that have ended. A copy is moved to TRASH at once and deleted by a
                process of its own: a job's checkout, node_modules and package store take minutes to delete, longer
                than the verb's limit on the link (a killed prune leaves the pool down for that dispatcher pass)
  check         the kit: macOS on arm64, this file, fork-fleet-hook.sh, fork-fleet.py and fork-fleet.json are this
                user's and no one else may write them, the template is there
  refresh       local only (a LaunchAgent every hour, or by hand): the newest actions/runner osx-arm64 release into
                TEMPLATE when it differs, its sha256 checked (the release asset's digest and its notes must agree)

No containment: a job runs as the owner's user, like anything the owner starts. That is why only a manual run of
fork-release.yml on main by a trusted actor ever reaches this pool (fork-fleet.py: refused, the dispatcher's
run_refused, and the gate hook in the job itself). Standard library only; runs on macOS's own /usr/bin/python3 (3.9).
"""
import fcntl, hashlib, json, os, platform, pwd, re, shutil, signal, stat, subprocess, sys, tarfile, tempfile, time
import urllib.request

sys.dont_write_bytecode = True
KIT = os.path.dirname(os.path.realpath(__file__))
HOME = pwd.getpwuid(os.geteuid()).pw_dir   # the desk agent gives no HOME
ROOT = os.path.join(HOME, '.fork-fleet')
TEMPLATE = os.path.join(ROOT, 'template')
RUNS = os.path.join(ROOT, 'runs')
SHARED = os.path.join(ROOT, 'shared')   # the release jobs' downloads and build hand-off, kept between jobs
TRASH = os.path.join(ROOT, 'trash')   # beside RUNS, on one filesystem: a rename moves a copy at once
LOCK = os.path.join(ROOT, 'launch.lock')
HOOK = os.path.join(KIT, 'fork-fleet-hook.sh')
KIT_FILES = (os.path.basename(__file__), 'fork-fleet-hook.sh', 'fork-fleet.py', 'fork-fleet.json')
CAFFEINATE = ['/usr/bin/caffeinate', '-i', '-s']
RESERVE_MB = 2048
DISK_GB = 20
NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,62}-[0-9]{1,20}')   # fork-fleet-desk-wire.py's NAME
VERSION = re.compile(r'([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})')
INPUT = ('ACTIONS_RUNNER_INPUT_JITCONFIG', 'FORK_FLEET_RUN', 'FORK_FLEET_ATTEMPT')
PLATFORM = 'osx-arm64'
RELEASE_URL = 'https://api.github.com/repos/actions/runner/releases/latest'
RELEASE_PAGE = 'https://github.com/actions/runner/releases'   # not the API: no hourly limit shared per address
STOP_WAIT = 15   # seconds a stopped runner has after SIGTERM
VERBS = {'active', 'fits', 'ready', 'refresh-net', 'start', 'stop', 'prune', 'check', 'refresh'}


class Refused(Exception):
    pass


def owned_safe(path, kind='file'):
    """`path` is a `kind` of this user (or root), not a link, that no one else may write."""
    try:
        st = os.lstat(path)
    except OSError as e:
        raise Refused(f'{path}: {e.strerror}') from None
    ok = stat.S_ISDIR(st.st_mode) if kind == 'dir' else stat.S_ISREG(st.st_mode)
    if not ok or st.st_uid not in (0, os.geteuid()) or st.st_mode & 0o022:
        raise Refused(f'{path} must be a {kind} (not a link) of this user or root that no one else may write')


def version_of(text):
    m = VERSION.fullmatch(text.strip())
    if not m:
        raise Refused(f'not a version: {text.strip()[:40]!r}')
    return tuple(int(x) for x in m.groups())


def template_version(template=TEMPLATE):
    path = os.path.join(template, '.fork-fleet-version')
    if os.path.islink(path) or not os.path.isfile(path):
        raise Refused(f'{template} has no .fork-fleet-version: run `{os.path.basename(__file__)} refresh` '
                      '(.github/fork-fleet.md, The release pool)')
    with open(path) as f:
        return version_of(f.read())


# ---------------------------------------------------------------- runners

def pid_of(name, runs=RUNS):
    try:
        with open(os.path.join(runs, name, 'pid')) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def alive(name, runs=RUNS, run=subprocess.run):
    """The runner's process group still runs, and its leader is the caffeinate this launcher started for that copy
    (a pid the system gave to something else since is not it)."""
    pid = pid_of(name, runs)
    if not pid:
        return False
    try:
        if os.getpgid(pid) != pid:
            return False
    except OSError:
        return False
    got = run(['/bin/ps', '-o', 'command=', '-p', str(pid)], capture_output=True, text=True)
    return got.returncode == 0 and os.path.join(runs, name, 'runner', 'run.sh') in got.stdout


def names(runs=RUNS):
    try:
        return sorted(n for n in os.listdir(runs) if NAME.fullmatch(n))
    except FileNotFoundError:
        return []


def active(runs=RUNS, run=subprocess.run):
    return [n for n in names(runs) if alive(n, runs, run)]


def read_input(text):
    got = {}
    for line in text.splitlines():
        key, sep, value = line.partition('=')
        if not sep or key not in INPUT or key in got:
            raise Refused('start: an unexpected input line')
        ok = re.fullmatch(r'[A-Za-z0-9+/=]{1,65536}', value) if key == INPUT[0] else \
            re.fullmatch(r'[1-9][0-9]{0,19}', value)
        if not ok:
            raise Refused(f'start: {key} is not well formed')
        got[key] = value
    if len(got) != len(INPUT):
        raise Refused('start: needs ' + ', '.join(INPUT))
    return got


def clone(src, dst):
    """An APFS copy-on-write clone (cp -c) on macOS: instant and no extra disk; a plain copy elsewhere (tests)."""
    if sys.platform == 'darwin':
        subprocess.run(['/bin/cp', '-c', '-R', src, dst], check=True, capture_output=True)
    else:
        shutil.copytree(src, dst, symlinks=True)


def job_env(dir, got, shared=SHARED):
    """All the runner and its job get: the JIT config, the run it is for, HOME and TMPDIR inside the copy (the job's
    keychains, caches and settings go with it), the shared folder, the gate hook, and the owner's cargo and rustup
    binaries with a rustup home of the jobs' own in the shared folder: toolchains stay between jobs, and a job's
    `rustup default` (dtolnay/rust-toolchain runs one) never changes the owner's default."""
    path = [os.path.join(HOME, '.cargo', 'bin'), '/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin',
            '/usr/sbin', '/sbin']
    return {**got, 'HOME': os.path.join(dir, 'home'), 'TMPDIR': os.path.join(dir, 'tmp'),
            'FORK_FLEET_SHARED': shared, 'ACTIONS_RUNNER_HOOK_JOB_STARTED': HOOK, 'PATH': ':'.join(path), 'LANG': 'en_US.UTF-8',
            'RUSTUP_HOME': os.path.join(shared, 'rustup'), 'CARGO_HOME': os.path.join(HOME, '.cargo')}


def start(name, stdin, runs=RUNS, template=TEMPLATE, lock=LOCK, popen=subprocess.Popen):
    got = read_input(stdin)
    os.makedirs(runs, 0o700, exist_ok=True)
    dir = os.path.join(runs, name)
    with open(lock, 'a') as held:
        fcntl.flock(held, fcntl.LOCK_SH)   # refresh swaps the template under LOCK_EX: never a half-swapped copy
        template_version(template)
        os.mkdir(dir, 0o700)   # a name is made once: an existing one is refused (FileExistsError)
        clone(template, os.path.join(dir, 'runner'))
    for sub in ('home', 'tmp'):
        os.mkdir(os.path.join(dir, sub), 0o700)
    shared = os.path.join(os.path.dirname(runs), 'shared')
    os.makedirs(shared, 0o700, exist_ok=True)
    with open(os.path.join(dir, 'runner.log'), 'ab') as log:
        proc = popen([*CAFFEINATE, os.path.join(dir, 'runner', 'run.sh')], cwd=os.path.join(dir, 'runner'),
                     env=job_env(dir, got, shared), stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    with open(os.path.join(dir, 'pid'), 'x') as f:
        f.write(f'{proc.pid}\n')


def leftovers(dir, run=subprocess.run):
    """Pids of processes still running from the copy (a job may start its own session)."""
    got = run(['/bin/ps', '-axo', 'pid=,command='], capture_output=True, text=True)
    out = []
    for line in got.stdout.splitlines():
        pid, _, cmd = line.strip().partition(' ')
        if pid.isdigit() and dir + os.sep in cmd and int(pid) != os.getpid():
            out.append(int(pid))
    return out


def stop(name, runs=RUNS, run=subprocess.run, wait=STOP_WAIT, sleep=time.sleep):
    """The deleter of its copy (see sweep), if any."""
    dir = os.path.join(runs, name)
    if not os.path.isdir(dir):
        return None
    if alive(name, runs, run):
        pid = pid_of(name, runs)
        for sig, then in ((signal.SIGTERM, wait), (signal.SIGKILL, 2)):
            try:
                os.killpg(pid, sig)
            except ProcessLookupError:
                break
            for _ in range(then * 2):
                if not alive(name, runs, run):
                    break
                sleep(0.5)
    for pid in leftovers(dir, run):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    return discard(dir, os.path.join(os.path.dirname(runs), 'trash'))


# At most one deleter: it holds TRASH.lock. One that stops half-way (a sleep, a reboot) leaves the rest to the next.
SWEEP = '''import fcntl, os, shutil, sys
held = open(sys.argv[1] + '.lock', 'a')
try:
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    sys.exit(0)
for n in os.listdir(sys.argv[1]):
    shutil.rmtree(os.path.join(sys.argv[1], n), ignore_errors=True)
'''


def discard(dir, trash=TRASH, popen=subprocess.Popen):
    os.makedirs(trash, 0o700, exist_ok=True)
    try:
        os.rename(dir, tempfile.mkdtemp(prefix=os.path.basename(dir) + '-', dir=trash) + '/copy')
    except FileNotFoundError:
        pass
    return sweep(trash, popen)


def sweep(trash=TRASH, popen=subprocess.Popen):
    """The deleter it started, if TRASH holds anything."""
    if os.path.isdir(trash) and os.listdir(trash):
        return popen([sys.executable, '-I', '-c', SWEEP, trash], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, start_new_session=True)


def prune(runs=RUNS, run=subprocess.run):
    for name in names(runs):
        if not alive(name, runs, run):
            stop(name, runs, run)
    return sweep(os.path.join(os.path.dirname(runs), 'trash'))


# ---------------------------------------------------------------- fits

def on_ac(run=subprocess.run):
    got = run(['/usr/bin/pmset', '-g', 'batt'], capture_output=True, text=True)
    return "'AC Power'" in got.stdout


def spare_mb(run=subprocess.run):
    got = run(['/usr/bin/vm_stat'], capture_output=True, text=True)
    m = re.search(r'page size of (\d+) bytes', got.stdout)
    if got.returncode != 0 or not m:
        raise Refused('vm_stat gave no page size')
    pages = 0
    for key in ('Pages free', 'Pages inactive', 'Pages speculative'):
        k = re.search(rf'^{key}:\s+(\d+)\.', got.stdout, re.M)
        pages += int(k.group(1)) if k else 0
    return pages * int(m.group(1)) // (1024 * 1024)


def fits(mb, root=ROOT, run=subprocess.run):
    """None when a job of `mb` MB may start now, else why not."""
    if not on_ac(run):
        return 'on battery'
    spare = spare_mb(run) - RESERVE_MB
    if spare < mb:
        return (f'memory: {mb - spare} MB short ({spare} MB to spare beside the owner\'s {RESERVE_MB}, '
                f'the job needs {mb})')
    st = os.statvfs(root)
    if st.f_bavail * st.f_frsize < DISK_GB * 1024 ** 3:
        return f'less than {DISK_GB} GB free disk'
    return None


# ---------------------------------------------------------------- the kit and the template

def check(kit=KIT, template=TEMPLATE):
    if sys.platform != 'darwin' or platform.machine() != 'arm64':
        raise Refused(f'this launcher runs on macOS arm64 only, not {sys.platform} {platform.machine()}')
    owned_safe(kit, 'dir')
    for f in KIT_FILES:
        owned_safe(os.path.join(kit, f))
    template_version(template)


def release_of(record, plat=PLATFORM):
    """(version, sha256, url) of the runner tarball for `plat` in a release record. The sha256 is the asset's digest
    and the one the release notes give; at least one must be there, and the two must agree."""
    tag = record.get('tag_name') if isinstance(record, dict) else None
    m = re.fullmatch(r'v?([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})', str(tag))
    if not m:
        raise Refused(f'the newest release is {tag!r}, not a version')
    v = m.group(1)
    name = f'actions-runner-{plat}-{v}.tar.gz'
    assets = [a for a in record.get('assets') or [] if isinstance(a, dict) and a.get('name') == name]
    if len(assets) != 1:
        raise Refused(f'release {v} has no single {name}')
    sums = set()
    if assets[0].get('digest') is not None:
        d = re.fullmatch(r'sha256:([0-9a-f]{64})', str(assets[0]['digest']))
        if not d:
            raise Refused(f'release {v}: the digest of {name} is not a sha256')
        sums.add(d.group(1))
    p = re.escape(plat)
    for d in re.findall(rf'<!-- BEGIN SHA {p} -->(.*?)<!-- END SHA {p} -->', str(record.get('body') or ''), re.S):
        if not re.fullmatch(r'[0-9a-fA-F]{64}', d.strip()):
            raise Refused(f'release {v}: the sha256 of {name} in its notes is not one')
        sums.add(d.strip().lower())
    if len(sums) != 1:
        raise Refused(f'release {v} gives ' + ('no sha256' if not sums else 'two different sha256') + f' for {name}')
    url = f'https://github.com/actions/runner/releases/download/v{v}/{name}'
    return v, sums.pop(), url


def unpack(tarball, into):
    """Only regular files, folders and links inside `into` (a runner release has nothing else). A link may go up
    (the runner's externals/node24/bin/corepack is ../lib/node_modules/corepack/dist/corepack.js): its target, read
    from the link's own folder, must stay inside. No member is written through a link (a link `a` -> `b/..` would
    let `a/x` -> `../..` leave the folder while its own path looks inside). macOS's own python3 (3.9) has no
    tarfile extraction filter, so this is the filter."""
    with tarfile.open(tarball, 'r:gz') as t:
        members = t.getmembers()
        links = {m.name.rstrip('/') for m in members if m.issym()}
        for m in members:
            parts = m.name.rstrip('/').split('/')
            if m.name.startswith('/') or '..' in parts or not (m.isfile() or m.isdir() or m.issym()):
                raise Refused(f'the runner tarball holds {m.name!r}: refused')
            if any('/'.join(parts[:i]) in links for i in range(1, len(parts))):
                raise Refused(f'the runner tarball writes {m.name!r} through a link: refused')
            if m.issym():
                target = os.path.normpath(os.path.join(os.path.dirname(m.name.rstrip('/')), m.linkname))
                if m.linkname.startswith('/') or target == '..' or target.startswith('../'):
                    raise Refused(f'the runner tarball links {m.name!r} out of its folder: refused')
            m.mode &= 0o755
        t.extractall(into, members)


def newest_page():
    """The newest release's page (its address ends in the version), or '' when GitHub does not say."""
    try:
        with urllib.request.urlopen(urllib.request.Request(
                f'{RELEASE_PAGE}/latest', method='HEAD', headers={'User-Agent': 'fork-fleet'}), timeout=60) as r:
            return r.geturl()
    except OSError:
        return ''


def refresh(root=ROOT, template=TEMPLATE, lock=LOCK, fetch=None, newest=newest_page):
    # The page only ever ends the run early; what is installed still comes from the release record.
    try:
        have = '.'.join(map(str, template_version(template)))
        if newest() == f'{RELEASE_PAGE}/tag/v{have}':
            return f'the template is actions/runner {have} already'
    except Refused:
        pass
    fetch = fetch or (lambda url: urllib.request.urlopen(
        urllib.request.Request(url, headers={'User-Agent': 'fork-fleet'}), timeout=120).read())
    v, sha, url = release_of(json.loads(fetch(RELEASE_URL)))
    try:
        if template_version(template) == version_of(v):
            return f'the template is actions/runner {v} already'
    except Refused:
        pass
    os.makedirs(root, 0o700, exist_ok=True)
    blob = fetch(url)
    if hashlib.sha256(blob).hexdigest() != sha:
        raise Refused(f'{url} does not match the release\'s sha256 {sha}: refused, the template stays as it is')
    new = tempfile.mkdtemp(prefix='template.new.', dir=root)
    try:
        tarball = os.path.join(new, 'runner.tar.gz')
        with open(tarball, 'wb') as f:
            f.write(blob)
        unpacked = os.path.join(new, 'runner')
        os.mkdir(unpacked)
        unpack(tarball, unpacked)
        for f in ('run.sh', 'bin/Runner.Listener'):
            if not os.path.isfile(os.path.join(unpacked, f)):
                raise Refused(f'{url} has no {f}: the template stays as it is')
        with open(os.path.join(unpacked, '.fork-fleet-version'), 'w') as f:
            f.write(f'{v}\n')
        with open(lock, 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            old = os.path.join(new, 'old')
            if os.path.exists(template):
                os.rename(template, old)
            os.rename(unpacked, template)
        return f'the template is now actions/runner {v}'
    finally:
        shutil.rmtree(new, ignore_errors=True)


def kit_note(root=ROOT, kit=KIT):
    """'kit SHA: why it is not the host's' when the desk agent left ROOT/kit-stays, else ''."""
    try:
        with open(os.path.join(root, 'kit-stays')) as f:
            why = f.read(300).strip()
        with open(os.path.join(kit, 'SOURCE')) as f:
            own = f.read(40).strip()[:12] or '?'
    except OSError:
        return ''
    return f'kit {own}: {why}\n' if why else ''


# ---------------------------------------------------------------- main

def main(argv=None, stdin=sys.stdin):
    argv = sys.argv[1:] if argv is None else argv
    verb, args = (argv[0], argv[1:]) if argv else ('', [])
    if verb not in VERBS:
        print(f'fork-fleet-launch-mac: not a verb: {verb[:40]!r}', file=sys.stderr)
        return 2
    try:
        if verb == 'active' and not args:
            print(''.join(f'{n}\n' for n in active()), end='')
        elif verb == 'fits' and len(args) == 1 and re.fullmatch(r'[0-9]{1,7}', args[0]):
            why = fits(int(args[0]))
            if why:
                print(f'fork-fleet-launch-mac: not free: {why}', file=sys.stderr)
                return 1
        elif verb == 'ready' and len(args) == 1:
            have = template_version()
            if have < version_of(args[0]):
                raise Refused(f'the runner template is actions/runner {".".join(map(str, have))}, older than the '
                              f'newest release {args[0]}: no runner starts until refresh renews it')
            print(kit_note(), end='')
        elif verb == 'refresh-net' and not args:
            pass
        elif verb in ('start', 'stop') and len(args) == 1 and NAME.fullmatch(args[0]):
            if verb == 'start':
                start(args[0], stdin.read())
            else:
                stop(args[0])
        elif verb == 'prune' and not args:
            prune()
        elif verb == 'check' and not args:
            check()
        elif verb == 'refresh' and not args:
            print(refresh())
        else:
            print(f'fork-fleet-launch-mac: {verb}: wrong arguments: {" ".join(args)[:80]!r}', file=sys.stderr)
            return 2
    except (Refused, OSError, subprocess.CalledProcessError) as e:
        print(f'fork-fleet-launch-mac: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
