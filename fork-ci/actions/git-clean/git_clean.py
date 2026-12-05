#!/usr/bin/env python3
"""A workspace a self-hosted runner reuses is emptied before actions/checkout, and a git config fork-ci did not expect
is refused before fork-ci's own git calls (README.md).

    git_clean.py prepare [--path DIR]... [--keep-objects]   first step of a job, before actions/checkout
    git_clean.py check --path DIR [--require]     before git reads a checkout (the actions that read one run this)
    git_clean.py heal --record FILE [--path DIR]... [--then CMD...]    a runner's job-started hook: keep a .git
                                                  trusted jobs left; CMD (record started) runs only when heal passed
    git_clean.py record started|completed --file FILE [--config FILE]   the host's record of the job (another user)

An earlier job on the same runner may have run pull request code in the workspace, and that code can write
`.git/config` keys that actions/checkout does not reset: `core.fsmonitor` (a command git runs during checkout's own git
calls), `core.hooksPath`, `attr.tree` with a merge driver, an include of another file. The next job would run them
before any of its own steps runs pull request code.

prepare: on a self-hosted runner (RUNNER_ENVIRONMENT is not `github-hosted`) every entry of GITHUB_WORKSPACE is
removed, symlinks as links (never what they point to). The workspace's real path must be its path below the runner's
work folder (no symlink from the work folder down), and the wipe opens it from there one name at a time without
following a symlink. A mount point inside the workspace (in /proc/self/mountinfo, a bind mount too) refuses the wipe
before anything is removed; a folder on another device found during the walk (a mount made since, a btrfs subvolume)
is not entered; a folder another process moves out of the workspace during the wipe stops it there (empty). A
GitHub-hosted runner starts each job on a fresh disk, so nothing is removed there. Then `check` runs on each path.

prepare --keep-objects: the same wipe, but each checkout path's `.git` keeps its object store (loose objects and
pack/idx pairs, KEEP_OBJECTS), so the next checkout fetches only what is new. Everything else in it goes (config,
hooks, info, refs, index, locks, logs, worktrees, modules, commit-graph, multi-pack-index, alternates), and a new
minimal one is written around the objects (rebuild): a config with only the core keys and origin's url, HEAD detached
at the old HEAD's commit, and one ref `refs/git-clean/<commit>` per old remote branch tip (a fetch offers only refs as
what it has). A `.git` that is not plainly a whole, full clone (keepable: shallow, partial, alternates, no HEAD or
config, an origin url checkout does not write), one no checkout has completed on (since git-clean last kept it:
checked_out; else a broken object it holds would be kept again on every run) or the WIPING file of a wipe that
stopped half-way: wiped whole.

check: `DIR/.git` must be a folder (not a .git file or symlink, which point git elsewhere), with no `commondir`, none
of the files that change history or objects (UNTRUSTED_FILES; `shallow` only as a depth-1 checkout writes it), and
every key of its config (and config.worktree) must be one actions/checkout writes, with a value of the kind it
writes (ALLOWED). The include it writes for its token is allowed only to a git-credentials file in RUNNER_TEMP that
holds nothing but the token header. Anything else is refused by name: nothing is repaired in place.

heal: for a long-lived runner's job-started hook (ACTIONS_RUNNER_HOOK_JOB_STARTED). A used .git cannot be proven clean
(replace refs, index flags, a rewritten object all change what the next checkout writes), so heal does not try: it
keeps the reused checkout only when the host's record (`record`, run by the hooks as a user no job runs as, which asks
GitHub about the run: trusted_run) says the job that last ran on this runner ran trusted code (TRUSTED_EVENTS on a
trusted ref of the same repository), used this workspace and finished. Anything else empties the workspace as prepare
does, and so does dirt even after such a job: what `check` refuses, sparse or partial-clone state (SPARSE), a file in
`.git/hooks` other than git's `*.sample` files, a `.git/modules`, a checkout path that holds files but no `.git`, an
entry of the workspace on no checkout path, or the WIPING file of a wipe that stopped half-way (next to the workspace,
where no checkout writes). The workspace is checked as for prepare (refused the same way). Then `check` runs on each
path.

Exit 0: done; 2: refused (the step fails, so the job's checkout and git calls never run).
"""
import argparse, contextlib, errno, json, os, re, stat, subprocess, sys, tempfile, time, urllib.request

# Every fork-ci git call that reads a checkout runs with this environment and these flags (the actions' modules carry
# copies: git_clean.test.py pins them to these). No global or system config or attributes (an earlier job may have
# written ~/.gitconfig or ~/.config/git/attributes on a self-hosted runner); no hooks, fsmonitor command, commit-graph
# or replace refs from the repository.
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_ATTR_NOSYSTEM': '1'}
GIT_SAFE = ('-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-c', 'core.commitGraph=false',
            '-c', 'core.attributesFile=/dev/null', '--no-replace-objects')
# Files in .git that change a commit's parents (grafts; --no-replace-objects does not turn them off), add another
# repository's objects (alternates) or change how a file merges or diffs (info/attributes). actions/checkout writes
# none of them. pr_queue.UNTRUSTED_FILES is this list and `shallow` (git_clean.test.py pins it).
UNTRUSTED_FILES = ('info/grafts', 'objects/info/alternates', 'objects/info/http-alternates', 'info/attributes')

BOOL = r'(?i:true|false|yes|no|on|off|1|0)'
UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
CREDENTIALS = 'credentials'   # a value checked by credentials_problem, not by a pattern
URL = r'https://[^\s@]+|git@[A-Za-z0-9][A-Za-z0-9.-]*:[^\s]+'   # what checkout writes; a submodule's as in .gitmodules
HEADER = (r'http\.https://[^/\s]+/\.extraheader', r'AUTHORIZATION: basic [A-Za-z0-9+/=]+')
# (key, value): what actions/checkout (v4 to v7) and `git init` write, as `git config --list` prints a key (section and
# name lower case, a subsection as written). Everything else is refused, among it every key that runs a command or
# changes what git reads: core.fsmonitor, core.hooksPath, core.sshCommand, core.pager, core.attributesFile, attr.tree,
# merge/diff/filter drivers, include and other includeIf, url.*.insteadOf, alias.*, remote uploadpack.
ALLOWED = tuple((re.compile(k), v if v == CREDENTIALS else re.compile(v)) for k, v in (
    (r'core\.repositoryformatversion', r'[01]'),
    (r'core\.(filemode|logallrefupdates|ignorecase|precomposeunicode|symlinks|sparsecheckout|sparsecheckoutcone)',
     BOOL),
    (r'core\.bare', r'(?i:false|no|off|0)'),
    # checkout runs `git sparse-checkout disable` when its sparse-checkout input is empty (and `set` when it is not),
    # then unsets extensions.worktreeConfig; git (2.43) writes core.sparseCheckout, core.sparseCheckoutCone and
    # index.sparse to config.worktree for it, even in a new repository. A boolean only: it runs nothing.
    (r'index\.sparse', BOOL),
    (r'extensions\.objectformat', r'sha1|sha256'),
    (r'extensions\.worktreeconfig', BOOL),
    (r'extensions\.partialclone', r'origin'),
    (r'gc\.auto', r'0'),
    # Fork CI's tests make each repository from .github/scripts/fork-ci-git-template, whose config turns git's auto
    # maintenance off. Off only: a switch that runs nothing.
    (r'maintenance\.auto|receive\.autogc', r'(?i:false|no|off|0)'),
    (r'remote\.origin\.url', URL),
    (r'remote\.origin\.fetch', r'\+?refs/[^\s:]+:refs/[^\s:]+'),
    (r'remote\.origin\.promisor', BOOL),
    (r'remote\.origin\.partialclonefilter', r'[A-Za-z0-9:=+-]+'),
    (r'branch\.[^\s]+\.remote', r'origin'),
    (r'branch\.[^\s]+\.merge', r'refs/[^\s]+'),
    HEADER,
    (r'includeif\.gitdir:.+\.path', CREDENTIALS),
    (r'lfs\.repositoryformatversion', r'0'),
    (r'filter\.lfs\.clean', r'git-lfs clean -- %f'),
    (r'filter\.lfs\.smudge', r'git-lfs smudge -- %f'),
    (r'filter\.lfs\.process', r'git-lfs filter-process'),
    (r'filter\.lfs\.required', BOOL),
    (r'submodule\.[^\s]+\.url', URL),
    (r'submodule\.[^\s]+\.active', BOOL),
    (r'user\.(name|email)', r'[^\x00-\x1f\x7f]*'),
))
HEADER_ONLY = ((re.compile(HEADER[0]), re.compile(HEADER[1])),)
# (key, a false value is fine): sparse and partial-clone state `check` allows (actions/checkout writes it for its
# sparse-checkout and filter inputs) but the next checkout does not undo (a non-cone core.sparseCheckout=true outlives
# its `git sparse-checkout disable`). heal wipes a checkout that holds any of it.
SPARSE = ((re.compile(r'core\.sparsecheckout'), True), (re.compile(r'extensions\.partialclone'), False),
          (re.compile(r'remote\..+\.promisor'), True), (re.compile(r'remote\..+\.partialclonefilter'), False))
