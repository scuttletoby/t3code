"""The user's `t3` launchers into this home's runtimes, found and moved the way upstream does (pinnedRuntime.ts).

Upstream's install scripts and `t3 update` write a POSIX script launcher (`posixLauncherScript`):
`#!/bin/sh\\nexec '<home>/runtime/versions/<v>/t3' "$@"\\n`; older installs left a symlink there instead. Both
are launchers of this home when they lead to `<home>/runtime/versions/<v>/t3`. A script is one only when it is
exactly what upstream writes (`readPosixLauncherTarget`: a user's own wrapper never is), executable, and its target
is in this home's runtime/versions; a symlink only when it leads there. Anything else (missing, a launcher of
another install, an edited script, a plain copy of t3) is not this home's and is never touched.

Where: the launchers upstream recorded in runtime/launchers, then its default ($T3CODE_INSTALL_BIN_DIR or
~/.local/bin)/t3, as upstream's prune finds them. A path that links to a script stands for the script itself
(upstream's `findPosixLaunchers`: the script is rewritten, the alias keeps working).

repoint() moves each to a version: a symlink by a new link renamed over it (as the kit always did), a script by a
new script written next to it (a `.t3-*` staging file, mode 755) renamed over it (`writePosixLauncher`). Each rename
is whole: a launcher is the old one or the new one, never half. It is safe to run again: one that already leads to
the version is left alone, so a run stopped after a rename and before its journal step is finished by the next one,
whatever the journal says. A stop before a rename can leave a `.t3-*` staging file beside the launcher, as
upstream's can; nothing runs it.
"""
import os, re, stat, tempfile

_SCRIPT = re.compile(r"#!/bin/sh\nexec '((?:[^']|'\\'')*)' \"\$@\"\n")
_MAX_SCRIPT = 4096  # upstream reads no bigger file: never a runtime binary found the same way


def script_text(executable):
    """upstream's posixLauncherScript."""
    return "#!/bin/sh\nexec '" + executable.replace("'", "'\\''") + "' \"$@\"\n"


def script_target(path):
    """The executable a script exactly as upstream writes it runs (readPosixLauncherTarget), else None."""
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_SCRIPT:
            return None
        with open(path, encoding='utf-8', newline='') as f:
            m = _SCRIPT.fullmatch(f.read())
    except (OSError, UnicodeDecodeError):
        return None
    return m.group(1).replace("'\\''", "'") if m else None


def _version(home, path):
    """The version whose `runtime/versions/<v>/t3` of this home `path` leads to, else None."""
    versions = os.path.realpath(os.path.join(home, 'runtime', 'versions'))
    m = re.fullmatch(re.escape(versions) + r'/([^/]+)/t3', os.path.realpath(path))
    return m.group(1) if m else None


def candidates(home):
    """Where upstream looks: the recorded launchers, then its default bin dir's t3 (absolute paths only)."""
    try:
        with open(os.path.join(home, 'runtime', 'launchers'), encoding='utf-8') as f:
            found = [line.strip() for line in f if line.strip()]
    except OSError:
        found = []
    found.append(os.path.join(os.environ.get('T3CODE_INSTALL_BIN_DIR') or os.path.expanduser('~/.local/bin'), 't3'))
    return [p for p in dict.fromkeys(found) if os.path.isabs(p)]


def which(home, path):
    """(kind, path to rewrite, version) when `path` is a launcher of this home: ('link', path, v) for a symlink that
    leads into its runtimes, ('script', the script's real path, v) for an executable upstream script whose target is
    there; else None."""
    v = _version(home, path)
    if os.path.islink(path) and v is not None:
        return 'link', path, v
    script = os.path.realpath(path)
    target = script_target(script)
    try:
        runs = os.stat(script).st_mode & 0o111
    except OSError:
        return None
    if target is None or not runs or not os.path.isabs(target):
        return None
    v = _version(home, target)
    return ('script', script, v) if v is not None else None


def found(home):
    """[(kind, path, version)] of every launcher of this home, each path once."""
    out, seen = [], set()
    for p in candidates(home):
        hit = which(home, p)
        if hit and hit[1] not in seen:
            seen.add(hit[1])
            out.append(hit)
    return out


def write_script(path, executable):
    """upstream's writePosixLauncher: the script written to a staging file beside `path`, made 755, renamed over it
    (a symlink there is replaced, never written through)."""
    fd, staging = tempfile.mkstemp(prefix='.t3-', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            f.write(script_text(executable))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(staging, 0o755)
        os.replace(staging, path)
    except BaseException:
        try:
            os.unlink(staging)
        except OSError:
            pass
        raise


def repoint(home, version):
    """Point every launcher of this home at `version`'s t3; the paths moved. One already there is left alone."""
    target, moved = os.path.join(home, 'runtime', 'versions', version, 't3'), []
    for kind, path, at in found(home):
        if at == version:
            continue
        if kind == 'link':
            tmp = f'{path}.golive-{os.getpid()}'
            os.symlink(target, tmp)
            os.replace(tmp, path)
        else:
            write_script(path, target)
        moved.append(path)
    return moved
