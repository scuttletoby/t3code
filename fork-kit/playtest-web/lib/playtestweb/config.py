"""A project's facts: /etc/fork-kit/playtest-web/<project>.json, written by the owner, owned by root (README.md,
Project file).

Nothing here comes from the worktree or the agent: the step's arguments name the project, the file names the rest.
"""
import json, os, re, stat

import machine_file

CONFIG_DIR = '/etc/fork-kit/playtest-web'
OWNER_UID = 0                  # tests only: who must own the project file
VERSION = 1
PROJECT = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
ENV_NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
MAX_ARGS = 50
MAX_ENV_BYTES = 64 * 1024
KEYS = {'version', 'command', 'ports', 'envFile', 'targets', 'leaseMinutes', 'readySeconds'}


class ConfigError(Exception):
    pass


class Project:
    def __init__(self, name, path, command, ports, env_file, targets, lease_minutes, ready_seconds):
        self.name, self.path, self.command, self.ports = name, path, command, ports
        self.env_file, self.targets = env_file, targets
        self.lease_minutes, self.ready_seconds = lease_minutes, ready_seconds

    def argv(self, port):
        return [a.replace('{port}', str(port)) for a in self.command]

    def env(self, worktree):
        """The env file's names and values, read as data (never run by a shell). {} without one."""
        if self.env_file is None:
            return {}
        return read_env_file(self.env_file, worktree)


def path_of(name):
    if not PROJECT.match(name or ''):
        raise ConfigError(f'--project {name!r}: lower-case letters, digits, ".", "_" and "-" (up to 64)')
    return os.path.join(CONFIG_DIR, f'{name}.json')


def load(name):
    path = path_of(name)
    try:
        text = machine_file.read_protected_text(path, owner_uid=OWNER_UID)
    except machine_file.MachineFileError as e:
        raise ConfigError(f'{e} (the owner writes it as root: fork-kit/playtest-web/README.md)') from None
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ConfigError(f'{path}: not JSON ({e})') from None
    if not isinstance(data, dict):
        raise ConfigError(f'{path}: not a JSON object')
    unknown = sorted(set(data) - KEYS)
    if unknown:
        raise ConfigError(f'{path}: unknown key {unknown[0]!r}')
    if data.get('version') != VERSION:
        raise ConfigError(f'{path}: "version" must be {VERSION} (this kit knows no other)')

    command = data.get('command')
    if (not isinstance(command, list) or not command or len(command) > MAX_ARGS
            or not all(isinstance(a, str) and a and '\0' not in a for a in command)):
        raise ConfigError(f'{path}: "command" must be a list of 1 to {MAX_ARGS} non-empty strings')
    if not os.path.isabs(command[0]):
        raise ConfigError(f'{path}: "command" must start with the program\'s full path, not {command[0]!r}: a bare '
                          'name or a relative path would be found in the worktree or the PATH, which the agent '
                          'can change')

    ports = data.get('ports')
    if (not isinstance(ports, dict) or set(ports) != {'from', 'to'}
            or not all(type(ports[k]) is int for k in ('from', 'to'))
            or not 1024 <= ports['from'] <= ports['to'] <= 65535 or ports['to'] - ports['from'] >= 1000):
        raise ConfigError(f'{path}: "ports" must be {{"from": N, "to": M}}, 1024 <= N <= M <= 65535, at most 1000')

    env_file = data.get('envFile')
    if env_file is not None and (not isinstance(env_file, str) or not os.path.isabs(env_file)):
        raise ConfigError(f'{path}: "envFile" must be a full path')

    targets = data.get('targets')
    if targets is not None and (not isinstance(targets, list) or not targets
                                or not all(isinstance(t, str) and t for t in targets)):
        raise ConfigError(f'{path}: "targets" must be a non-empty list of names')

    lease = data.get('leaseMinutes', 30)
    if type(lease) is not int or not 5 <= lease <= 1440:
        raise ConfigError(f'{path}: "leaseMinutes" must be a whole number from 5 to 1440')
    ready = data.get('readySeconds', 60)
    if type(ready) is not int or not 1 <= ready <= 600:
        raise ConfigError(f'{path}: "readySeconds" must be a whole number from 1 to 600')
    return Project(name, path, command, (ports['from'], ports['to']), env_file, targets, lease, ready)


def read_env_file(path, worktree):
    """KEY=VALUE lines (blank lines and # comments aside), no shell, no quotes taken off. The file must be outside
    the worktree, a plain file (no link), owned by root or by the user who runs the step, and not writable by others,
    so the agent cannot swap it from the worktree. Where it is is checked by the file opened (its folders' links may
    change between a check by name and the open), and the open never waits (O_NONBLOCK: a FIFO is refused, not read)."""
    tree = os.path.realpath(worktree) + os.sep
    if os.path.realpath(path).startswith(tree):
        raise ConfigError(f'{path}: the env file must not be in the worktree (the agent edits it)')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError as e:
        raise ConfigError(f'{path}: cannot be read ({e.strerror or e})') from None
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ConfigError(f'{path}: not a plain file')
        try:
            opened = os.readlink(f'/proc/self/fd/{f.fileno()}')
        except OSError as e:
            raise ConfigError(f'{path}: where the file opened is cannot be read ({e.strerror or e})') from None
        if (opened + os.sep).startswith(tree) or not os.path.isabs(opened):
            raise ConfigError(f'{path}: the env file must not be in the worktree (the agent edits it)')
        if st.st_uid not in (OWNER_UID, os.geteuid()) or st.st_mode & 0o022:
            raise ConfigError(f'{path}: must be owned by root or this user and not writable by group or others')
        raw = f.read(MAX_ENV_BYTES + 1)
    if len(raw) > MAX_ENV_BYTES:
        raise ConfigError(f'{path}: larger than {MAX_ENV_BYTES} bytes')
    env = {}
    for n, line in enumerate(raw.decode('utf-8', 'replace').splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        name, eq, value = line.partition('=')
        if not eq or not ENV_NAME.match(name.strip()) or '\0' in value:
            raise ConfigError(f'{path}:{n}: not a NAME=value line')
        env[name.strip()] = value
    return env
