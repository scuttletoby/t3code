"""A project's always-on services: /etc/fork-kit/services/<project>.json, written by the owner as root (README.md,
Declarations).

Read only from that root-owned file, never from a project's checkout: what an agent commits never becomes a unit.
"""
import json, os, pwd, re, stat

import machine_file

ETC = '/etc/fork-kit/services'
PREFIX = ''                    # tests only: every fixed path is read under this folder
OWNER_UID = 0                  # tests only: who must own the declarations (root)
VERSION = 1
NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}\Z')     # project and service names: no dot, so a unit name splits back
USER = re.compile(r'^[a-z_][a-z0-9_-]{0,31}\Z')
PATH = re.compile(r'^/[A-Za-z0-9._/@+-]*\Z')          # a path systemd takes as it is (no quoting, no specifier)
SCOPES = ('system', 'user')
MAX_ARGS = 100


class DeclError(Exception):
    pass


class Service:
    def __init__(self, project, name, d):
        self.project, self.name = project, name
        self.scope, self.user, self.command = d['scope'], d['user'], d['command']
        self.working_directory, self.env_file = d['workingDirectory'] or None, d['envFile'] or None
        self.restart_seconds = d['restartSeconds']
        self.health = d['health']

    @property
    def key(self):
        return (self.scope, self.project, self.name)


def path_of(project):
    if not NAME.match(project or ''):
        raise DeclError(f'project {project!r}: lower-case letters, digits and "-" (up to 40, no dot)')
    return f'{ETC}/{project}.json'


def projects():
    """The project names that have a declaration file (sorted); [] when the folder is not there."""
    try:
        names = os.listdir(PREFIX + ETC)
    except FileNotFoundError:
        return []
    return sorted(n[:-5] for n in names if n.endswith('.json') and NAME.match(n[:-5]))


def _command(v):
    if not v or len(v) > MAX_ARGS or not all(isinstance(a, str) and a and _plain(a) for a in v):
        return f'must be a list of 1 to {MAX_ARGS} non-empty strings without control characters'
    if not os.path.isabs(v[0]):
        return (f'must start with the program\'s full path, not {v[0]!r}: a bare name would be looked up in a PATH '
                'someone else may change')
    return None


def _plain(s):
    return not any(ord(c) < 32 or ord(c) == 127 for c in s)


def _path(v):
    return None if not v or (PATH.match(v) and '/../' not in v + '/' and '/./' not in v + '/') else \
        'must be a full path of letters, digits and . _ / @ + - (no .. or .)'


def _between(low, high):
    return lambda v: None if low <= v <= high else f'must be from {low} to {high}'


SERVICE = {
    'scope': (str, machine_file.REQUIRED, lambda v: None if v in SCOPES else 'must be "system" or "user"'),
    'user': (str, machine_file.REQUIRED, lambda v: None if USER.match(v) else 'must be a login name'),
    'command': (list, machine_file.REQUIRED, _command),
    'workingDirectory': (str, '', _path),
    'envFile': (str, '', _path),
    'restartSeconds': (int, 5, _between(1, 3600)),
    'health': (dict, None, None),
}
HEALTH = {
    'command': (list, machine_file.REQUIRED, _command),
    'timeoutSeconds': (int, 10, _between(1, 60)),
}


def load(project):
    """[Service] of one project, checked; DeclError naming the file and the reason."""
    path = path_of(project)
    try:
        text = machine_file.read_protected_text(PREFIX + path, owner_uid=OWNER_UID)
    except machine_file.MachineFileError as e:
        raise DeclError(f'{e} (the owner writes it as root: fork-kit/services/README.md)') from None
    try:
        data = json.loads(text, object_pairs_hook=_no_twice)
    except ValueError as e:
        raise DeclError(f'{path}: not JSON ({e})') from None
    if not isinstance(data, dict) or set(data) != {'version', 'services'}:
        raise DeclError(f'{path}: must be {{"version": {VERSION}, "services": {{...}}}} and nothing else')
    if data['version'] != VERSION:
        raise DeclError(f'{path}: "version" must be {VERSION} (this kit knows no other)')
    if not isinstance(data['services'], dict):
        raise DeclError(f'{path}: "services" must be an object of service name to service')
    out = []
    try:
        for name, d in sorted(data['services'].items()):
            if not NAME.match(name):
                raise DeclError(f'{path}: service {name!r}: lower-case letters, digits and "-" (up to 40, no dot)')
            d = machine_file.fields(d, SERVICE, f'{path}: {name}')
            if d['health'] is not None:
                d['health'] = machine_file.fields(d['health'], HEALTH, f'{path}: {name}.health')
            out.append(Service(project, name, d))
    except machine_file.MachineFileError as e:
        raise DeclError(str(e)) from None
    return out


def _no_twice(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f'key {k!r} is given twice')
        out[k] = v
    return out


def install_problems(svc, notify_user):
    """What makes this service unsafe or impossible to install as a unit, checked when it is installed (not on every
    list): its user, its program (it runs as that user, so only root or that user may change it), its env file (read
    by systemd: root-owned like the declaration) and, for a system unit, who its crash reports go out as."""
    where = f'{svc.project}/{svc.name}'
    try:
        uid = pwd.getpwnam(svc.user).pw_uid
    except KeyError:
        return [f'{where}: user {svc.user!r} does not exist']
    problems = []
    for what, path in [('program', svc.command[0])] + ([('health program', svc.health['command'][0])]
                                                       if svc.health else []):
        why = _owned_by(os.path.realpath(PREFIX + path), {0, OWNER_UID, uid})
        if why:
            problems.append(f'{where}: the {what} {path}: {why} (it runs as {svc.user})')
    if svc.env_file:
        try:
            machine_file.read_protected_text(PREFIX + svc.env_file, owner_uid=OWNER_UID)
        except machine_file.MachineFileError as e:
            problems.append(f'{where}: envFile: {e}')
    if svc.scope == 'system' and not notify_user:
        problems.append(f'{where}: a system unit reports its crashes as the machine file\'s "services".notifyUser '
                        '(the user T3 and unit-watch run as), and none is set')
    return problems


def _owned_by(real, uids):
    """Why someone other than `uids` could change the file at `real` (or the folders it is in), or None."""
    try:
        st = os.stat(real)
    except OSError as e:
        return f'cannot be read ({e.strerror})'
    if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o111:
        return 'not an executable file'
    path = real
    while True:
        st = os.lstat(path)
        if st.st_uid not in uids or (st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX):
            return f'{path} is owned by uid {st.st_uid} (not root or the user it runs as) or writable by group or others'
        if path == '/':
            return None
        path = os.path.dirname(path)
