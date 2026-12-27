"""A cgroup v2 service with Delegate=memory and DelegateSubgroup=heavy-agents.

Only the service manager sets the unit's own limits. The service runs in heavy-agents, leaving the root empty
so the kernel can distribute memory to a sibling slice. Each command moves itself before exec.
"""
import os
from pathlib import Path


CGROUP = '/sys/fs/cgroup'
AGENTS = 'heavy-agents'


def current(root=''):
    """The service containing this process, including calls inside a job. Never take a path from the environment."""
    try:
        lines = Path(root + '/proc/self/cgroup').read_text().splitlines()
    except (OSError, UnicodeError):
        return None
    for line in lines:
        if not line.startswith('0::/') or '..' in line.split('/'):
            continue
        path = Path(line[3:])
        for parent in path.parents:
            if parent.name.endswith('.service') and not parent.name.startswith('user@'):
                if (Path(root + CGROUP + str(parent)) / AGENTS).is_dir():
                    return str(parent)
    return None


def ceiling(folder):
    """Refuse a missing or uncapped delegation, including a half-configured service."""
    folder = Path(folder)
    if 'memory' not in (folder / 'cgroup.controllers').read_text().split():
        raise OSError(f'{folder}: memory is not delegated')
    value = (folder / 'memory.max').read_text().strip()
    if not value.isdigit() or int(value) <= 0:
        raise OSError(f'{folder}: the service needs a finite MemoryMax')
    for key in ('', 'cgroup.procs', 'cgroup.subtree_control'):
        if not os.access(folder / key, os.W_OK):
            raise OSError(f'{folder / key}: no writable delegation')
    if (folder / 'cgroup.procs').read_text().strip():
        raise OSError(f'{folder}: move service processes into {AGENTS} first')
    return int(value)


def slice_path(name):
    """systemd's folder of a slice: a-b.slice is a.slice/a-b.slice."""
    parts = name[:-len('.slice')].split('-')
    return '/'.join('-'.join(parts[:i + 1]) + '.slice' for i in range(len(parts)))


class Service:
    def __init__(self, path, name):
        self.root = Path(CGROUP + path)
        self.group = path + '/' + slice_path(name)
        self.folder = Path(CGROUP + self.group)

    def prepare(self, limits):
        cap = ceiling(self.root)
        parent = self.root
        for part in self.folder.relative_to(self.root).parts:
            (parent / 'cgroup.subtree_control').write_text('+memory')
            parent /= part
            parent.mkdir(exist_ok=True)
        # One shared hard ceiling for all jobs. The unit cap still covers the server and every sibling too.
        (parent / 'memory.max').write_text(str(cap))
        (parent / 'cgroup.subtree_control').write_text('+memory')
        if not os.access(parent, os.W_OK):
            raise OSError(f'{parent}: cannot start a job here')
        if limits is not None:
            limits.update(MemoryMax=cap, MemoryHigh=None)
        return self.group

    def start(self, unit):
        folder = self.folder / unit
        folder.mkdir()
        return folder / 'cgroup.procs'

    def remove(self, unit):
        try:
            (self.folder / unit).rmdir()
        except OSError:
            pass  # kept, still stopping or already gone; sweep finds empty groups too
