"""The machine file's "clock" section (fork-kit/clock/README.md, Settings). No section, or no machine file: role
system with the defaults."""
import re

import machine_file

KIT = 'clock'
ROLES = ('owner', 'follower', 'system')
DEFAULT_SERVERS = ('time.cloudflare.com', 'time.google.com', 'pool.ntp.org')
_HOST = re.compile(r'^[A-Za-z0-9][A-Za-z0-9.:-]{0,252}$')


def _between(low, high):
    return lambda v: None if low <= v <= high else f'must be from {low} to {high}'


def _servers(value):
    if not 2 <= len(value) <= 10:
        return 'must name 2 to 10 time servers (the offset is the median of at least 2 answers)'
    bad = [v for v in value if not isinstance(v, str) or not _HOST.match(v)]
    if bad:
        return f'{bad[0]!r} is not a host name or address'
    if len(set(value)) != len(value):
        return 'names a server twice'
    return None


SPEC = {
    'role': (str, 'system', lambda v: None if v in ROLES else f'must be one of: {", ".join(ROLES)}'),
    'limitSeconds': ((int, float), 1.0, _between(0.05, 60)),
    'servers': (list, list(DEFAULT_SERVERS), _servers),
    'unknownRuns': (int, 3, _between(1, 144)),
}


def parse(section, where):
    """The checked settings of one section (None: no section)."""
    cfg = machine_file.fields(dict(section or {}), SPEC, where)
    cfg['limitSeconds'] = float(cfg['limitSeconds'])
    cfg['servers'] = list(cfg['servers'])
    return cfg


def read(path=None, owner_uid=0):
    """The settings from the machine file (path and owner_uid: tests and the installer's fake host only). Raises
    machine_file.MachineFileError for a broken file or section; a missing one is role system."""
    path = path or machine_file.default_path()
    return parse(machine_file.read_section(KIT, path, owner_uid, optional=True), f'{path}: {KIT}')