FALSE = re.compile(r'(?i:false|no|off|0|)')
# A wipe keeps `.<workspace name>.git-clean-wiping` next to the workspace (in its parent: no checkout writes there)
# until everything else is removed: one that stopped half-way (a delete that failed) leaves it, so heal finishes the
# wipe even where what is left looks like a clean .git.
WIPING = '.git-clean-wiping'
# prepare --keep-objects: what of `.git/objects` stays. Loose objects by name and a pack only with its index (an index
# without its pack fails every git call); no symlink, no other file (alternates, commit-graph, multi-pack-index,
# bitmaps, .promisor, .keep, temporary files).
FANOUT = re.compile(r'[0-9a-f]{2}')
LOOSE = re.compile(r'[0-9a-f]{38}|[0-9a-f]{62}')
PACK = re.compile(r'pack-([0-9a-f]{40}|[0-9a-f]{64})\.(pack|idx)')
KEPT_REFS = 'refs/git-clean/'
INDEX_LIMIT = 64 << 20   # checked_out: a larger index is not read (one of a checkout of 36 000 files is about 4 MB)
# The host's record of the job that last ran on this runner (`record`): heal keeps a .git only after a job of one of
# these events on a trusted ref (the default branch: code that was reviewed in), which finished.
RECORD_VERSION = 1
TRUSTED_EVENTS = ('push', 'schedule', 'workflow_dispatch')
REFUSED = 2


def say(text):
    print(text, flush=True)


def git(env, *args):
    """git with the fixed settings, from an empty folder, with nothing of the runner's environment but PATH."""
    with tempfile.TemporaryDirectory(prefix='git-clean-') as empty:
        clean = {'PATH': env.get('PATH') or os.defpath, 'LC_ALL': 'C', 'HOME': empty, 'GIT_TERMINAL_PROMPT': '0',
                 'GIT_CEILING_DIRECTORIES': os.path.dirname(empty), **GIT_ENV}
        return subprocess.run(['git', *GIT_SAFE, *args], cwd=empty, env=clean, capture_output=True,
                              stdin=subprocess.DEVNULL)


def entries(path, env):
    """[(key, value)] of one config file read by git itself (no includes followed, no other config), or raises
    ValueError with git's reason."""
    r = git(env, 'config', '--file', path, '--no-includes', '--null', '--list')
    if r.returncode != 0:
        raise ValueError(r.stderr.decode('utf-8', 'replace').strip()[:300] or f'git config exit {r.returncode}')
    out = []
    for item in r.stdout.decode('utf-8', 'surrogateescape').split('\0'):
        if item:
            key, nl, value = item.partition('\n')
            out.append((key, value if nl else 'true'))   # `[core] bare` (no =) means true
    return out


def credentials_problem(value, env):
    """Why an includeIf value is not the token file actions/checkout writes, or None."""
    temp = env.get('RUNNER_TEMP') or ''
    names = [r'/github/runner_temp']   # the same file as a container job sees it
    if temp:
        names.append(re.escape(os.path.realpath(temp)))
        names.append(re.escape(temp))
    if not re.fullmatch(rf'(?:{"|".join(names)})/git-credentials-{UUID}\.config', value):
        return 'which is not a git-credentials file of actions/checkout in RUNNER_TEMP'
    return None


def file_problems(path, rules, env, seen=None):
    """[why] for one config file: keys outside `rules`, values not of their kind, and the included token file."""
    try:
        found = entries(path, env)
    except ValueError as e:
        return [f'{path} cannot be read as git config ({e})']
    problems = []
    for key, value in found:
        rule = next((v for k, v in rules if k.fullmatch(key)), None)
        if rule is None:
            problems.append(f'{path} holds {key}, which actions/checkout never writes')
        elif rule == CREDENTIALS:
            why = credentials_problem(value, env)
            if why:
                problems.append(f'{path} holds {key} = {value!r}, {why}')
            elif os.path.lexists(value) and value not in (seen or ()):
                problems += file_problems(value, HEADER_ONLY, env, {*(seen or ()), value})
        elif not rule.fullmatch(value):
            problems.append(f'{path} holds {key} = {value[:80]!r}, not a value actions/checkout writes')
    return problems


def problems(repo, env, require=False):
    """[why] git at `repo` would read a config fork-ci did not expect; [] when it would not."""
    dot = os.path.join(repo, '.git')
    if not os.path.lexists(dot):
        return [f'{repo} holds no .git: check it out first (actions/checkout)'] if require else []
    if os.path.islink(dot) or not os.path.isdir(dot):
        return [f'{dot} is not a folder (a .git file or symlink points git to another repository)']
    if os.path.lexists(os.path.join(dot, 'commondir')):
        return [f'{dot} holds commondir, which makes git read the config of another repository']
    found = [f'{dot} holds {name}, which actions/checkout never writes (it changes what history or objects git reads)'
             for name in UNTRUSTED_FILES if os.path.lexists(os.path.join(dot, *name.split('/')))]
    for name in ('config', 'config.worktree'):
        path = os.path.join(dot, name)
        if os.path.lexists(path):
            found += file_problems(path, ALLOWED, env)
    return found or shallow_problems(dot, env)


