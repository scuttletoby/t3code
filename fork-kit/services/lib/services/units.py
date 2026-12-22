"""The unit files this kit writes: what one says, which ones are the kit's, and an atomic write.

A unit is the kit's only when its first line is HEADER and it is a plain file: anything else at that path (a unit
the owner wrote, a link) is never overwritten or removed.
"""
import contextlib, os, re, stat, tempfile

from . import decl

DIRS = {'system': '/etc/systemd/system', 'user': '/etc/systemd/user'}
HEADER = '# fork-kit services: written by fork-services install'
UNIT = re.compile(r'^fork-svc\.([a-z0-9][a-z0-9-]*)\.([a-z0-9][a-z0-9-]*)\.service\Z')
HOOK = '/usr/bin/python3 -I -B /usr/local/libexec/fork-services/current/bin/fork-services hook'


def unit_name(project, name):
    return f'fork-svc.{project}.{name}.service'


def path_of(scope, project, name):
    return f'{DIRS[scope]}/{unit_name(project, name)}'


def quote(arg):
    """One word of an Exec*= line, taken by systemd as it is: no specifier (%), variable ($) or escape expands."""
    return '"' + arg.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def render(svc):
    """The unit file's text for one declared service."""
    unit = unit_name(svc.project, svc.name)
    lines = [f'{HEADER} from {decl.ETC}/{svc.project}.json.',
             f'# Changed by hand, the next install writes it again; `fork-services uninstall {svc.project} '
             f'{svc.name}` removes it (fork-kit/services/README.md).',
             '[Unit]', f'Description={svc.project}/{svc.name} (fork-kit services)']
    if svc.scope == 'user':
        lines.append(f'ConditionUser={svc.user}')
    lines += ['', '[Service]', 'Type=exec']
    if svc.scope == 'system':
        lines.append(f'User={svc.user}')
    lines.append('ExecStart=' + ' '.join(quote(a) for a in svc.command))
    if svc.health:
        lines.append('ExecStartPost=' + ' '.join(quote(a) for a in svc.health['command']))
    # "-": a report that could not go out never marks the run failed; "+": as root, which sends it as notifyUser
    lines.append(f'ExecStopPost={"-+" if svc.scope == "system" else "-"}{HOOK} {svc.scope} {svc.project} {svc.name}')
    lines += ['Restart=on-failure', f'RestartSec={svc.restart_seconds}']
    if svc.working_directory:
        lines.append(f'WorkingDirectory={svc.working_directory}')
    if svc.env_file:
        lines.append(f'EnvironmentFile={svc.env_file}')
    lines += [f'SyslogIdentifier={unit[:-len(".service")]}', '',
              '[Install]', f'WantedBy={"multi-user.target" if svc.scope == "system" else "default.target"}', '']
    return '\n'.join(lines)


def ours(path):
    """The kit wrote the file at `path` (its first line says so) and it is no link."""
    real = decl.PREFIX + path
    try:
        if not stat.S_ISREG(os.lstat(real).st_mode):
            return False
        with open(real, encoding='utf-8') as f:
            return f.readline().startswith(HEADER)
    except (OSError, UnicodeDecodeError):
        return False


def read(path):
    with contextlib.suppress(OSError, UnicodeDecodeError), open(decl.PREFIX + path, encoding='utf-8') as f:
        return f.read()
    return None


def installed():
    """{(scope, project, name): {'path', 'user'}} of every unit file the kit wrote, declared or not."""
    out = {}
    for scope, folder in DIRS.items():
        try:
            names = os.listdir(decl.PREFIX + folder)
        except FileNotFoundError:
            continue
        for n in sorted(names):
            m = UNIT.match(n)
            path = f'{folder}/{n}'
            if m and ours(path):
                out[(scope, m.group(1), m.group(2))] = {'path': path, 'user': user_of(read(path) or '', scope)}
    return out


def user_of(text, scope):
    key = 'User=' if scope == 'system' else 'ConditionUser='
    return next((line[len(key):] for line in text.splitlines() if line.startswith(key)), None)


def write(path, text):
    """Atomic (a temporary file beside it, fsync, rename) and only when the text differs. True when written."""
    real = decl.PREFIX + path
    if read(path) == text and not os.path.islink(real) and stat.S_IMODE(os.lstat(real).st_mode) == 0o644:
        return False
    folder = os.path.dirname(real)
    os.makedirs(folder, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=f'.{os.path.basename(real)}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, real)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return True