def shallow_problems(dot, env):
    """[why] `shallow` is not the one a fetch-depth 1 checkout writes: exactly HEAD's commit, one line. Any other cuts
    history at commits git then reports as having no parents. Read only after the config passed (git runs here)."""
    path = os.path.join(dot, 'shallow')
    if not os.path.lexists(path):
        return []
    try:
        with open(path, 'rb', opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise OSError('not a file')
            text = f.read(200)
    except OSError as e:
        return [f'{path} cannot be read ({e.strerror or e})']
    r = git(env, '--git-dir', dot, 'rev-parse', '--verify', '--quiet', 'HEAD')
    head = r.stdout.decode('ascii', 'replace').strip() if r.returncode == 0 else ''
    if not head or text != (head + '\n').encode():
        return [f'{path} is not the one commit (HEAD) a fetch-depth 1 checkout writes: check out with fetch-depth 0 '
                f'or 1']
    return []


def workspace(env):
    """(the workspace's real path, None) or (None, why it is refused). Its real path must be its own path below the
    runner's work folder (the parent of RUNNER_WORKSPACE): an earlier job that swapped RUNNER_WORKSPACE or a folder
    below it for a symlink would otherwise point the wipe elsewhere, since realpath follows the link on both sides.
    These are checks of paths; the wipe then opens the workspace itself without following a symlink
    (open_workspace), so a swap after them cannot point it elsewhere either."""
    ws = env.get('GITHUB_WORKSPACE') or ''
    if not ws or not os.path.isabs(ws):
        return None, f'GITHUB_WORKSPACE {ws!r} is not an absolute path'
    if os.path.islink(ws) or not os.path.isdir(ws):
        return None, f'GITHUB_WORKSPACE {ws} is not a folder (or is a symlink)'
    real = os.path.realpath(ws)
    if real == '/':
        return None, 'GITHUB_WORKSPACE is /'
    runner = env.get('RUNNER_WORKSPACE') or ''
    if not os.path.isabs(runner):
        return None, f'RUNNER_WORKSPACE {runner!r} is not an absolute path'
    runner, ws = os.path.normpath(runner), os.path.normpath(ws)
    if os.path.commonpath([ws, runner]) != runner or ws == runner or runner == '/':
        return None, f'GITHUB_WORKSPACE {ws} is not inside RUNNER_WORKSPACE {runner}'
    if os.path.islink(os.path.dirname(runner)):
        return None, (f'the runner work folder {os.path.dirname(runner)} (above RUNNER_WORKSPACE) is a symlink: '
                      f'configure the runner with the real path instead (config.sh --work <real path>)')
    work = os.path.realpath(os.path.dirname(runner))
    expected = os.path.join(work, os.path.basename(runner), os.path.relpath(ws, runner))
    if real != expected:
        return None, f'GITHUB_WORKSPACE {ws} is {real}, not {expected}: a symlink below RUNNER_WORKSPACE'
    for name in ('HOME', 'RUNNER_TEMP', 'RUNNER_TOOL_CACHE'):
        other = env.get(name) or ''
        if other and os.path.isabs(other):
            o = os.path.realpath(other)
            if os.path.commonpath([real, o]) == real:
                return None, f'GITHUB_WORKSPACE {real} holds {name} ({o})'
    here = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
    if os.path.commonpath([real, here]) == real:
        return None, f'GITHUB_WORKSPACE {real} holds this action ({here})'
    mounted = mounts_inside(real)
    if mounted:
        more = f' and {len(mounted) - 1} more' if len(mounted) > 1 else ''
        return None, f'{mounted[0]}{more} is mounted inside the workspace: unmount it first'
    return real, None


MOUNTINFO = '/proc/self/mountinfo'


def mounts_inside(real):
    """The mount points strictly inside the folder `real` (sorted), from MOUNTINFO; [] where it cannot be read (not
    Linux). It names a bind mount of a folder of the same file system too, which the walk's device check cannot see."""
    try:
        with open(MOUNTINFO, 'rb') as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    found = set()
    for line in lines:
        fields = line.split(b' ')
        if len(fields) < 5:
            continue
        point = os.fsdecode(re.sub(rb'\\([0-7]{3})', lambda m: bytes([int(m.group(1), 8)]), fields[4]))
        if os.path.isabs(point) and point != real and os.path.commonpath([point, real]) == real:
            found.add(point)
    return sorted(found)


DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# the folders above the workspace are only passed through: O_PATH needs search permission there, not read permission
TRAVERSE = (os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW) if hasattr(os, 'O_PATH') else DIR_FLAGS


def open_workspace(env):
    """An fd of the workspace, opened from the runner's work folder one name at a time, each with O_NOFOLLOW: a folder
    swapped for a symlink after workspace() checked the paths is refused, not followed. Whatever folder the fd is, it
    sits at the workspace's own place below the work folder (a folder another process moved there is emptied; one it
    moved away is not touched). Raises OSError with the path that failed."""
    runner = os.path.normpath(env['RUNNER_WORKSPACE'])
    ws = os.path.normpath(env['GITHUB_WORKSPACE'])
    path = os.path.dirname(runner)
    parts = [os.path.basename(runner), *os.path.relpath(ws, runner).split(os.sep)]
    if any(p in ('', '.', '..') for p in parts):
        raise OSError(errno.EINVAL, 'not a plain path below the runner work folder', ws)
    try:
        fd = os.open(path, TRAVERSE)   # the work folder itself: a symlink there is refused (workspace() said so)
    except OSError as e:
        e.filename = path
        raise
    try:
        for i, part in enumerate(parts):
            path = os.path.join(path, part)
            try:   # only the workspace itself is listed: it needs a full (readable) fd
                child = os.open(part, DIR_FLAGS if i == len(parts) - 1 else TRAVERSE, dir_fd=fd)
            except OSError as e:
                e.filename = path
                raise
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def make_writable(name, mode, fd):
    """chmod the folder `name` in the folder `fd` to `mode`, never through a symlink: fchmodat(AT_SYMLINK_NOFOLLOW).
    Where that is refused (a symlink there; glibc older than 2.32 refuses it for every path), what glibc 2.32+ does
    itself: open the name with O_PATH|O_NOFOLLOW, require a folder, chmod that fd through /proc/self/fd."""
    try:
        os.chmod(name, mode, dir_fd=fd, follow_symlinks=False)
        return
    except (NotImplementedError, ValueError):   # what Python raises when fchmodat answers ENOTSUP
        pass
    except OSError as e:
        if e.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP):
            raise
    if not hasattr(os, 'O_PATH'):
        raise OSError(errno.ENOTSUP, 'its mode cannot be changed without following a symlink on this system')
    p = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
    try:
        if not stat.S_ISDIR(os.fstat(p).st_mode):
            raise OSError(errno.ELOOP, 'it is not a folder now (a symlink?): its mode is not changed')
        os.chmod(f'/proc/self/fd/{p}', mode)
    finally:
        os.close(p)


def empty(fd, top, keep=None):
    """Remove everything below the folder open as `fd` (`top` is its path, for messages; `fd` is closed), depth first
    with one folder open at a time and by name relative to it (no recursion, no path longer than a name: any depth
    works). Each folder is listed once. A symlink is removed as a link, never followed; a folder is made writable
    before it is entered (a read-only one too), never through a symlink. A folder on another device than `top` (a file
    system mounted there, a btrfs subvolume) is not entered. Going back up by `..` must land in the folder the
    walk came from (the same device and inode): a folder moved out of `top` while the walk is inside it is emptied
    (it was `top`'s), but the walk stops there, before it removes anything where it landed. Returns how many entries
    `top` held; raises OSError with the path that failed. `keep(names below top, lstat, fd of its folder)`, when given,
    says which files stay and which folders stay after they were emptied of everything else."""
    down = []   # down: (name, the folder it is in, that folder's folders left to enter, it stays)

    def where(name):
        return os.path.join(top, *(d[0] for d in down), name)

    def kept(name, st):
        return bool(keep) and keep((*(d[0] for d in down), name), st, fd)

    def clear():
        """Remove the folder's files and symlinks; ([(name, lstat)] of its folders, how many entries it held)."""
        folders, names = [], sorted(os.listdir(fd))
        for name in names:
            try:
                st = os.lstat(name, dir_fd=fd)
                if stat.S_ISDIR(st.st_mode):
                    folders.append((name, st))
                elif not kept(name, st):
                    os.unlink(name, dir_fd=fd)
            except OSError as e:
                e.filename = where(name)
                raise
        return folders[::-1], len(names)   # folders entered in name order (pop)

    try:
        here = os.fstat(fd)
        device, here = here.st_dev, (here.st_dev, here.st_ino)
        left, count = clear()
        while True:
            if left:
                name, st = left.pop()
                try:
                    if st.st_dev != device:   # checked before its mode is touched; again from the open fd below
                        raise OSError(errno.EXDEV, 'another device (a mount or btrfs subvolume): it is not entered')
                    if st.st_mode & 0o700 != 0o700:   # a folder swapped for a symlink is refused, not followed
                        make_writable(name, stat.S_IMODE(st.st_mode) | 0o700, fd)
                    child = os.open(name, DIR_FLAGS, dir_fd=fd)
                    inner = os.fstat(child)
                    if inner.st_dev != device:
                        os.close(child)
                        raise OSError(errno.EXDEV, 'another device (a mount or btrfs subvolume): it is not entered')
                    stays = kept(name, st)
                except OSError as e:
                    e.filename = where(name)
                    raise
                down.append((name, here, left, stays))
                os.close(fd)
                fd, here = child, (inner.st_dev, inner.st_ino)
                left, _ = clear()
            elif not down:
                return count
            else:   # this folder is empty: back up to its parent and remove it
                parent = os.open('..', DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = parent
                name, here, left, stays = down.pop()
                try:
                    st = os.fstat(fd)
                    if (st.st_dev, st.st_ino) != here:
                        raise OSError(errno.ESTALE, 'moved out of the workspace during the wipe: stopped there')
                    if not stays:
                        os.rmdir(name, dir_fd=fd)
                except OSError as e:
                    e.filename = where(name)
                    raise
    finally:
        os.close(fd)


def wipe(env, keep_objects=None):
    """Empty the workspace on a self-hosted runner. None when done or not needed, else why it stopped (refused, or a
    delete failed: what is left is removed by the next run). keep_objects: the checkout paths whose object store
    stays (prepare --keep-objects; None: nothing stays). The WIPING file is written first where it can be: a job
    can make the folder above the workspace read-only or plant something there, and that must not stop the wipe. heal
    does not depend on it: a heal that stopped records no trusted job (its --then does not run), so the next heal
    empties the workspace anyway."""
    if (env.get('RUNNER_ENVIRONMENT') or '') == 'github-hosted':
        say('git-clean: a GitHub-hosted runner starts on a fresh disk: nothing to remove')
        return None
    real, why = workspace(env)
    if why:
        return f'refused to empty the workspace: {why}'
    try:
        fd = open_workspace(env)
    except OSError as e:
        where = getattr(e, 'filename', None) or real
        if e.errno in (errno.ELOOP, errno.ENOTDIR):   # O_NOFOLLOW / O_DIRECTORY met a symlink or a non-folder
            return (f'refused to empty the workspace: {where} cannot be opened without following a symlink '
                    f'({e.strerror or e}): it changed after it was checked')
        return f'refused to empty the workspace: {where} cannot be opened ({e.strerror or e})'
    mark = os.path.basename(wiping(real))
    try:   # the workspace's own parent ('..' of the fd open_workspace reached by name), still holding it by that name
        parent = os.open('..', TRAVERSE, dir_fd=fd)   # search permission is enough to create and remove a name
    except OSError as e:
        os.close(fd)
        return f'refused to empty the workspace: its parent cannot be opened ({e.strerror or e})'
    try:
        try:
            here, there = os.fstat(fd), os.stat(os.path.basename(real), dir_fd=parent, follow_symlinks=False)
            if (here.st_dev, here.st_ino) != (there.st_dev, there.st_ino):
                raise OSError(errno.ESTALE, 'moved after it was checked')
        except OSError as e:
            os.close(fd)
            return f'refused to empty the workspace: {real} cannot be opened ({e.strerror or e})'
        marked_before = os.path.lexists(wiping(real))
        try:
            set_mark(parent, mark, wiping(real))
            marked = True
        except OSError as e:
            say(f'git-clean: {wiping(real)} cannot be written ({e.strerror or e}): the wipe goes on without it')
            marked = False
        gits = {} if keep_objects is None else keep_plan(env, real, keep_objects, marked_before)
        try:
            count = empty(fd, real, keeper(gits) if gits else None)
            gits = [parts for parts, facts in gits.items() if rebuild(env, real, parts, facts)]
            if marked:
                os.unlink(mark, dir_fd=parent)
        except OSError as e:
            return (f'could not remove {getattr(e, "filename", None) or real} ({e.strerror or e}): the workspace is '
                    f'half empty')
    finally:
        os.close(parent)
    kept = f', kept the git objects of {", ".join(os.path.join(*p[:-1]) if p[:-1] else "." for p in gits)}' if gits \
        else ''
    say(f'git-clean: emptied the workspace {real} ({count} entries){kept}')
    return None


def wiping(real):
    """The path of the file a wipe of the workspace `real` keeps until it is done."""
    return os.path.join(os.path.dirname(real), f'.{os.path.basename(real)}{WIPING}')


def keep_plan(env, real, paths, interrupted):
    """{the names of a checkout's .git below the workspace: (origin's url, object format)}: the checkouts whose object
    store prepare --keep-objects keeps. Says why each other .git on a checkout path is wiped whole."""
    if interrupted:
        say(f'git-clean: {wiping(real)} is there (an earlier wipe stopped half-way): no git objects are kept')
        return {}
    plan = {}
    for p in paths:
        repo, why = inside(env, p)
        if why:
            continue   # check refuses it after the wipe
        rel = os.path.relpath(repo, os.path.normpath(env['GITHUB_WORKSPACE']))
        parts = (*(x for x in rel.split(os.sep) if x != '.'), '.git')
        folders = [os.path.join(real, *parts[:i]) for i in range(1, len(parts))]
        dot = os.path.join(real, *parts)
        if any(os.path.islink(f) or not os.path.isdir(f) for f in folders) or not os.path.lexists(dot):
            continue   # nothing to keep there
        facts, why = keepable(dot, env)
        if why:
            say(f'git-clean: {dot} {why}: its objects are not kept (the next checkout fetches everything)')
        else:
            plan[parts] = facts
    return plan


def keepable(dot, env):
    """((origin's url, object format), None) when the `.git` folder `dot` is a whole, full clone whose objects can stay,
    else (None, why not); it also needs a checkout that completed on it (checked_out). Read with Python, `git config
    --file` and git in another, empty repository only: nothing of the repository runs."""
    if os.path.islink(dot) or not os.path.isdir(dot):
        return None, 'is not a folder (a .git file or symlink)'
    for name in ('shallow', 'commondir', *UNTRUSTED_FILES):
        if os.path.lexists(os.path.join(dot, *name.split('/'))):
            return None, f'holds {name} (a shallow clone, or objects or history from elsewhere)'
    for name, kind in (('HEAD', stat.S_ISREG), ('config', stat.S_ISREG), ('objects', stat.S_ISDIR)):
        try:
            if not kind(os.lstat(os.path.join(dot, name)).st_mode):
                return None, f'holds a {name} of another kind (half deleted?)'
        except OSError:
            return None, f'has no {name} (half deleted?)'
    try:
        found = entries(os.path.join(dot, 'config'), env)
    except ValueError as e:
        return None, f'has a config git cannot read ({e})'
    urls = [v for k, v in found if k == 'remote.origin.url']
    if len(urls) != 1 or not re.fullmatch(URL, urls[0]):
        return None, 'has no origin url actions/checkout writes'
    if any(k.fullmatch(key) and not (truthy and FALSE.fullmatch(value.strip()))
           for key, value in found for k, truthy in SPARSE[1:]):
        return None, 'is a partial clone (objects are missing on purpose)'
    fmt = [v for k, v in found if k == 'extensions.objectformat'] or ['sha1']
    if len(fmt) != 1 or fmt[0] not in ('sha1', 'sha256'):
        return None, 'has an object format git-clean does not know'
    if not checked_out(dot, fmt[0], env):
        return None, 'shows no checkout that completed on it (a broken object it holds would be kept again)'
    return (urls[0], fmt[0]), None


def checked_out(dot, fmt, env):
    """Whether a checkout has completed in the `.git` folder `dot` (since rebuild wrote it, when it did). rebuild leaves
    no index and HEAD detached at a commit of refs/git-clean; actions/checkout's reuse path then runs `reset --hard
    HEAD`, the fetch, `sparse-checkout disable` and the checkout of the new commit (each but the fetch writes the index;
    the last moves HEAD; its first checkout into an empty folder runs only the last three).
    Completed: there is an index; every file it lists is in the work tree (a checkout that fails on a broken blob
    still writes the index and moves HEAD, but not that file); and HEAD has left git-clean's commit. A checkout that
    fails on a broken tree or commit moves no HEAD, and any later git call may write the index, so no file's age can
    tell it from a checkout of that same commit again, detached: both count as not completed (rebuild then checks that
    HEAD's trees can all be read, for the git that moves HEAD anyway)."""
    try:
        index = os.lstat(os.path.join(dot, 'index'))
    except OSError:
        return False
    if not stat.S_ISREG(index.st_mode) or index.st_size > INDEX_LIMIT:
        return False
    try:
        with open(os.open(os.path.join(dot, 'HEAD'), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            head = f.read(100).decode('ascii', 'replace').strip()
    except OSError:
        return False
    if re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', head) and kept_ref(dot, head):
        return False
    return worktree_whole(dot, fmt, env)


def kept_ref(dot, oid):
    """Whether the `.git` folder `dot` holds `refs/git-clean/<oid>`, loose or packed (a job's `git gc` packs it)."""
    if os.path.lexists(os.path.join(dot, *KEPT_REFS.split('/')[:2], oid)):
        return True
    try:
        with open(os.open(os.path.join(dot, 'packed-refs'), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            packed = f.read(INDEX_LIMIT)
    except OSError:
        return False
    return f' {KEPT_REFS}{oid}\n'.encode() in packed.replace(b'\r\n', b'\n') + b'\n'


def worktree_whole(dot, fmt, env):
    """Whether every file the index of the `.git` folder `dot` lists (but those a sparse checkout leaves out) is in the
    work tree beside it: `git ls-files --deleted` on a copy of the index, in a new empty repository, so nothing of this
    repository (its config, hooks or objects) is read. An index git cannot read (another version, a split index) is
    not whole."""
    with tempfile.TemporaryDirectory(prefix='git-clean-') as tmp:
        repo = os.path.join(tmp, 'r')
        if git(env, 'init', '-q', f'--object-format={fmt}', repo).returncode != 0:
            return False
        try:
            with open(os.open(os.path.join(dot, 'index'), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
                data = f.read(INDEX_LIMIT + 1)
        except OSError:
            return False
        if len(data) > INDEX_LIMIT:
            return False
        with open(os.path.join(repo, '.git', 'index'), 'wb') as f:
            f.write(data)
        r = git(env, '--git-dir', os.path.join(repo, '.git'), '--work-tree', os.path.dirname(dot), 'ls-files',
                '--deleted', '-z')
        return r.returncode == 0 and not r.stdout


def keeper(gits):
    """empty()'s keep for prepare --keep-objects: each kept .git's object store (FANOUT/LOOSE files, PACK pairs), the
    folders on the way to it, and until rebuild has read them its HEAD, packed-refs and refs."""
    def keep(at, st, fd):
        folder = stat.S_ISDIR(st.st_mode)
        for g in gits:
            if folder and len(at) < len(g) and g[:len(at)] == at:
                return True
            if at[:len(g)] != g:
                continue
            rest = at[len(g):]
            if folder:
                return rest in ((), ('objects',), ('objects', 'pack')) or rest[0] == 'refs' or (
                    len(rest) == 2 and rest[0] == 'objects' and bool(FANOUT.fullmatch(rest[1])))
            if not rest or not stat.S_ISREG(st.st_mode):
                return False
            if rest in (('HEAD',), ('packed-refs',)) or rest[0] == 'refs':
                return True
            if len(rest) == 3 and rest[0] == 'objects' and FANOUT.fullmatch(rest[1]):
                return bool(LOOSE.fullmatch(rest[2]))
            m = PACK.fullmatch(rest[2]) if rest[:2] == ('objects', 'pack') and len(rest) == 3 else None
            if m:
                try:
                    pair = os.stat(f'pack-{m[1]}.{"idx" if m[2] == "pack" else "pack"}', dir_fd=fd,
                                   follow_symlinks=False)
                except FileNotFoundError:
                    return False
                return stat.S_ISREG(pair.st_mode)
            return False
        return False
    return keep


def below(env, parts):
    """An fd of the folder `parts` below the workspace, each name opened without following a symlink."""
    fd = open_workspace(env)
    try:
        for name in parts:
            child = os.open(name, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def put(fd, name, text):
    """A new file `name` in the folder `fd` holding `text`: never written through a symlink or over a file."""
    with open(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd), 'w',
              encoding='utf-8', newline='\n') as f:
        f.write(text)


def rebuild(env, real, parts, facts):
    """Write a new minimal .git around the object store the wipe kept at `parts`: a config of the core keys and
    origin's url only, HEAD detached at the old HEAD's commit, and `refs/git-clean/<commit>` for each old remote
    branch tip (or, when it has none, each such ref it holds) so the next fetch offers them as what it has.
    False (and the whole .git goes) when the old HEAD is no commit it holds. Raises OSError."""
    url, fmt = facts
    dot = os.path.join(real, *parts)
    fd = below(env, parts)
    try:
        ext = '[extensions]\n\tobjectformat = sha256\n' if fmt == 'sha256' else ''
        quoted = url.replace('\\', '\\\\').replace('"', '\\"')
        put(fd, 'config', f'[core]\n\trepositoryformatversion = {1 if ext else 0}\n\tfilemode = true\n'
                          f'\tbare = false\n\tlogallrefupdates = true\n{ext}[remote "origin"]\n\turl = "{quoted}"\n'
                          f'\tfetch = +refs/heads/*:refs/remotes/origin/*\n')
        try:
            os.mkdir('refs', 0o755, dir_fd=fd)   # git needs it to see a repository
        except FileExistsError:
            pass
        r = git(env, '--git-dir', dot, 'rev-parse', '--verify', '--quiet', 'HEAD^{commit}')
        head = r.stdout.decode('ascii', 'replace').strip() if r.returncode == 0 else ''
        # git 2.43's `checkout --force` that cannot read a tree says `error:`, exits 0 and moves HEAD onto it.
        why = ('is no commit it holds' if not head else
               '' if git(env, '--git-dir', dot, 'ls-tree', '-r', '-z', '--name-only', head).returncode == 0 else
               'has a tree git cannot read (a broken object)')
        if why:
            os.close(fd)
            fd = None
            say(f'git-clean: {dot}: HEAD {why}: its objects are not kept either')
            outer = below(env, parts[:-1])
            try:
                empty(below(env, parts), dot)
                os.rmdir('.git', dir_fd=outer)
            finally:
                os.close(outer)
            return False
        r = git(env, '--git-dir', dot, 'for-each-ref', '--format=%(objecttype) %(objectname) %(refname)',
                'refs/remotes/', KEPT_REFS)
        tips = {'remotes': set(), 'kept': set()}
        for line in r.stdout.decode('ascii', 'replace').splitlines() if r.returncode == 0 else ():
            kind, oid, ref = (line.split(' ', 2) + ['', ''])[:3]
            if kind == 'commit':
                tips['remotes' if ref.startswith('refs/remotes/') else 'kept'].add(oid)
        refs = os.open('refs', DIR_FLAGS, dir_fd=fd)
        empty(refs, os.path.join(dot, 'refs'))
        for name in ('packed-refs', 'HEAD'):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(name, dir_fd=fd)
        refs = os.open('refs', DIR_FLAGS, dir_fd=fd)
        try:
            for name in ('heads', 'tags', KEPT_REFS.split('/')[1]):
                os.mkdir(name, 0o755, dir_fd=refs)
            kept = os.open(KEPT_REFS.split('/')[1], DIR_FLAGS, dir_fd=refs)
            try:
                for oid in sorted((tips['remotes'] or tips['kept']) | {head}):
                    put(kept, oid, oid + '\n')
            finally:
                os.close(kept)
        finally:
            os.close(refs)
        put(fd, 'HEAD', head + '\n')
        return True
    finally:
        if fd is not None:
            os.close(fd)


def set_mark(parent, mark, path):
    """Create the file `mark` (at `path`) in the folder `parent` (kept when it is a file already). Something else under
    that name (a FIFO or symlink an earlier job planted) is removed first, as a link, never followed; a folder is
    emptied as the workspace is (empty: same device, no symlink followed) and removed."""
    try:
        st = os.stat(mark, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            child = os.open(mark, DIR_FLAGS, dir_fd=parent)
            if os.fstat(child).st_dev != os.fstat(parent).st_dev:
                os.close(child)
                raise OSError(errno.EXDEV, 'another device: it is not entered')
            empty(child, path)
            os.rmdir(mark, dir_fd=parent)
        elif not stat.S_ISREG(st.st_mode):
            os.unlink(mark, dir_fd=parent)
    except FileNotFoundError:
        pass
    os.close(os.open(mark, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent))


def job_facts(env):
    """What the record holds of a job, from the runner's environment."""
    return {'repo': env.get('GITHUB_REPOSITORY') or '',
            'workspace': os.path.normpath(env.get('GITHUB_WORKSPACE') or '/'),
            'run': f"{env.get('GITHUB_RUN_ID') or ''}.{env.get('GITHUB_RUN_ATTEMPT') or ''}",
            'job': env.get('GITHUB_JOB') or ''}


def out_of_reach(path, env):
    """None when no job on this runner can write the record `path`, else why: it must be an absolute path with no
    symlink, outside the runner's work folder, a file of another user that this user (the one jobs run as) cannot
    write, in folders this user cannot write either (or sticky ones), so no job can replace it."""
    if not os.path.isabs(path) or os.path.realpath(path) != os.path.normpath(path):
        return f'the record {path} must be an absolute path with no symlink in it'
    runner = env.get('RUNNER_WORKSPACE') or ''
    if os.path.isabs(runner):
        work = os.path.realpath(os.path.dirname(os.path.normpath(runner)))
        if os.path.commonpath([os.path.realpath(path), work]) == work:
            return f'the record {path} is inside the runner work folder {work}, where jobs write'
    try:
        st = os.lstat(path)
    except OSError as e:
        return f'the record {path} cannot be read ({e.strerror or e})'
    if not stat.S_ISREG(st.st_mode):
        return f'the record {path} is not a file'
    if st.st_uid == os.geteuid():
        return f'the record {path} is owned by this user, the one jobs run as: write it as another user'
    if os.access(path, os.W_OK):
        return f'the record {path} is writable by this user, the one jobs run as'
    child, folder = path, os.path.dirname(path)
    while True:
        fst = os.stat(folder)
        sticky = fst.st_mode & stat.S_ISVTX and os.lstat(child).st_uid != os.geteuid()
        if os.access(folder, os.W_OK | os.X_OK) and not sticky:
            return f'{folder} is writable by this user, the one jobs run as: a job could replace the record'
        if folder == os.path.dirname(folder):
            return None
        child, folder = folder, os.path.dirname(folder)


def read_record(path, env):
    """(the record, None) or (None, why it cannot be trusted)."""
    why = out_of_reach(path, env)
    if why:
        return None, why
    try:
        with open(path, 'rb', opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise OSError('not a file')
            raw = f.read((1 << 16) + 1)
        rec = json.loads(raw.decode('utf-8')) if len(raw) <= 1 << 16 else None
    except (OSError, ValueError) as e:
        return None, f'the record {path} cannot be read ({getattr(e, "strerror", None) or e})'
    if not isinstance(rec, dict):
        return None, f'the record {path} is not a record of git-clean'
    if rec.get('version') != RECORD_VERSION:
        return None, f'the record {path} is of another format (version {rec.get("version")!r}, not {RECORD_VERSION})'
    return rec, None


def untrusted(rec, env):
    """Why the job the record names leaves a .git heal must not keep, or None."""
    facts = job_facts(env)
    if rec.get('state') != 'done':
        return f'the job that last ran on this runner (run {rec.get("run")}, job {rec.get("job")}) did not finish'
    if rec.get('trusted') is not True or not isinstance(rec.get('job_id'), int):
        return f'the job that last ran on this runner ran code that is not trusted ({rec.get("why")})'
    if rec.get('repo') != facts['repo']:
        return f'the job that last ran on this runner was of {rec.get("repo")}, not {facts["repo"]}'
    if rec.get('workspace') != facts['workspace']:
        return f'the job that last ran on this runner used {rec.get("workspace")}, not this workspace'
    return None


def write_record(path, rec):
    """Replace the record at `path` in one rename (a reader sees the old record or the new one, never half of one)."""
    tmp = f'{path}.tmp-{os.getpid()}'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(rec, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


def api(config, path):
    """GET `path` of the GitHub API with the recorder's token (config: api, token_file); the JSON, or raises."""
    with open(config['token_file'], encoding='utf-8') as f:
        token = f.read().strip()
    req = urllib.request.Request(f"{config.get('api') or 'https://api.github.com'}{path}", headers={
        'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json', 'User-Agent': 'git-clean'})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read(1 << 22))


def trusted_run(config, repo, run, attempt, tries=3):
    """(trusted, why, job id): GitHub says run `run` (attempt `attempt`) of `repo` is a TRUSTED_EVENTS run of a
    trusted ref of that repository (config: repos {repo: [refs]}; a workflow_dispatch run only of a workflow listed in
    dispatch_workflows, whose inputs cannot check out other code), with exactly one job in progress on this runner
    (config: runner_id), whose id is returned. The caller's word is never taken: a job on this runner can run `record`
    as its hooks do, with any values. record refuses a job id it recorded before (a lagging API, a runner restarted
    during a job, a hook run twice)."""
    refs = (config.get('repos') or {}).get(repo)
    if not refs:
        return False, f'{repo or "no repository"} is not in the record config', None
    if not (re.fullmatch(r'[0-9]+', run or '') and re.fullmatch(r'[0-9]+', attempt or '')):
        return False, f'run {run!r} attempt {attempt!r} is not a run id', None
    runner = config.get('runner_id')
    if not isinstance(runner, int) or isinstance(runner, bool):
        return False, 'the record config has no runner_id (a number: this runner\'s id)', None
    why = 'not asked'
    for i in range(tries):
        try:
            got = api(config, f'/repos/{repo}/actions/runs/{run}/attempts/{attempt}')
            jobs = api(config, f'/repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100')
        except (OSError, ValueError, KeyError) as e:
            why = f'the GitHub API cannot be read ({e})'
        else:
            head = (got.get('head_repository') or {}).get('full_name')
            event = got.get('event')
            if event not in TRUSTED_EVENTS:
                return False, f'run {run} is a {event} run', None
            if f'refs/heads/{got.get("head_branch")}' not in refs or head != repo:
                return False, f'run {run} is of {head}:{got.get("head_branch")}, not a trusted ref of {repo}', None
            if event == 'workflow_dispatch' and got.get('path') not in (config.get('dispatch_workflows') or ()):
                return False, (f'run {run} is a dispatch of {got.get("path")}, which dispatch_workflows does not list '
                               f'(its inputs may check out other code)'), None
            here = [j.get('id') for j in jobs.get('jobs') or ()
                    if j.get('status') == 'in_progress' and j.get('runner_id') == runner]
            if len(here) == 1 and isinstance(here[0], int) and not isinstance(here[0], bool):
                return True, f'run {run} is a {event} run of {got["head_branch"]}, job {here[0]}', here[0]
            why = f'run {run} has {len(here)} jobs in progress on runner {runner}, not one'
        if i + 1 < tries:
            time.sleep(2)   # GitHub may show the job as in progress a moment after the runner took it
    return False, why, None


SEEN = 1000   # how many recorded job ids a record carries forward


def record(env, when, path, config_path):
    """started: the job about to run, trusted only when GitHub says so (trusted_run); completed: that job finished (a
    record of another job, or none, is replaced by one that trusts nothing)."""
    facts = {**job_facts(env), 'version': RECORD_VERSION}
    try:
        with open(path, encoding='utf-8') as f:
            old = json.loads(f.read(1 << 16))
    except (OSError, ValueError):
        old = None
    old = old if isinstance(old, dict) and old.get('version') == RECORD_VERSION else {}
    seen = [i for i in old.get('seen') or () if isinstance(i, int) and not isinstance(i, bool)]
    if when == 'started':
        try:
            with open(config_path, encoding='utf-8') as f:
                config = json.load(f)
            trusted, why, job_id = trusted_run(config, facts['repo'], *facts['run'].split('.', 1))
        except (OSError, ValueError, AttributeError) as e:
            trusted, why, job_id = False, f'the record config {config_path} cannot be read ({e})', None
        if job_id is not None and job_id in seen:
            trusted, why = False, f'job {job_id} was recorded before (a lagging API, a restart, a hook run twice)'
        if job_id is not None:
            seen = [*seen, job_id][-SEEN:]
        rec = {**facts, 'state': 'started', 'trusted': trusted, 'why': why, 'job_id': job_id, 'seen': seen}
    else:
        same = old.get('state') == 'started' and all(old.get(k) == facts[k]
                                                     for k in ('repo', 'workspace', 'run', 'job'))
        rec = ({**old, 'state': 'done'} if same else
               {**facts, 'state': 'done', 'trusted': False, 'why': 'its job-started record is not there',
                'job_id': None, 'seen': seen})
    try:
        write_record(path, rec)
    except OSError as e:
        say(f'::error::git-clean: the record {path} cannot be written ({e.strerror or e})')
        return REFUSED
    say(f'git-clean: recorded {rec["state"]} job {rec["job"]} of run {rec["run"]} (trusted: {rec["trusted"]}, '
        f'{rec["why"]})')
    return 0


def inside(env, path):
    """(the checkout folder, None) or (None, why): `path` relative to GITHUB_WORKSPACE, and inside it."""
    ws = env.get('GITHUB_WORKSPACE') or os.getcwd()
    if os.path.isabs(path):
        return None, f'path {path} must be relative, inside the workspace'
    full = os.path.normpath(os.path.join(ws, path))
    base = os.path.realpath(ws)
    if os.path.commonpath([os.path.realpath(full), base]) != base:
        return None, f'path {path} must be inside the workspace {ws}'
    return full, None


def dirt(repo, env):
    """[why] the reused checkout at `repo` holds something the next actions/checkout would not reset; [] when it can
    stay (a clean .git, or nothing there)."""
    dot = os.path.join(repo, '.git')
    if os.path.islink(repo) or (os.path.lexists(repo) and not os.path.isdir(repo)):
        return [f'{repo} is not a folder (or is a symlink)']
    if not os.path.lexists(dot):
        try:
            held = os.listdir(repo) if os.path.isdir(repo) else []
        except OSError as e:
            return [f'{repo} cannot be listed ({e.strerror or e})']
        return [f'{repo} holds {len(held)} entries but no .git'] if held else []
    found = problems(repo, env)
    if found:
        return found
    for name in ('config', 'config.worktree'):
        path = os.path.join(dot, name)
        if os.path.lexists(path):
            for key, value in entries(path, env):   # readable: problems() read it already
                if any(k.fullmatch(key) and not (truthy and FALSE.fullmatch(value.strip())) for k, truthy in SPARSE):
                    found.append(f'{path} holds {key} = {value[:80]!r} (sparse or partial-clone state the next '
                                 f'checkout does not undo)')
    hooks = os.path.join(dot, 'hooks')
    if os.path.islink(hooks) or (os.path.lexists(hooks) and not os.path.isdir(hooks)):
        found.append(f'{hooks} is not a folder')
    elif os.path.isdir(hooks):
        try:
            for name in sorted(os.listdir(hooks)):
                if not (name.endswith('.sample') and stat.S_ISREG(os.lstat(os.path.join(hooks, name)).st_mode)):
                    found.append(f'{hooks} holds {name}, which is not one of git\'s *.sample files (a hook runs '
                                 f'during the next checkout)')
        except OSError as e:
            found.append(f'{hooks} cannot be listed ({e.strerror or e})')
    if os.path.lexists(os.path.join(dot, 'modules')):
        found.append(f'{dot} holds modules (a submodule\'s own repository, which git-clean does not check)')
    return found


def strays(ws, rels):
    """[why] for each entry of the workspace `ws` that is on none of the checkout paths `rels` (relative, normalised):
    a folder above a checkout path holds only the ways to them. [] when one of them is the workspace itself."""
    if '.' in rels:
        return []
    want = {tuple(r.split(os.sep)) for r in rels}
    found, todo = [], [()]
    while todo:
        here = todo.pop()
        folder = os.path.join(ws, *here)
        try:
            names = sorted(os.listdir(folder))
        except FileNotFoundError:
            continue
        except OSError as e:
            found.append(f'{folder} cannot be listed ({e.strerror or e})')
            continue
        for name in names:
            at = (*here, name)
            path = os.path.join(ws, *at)
            if at in want:
                continue
            if any(w[:len(at)] == at for w in want) and os.path.isdir(path) and not os.path.islink(path):
                todo.append(at)
            else:
                found.append(f'{path} is on no checkout path (--path)')
    return found


def no_workspace_yet(env):
    """None when GITHUB_WORKSPACE does not exist yet and no symlink leads to where it will be (each name from the
    runner's work folder down that exists is a folder, not a symlink), else why it is refused."""
    runner = os.path.normpath(env.get('RUNNER_WORKSPACE') or '')
    ws = os.path.normpath(env['GITHUB_WORKSPACE'])
    if not os.path.isabs(runner) or runner == '/' or os.path.commonpath([ws, runner]) != runner or ws == runner:
        return f'GITHUB_WORKSPACE {ws} is not inside RUNNER_WORKSPACE {runner}'
    path = os.path.dirname(runner)
    for part in [None, os.path.basename(runner), *os.path.relpath(ws, runner).split(os.sep)]:
        path = path if part is None else os.path.join(path, part)
        if not os.path.lexists(path):
            return None
        if os.path.islink(path) or not os.path.isdir(path):
            return f'{path} is not a folder (or is a symlink)'
    return None


def heal(env, paths, record_path=None):
    """The job-started hook: keep the reused checkout after a trusted job, else empty the workspace (as prepare)."""
    if (env.get('RUNNER_ENVIRONMENT') or '') == 'github-hosted':
        say('git-clean: a GitHub-hosted runner starts on a fresh disk: nothing to heal')
        return check(env, paths)
    ws = env.get('GITHUB_WORKSPACE') or ''
    if os.path.isabs(ws) and not os.path.lexists(ws):
        why = no_workspace_yet(env)
        if why:
            say(f'::error::git-clean: refused to heal the workspace: {why}')
            return REFUSED
        say(f'git-clean: no workspace {ws} yet: nothing to heal')
        return 0
    real, why = workspace(env)
    if why:
        say(f'::error::git-clean: refused to heal the workspace: {why}')
        return REFUSED
    found, rels = [], []
    if not record_path:
        found.append('no --record: nothing shows that the job that last ran on this runner ran trusted code')
    else:
        rec, why = read_record(record_path, env)
        why = why or untrusted(rec, env)
        if why:
            found.append(why)
    if os.path.lexists(wiping(real)):
        found.append(f'{wiping(real)} is there: an earlier wipe stopped half-way')
    for p in paths:
        repo, why = inside(env, p)
        if why:
            return check(env, [p])   # refused, with check's own message
        rels.append(os.path.relpath(repo, os.path.normpath(ws)))
        found += dirt(repo, env)
    found += strays(real, rels)
    if not found:
        say(f'git-clean: the job that last ran on this runner ran trusted code and finished: the reused checkout in '
            f'{real} is kept (the checkout fetches only what is new)')
        return check(env, paths)
    for w in found[:20]:
        say(f'git-clean: {w}')
    if len(found) > 20:
        say(f'git-clean: and {len(found) - 20} more')
    why = wipe(env)
    if why:
        say(f'::error::git-clean: {why}')
        return REFUSED
    return check(env, paths)


def after(cmd):
    """Run `cmd` (heal's --then: `record started`) once heal passed: a job whose heal stopped is never recorded as
    trusted (its job-completed hook then finds no started record and records nothing trusted). REFUSED when it fails."""
    try:
        code = subprocess.run(cmd, stdin=subprocess.DEVNULL).returncode
    except OSError as e:
        say(f'::error::git-clean: {cmd[0]} cannot be run ({e.strerror or e})')
        return REFUSED
    if code != 0:
        say(f'::error::git-clean: {cmd[0]} exited {code}')
        return REFUSED
    return 0


def check(env, paths, require=False):
    bad = []
    for p in paths:
        repo, why = inside(env, p)
        bad += [why] if why else problems(repo, env, require)
    for why in bad:
        say(f'::error::git-clean: {why}. Left by an earlier job on a self-hosted runner: run fork-ci/actions/git-clean '
            f'before actions/checkout. Written by actions/checkout itself: see "What is refused" in '
            f'fork-ci/actions/git-clean/README.md')
    return REFUSED if bad else 0


def main(argv=None, env=None):
    env = os.environ if env is None else env
    p = argparse.ArgumentParser(prog='git_clean.py', description=__doc__.split('\n\n', 1)[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    pre = sub.add_parser('prepare', help='empty a self-hosted workspace, then check')
    pre.add_argument('--path', action='append', default=None, help='a checkout path to check (default .)')
    pre.add_argument('--keep-objects', action='store_true',
                     help="keep each checkout path's git object store (the rest of .git goes): a fast next checkout")
    heal_ = sub.add_parser('heal', help="a runner's job-started hook: empty the workspace only when it is dirty")
    heal_.add_argument('--path', action='append', default=None, help="a checkout path of the runner's jobs (default .)")
    heal_.add_argument('--record', help='the record file `record` writes (without one, the workspace is emptied)')
    heal_.add_argument('--then', nargs=argparse.REMAINDER, default=None,
                       help='last: a command (record started, as the record user) run only when heal passed')
    rec = sub.add_parser('record', help="the runner's job hooks, run as another user: record the job")
    rec.add_argument('when', choices=('started', 'completed'))
    rec.add_argument('--file', required=True, help='the record file (outside the work folder)')
    rec.add_argument('--config', help='started: the JSON of runner, token_file, repos {repo: [trusted refs]}, api')
    chk = sub.add_parser('check', help='refuse a git config actions/checkout does not write')
    chk.add_argument('--path', action='append', required=True)
    chk.add_argument('--require', action='store_true', help='a missing .git is refused too')
    a = p.parse_args(argv)
    if a.cmd == 'record':
        return record(env, a.when, a.file, a.config)
    paths = [x for line in (a.path or ['.']) for x in line.splitlines() if x.strip()] or ['.']
    if a.cmd == 'heal':
        code = heal(env, paths, a.record)
        return after(a.then) if code == 0 and a.then else code
    if a.cmd == 'prepare':
        why = wipe(env, paths if a.keep_objects else None)
        if why:
            say(f'::error::git-clean: {why}')
            return REFUSED
        return check(env, paths)
    return check(env, paths, a.require)


if __name__ == '__main__':
    sys.exit(main())
