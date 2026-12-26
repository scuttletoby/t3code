"""offsitebackup.config: the machine file's "offsite-backup" section (fork-kit/offsite-backup/README.md).

  "offsite-backup": {
    "repository": "rclone:remote:backup-repo",
    "passwordFile": "file:/etc/offsite-backup/restic-password",
    "rcloneConfig": "/etc/offsite-backup/rclone.conf",
    "snapshots": [{"mount": "/home", "dir": "/mnt/top/@btrbk-snapshots", "prefix": "@home.", "maxAgeHours": 3}],
    "paths": ["/home/user/data", "/etc"],
    "exclude": ["/home/user/data/cache"],
    "mustExist": [{"path": "/home/user/data/app.sqlite", "minBytes": 1048576}],
    "verifyPaths": ["/home/user/data/app.sqlite"],
    "limitUploadKiB": 8192
  }

Paths under a snapshot's "mount" are read from that mount's newest snapshot, bound read-only over the mount in a
private mount namespace: every file of one mount comes from the same instant, and restic records the real paths.
Plain Python 3.
"""
import os, re, sys

_kit = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
_common = os.path.join(_kit, 'common')
sys.path.insert(0, _common if os.path.isfile(os.path.join(_common, 'machine_file.py'))
                else os.path.join(os.path.dirname(_kit), 'common'))
import machine_file  # noqa: E402

KIT = 'offsite-backup'
MACHINE_PATH = None   # tests only; shipped commands read the fixed path
OWNER_UID = 0         # tests only
REQ = machine_file.REQUIRED
MachineFileError = machine_file.MachineFileError
PREFIX_RE = re.compile(r'^[A-Za-z0-9@._-]{1,64}$')


def _abs(v):
    return None if os.path.isabs(v) and '..' not in v.split('/') and v == os.path.normpath(v) else \
        'must be a normal absolute path without ..'


def _abs_list(v):
    for p in v:
        if not isinstance(p, str) or _abs(p):
            return 'each entry must be a normal absolute path without .. (it has %r)' % (p,)
    return None if len(set(v)) == len(v) else 'a path is given twice'


def _file_ref(v):
    return None if v.startswith('file:') and not _abs(v[5:]) else 'must be "file:<absolute path>"'


def _positive(v):
    return None if v > 0 else 'must be more than 0'


def _snapshot(obj, where):
    fields = {'mount': (str, REQ, _abs), 'dir': (str, REQ, _abs)}
    if isinstance(obj, dict) and obj.get('onDemand') is True:
        fields['onDemand'] = (bool, REQ, None)
    else:
        fields['prefix'] = (str, REQ, lambda v: None if PREFIX_RE.fullmatch(v) else 'must be letters, digits, @ . _ -')
        fields['maxAgeHours'] = (int, 3, _positive)
    s = machine_file.fields(obj, fields, where)
    if s['mount'] == '/':
        raise MachineFileError(f'{where}.mount: "/" cannot be bound over')
    return s


def _must(obj, where):
    return machine_file.fields(obj, {'path': (str, REQ, _abs), 'minBytes': (int, 1, _positive)}, where)


def load(section=None):
    """The checked section, defaults filled in. Refuses (MachineFileError) anything it does not fully understand."""
    if section is None:
        section = machine_file.read_section(KIT, MACHINE_PATH, OWNER_UID)
    where = KIT
    s = machine_file.fields(section, {
        'repository': (str, REQ, lambda v: None if v.strip() == v and v else 'must not be empty'),
        'passwordFile': (str, REQ, _file_ref),
        'rcloneConfig': (str, None, _abs),
        'cacheDir': (str, '/var/cache/offsite-backup', _abs),
        'stampFile': (str, '/var/lib/offsite-backup/last-ok', _abs),
        'lockFile': (str, '/run/lock/offsite-backup.lock', _abs),
        'host': (str, None, lambda v: None if re.match(r'^[a-z0-9][a-z0-9-]{0,62}$', v) else 'bad host name'),
        'snapshots': (list, [], None),
        'paths': (list, REQ, _abs_list),
        'exclude': (list, [], lambda v: None if all(isinstance(x, str) and x for x in v) else 'strings only'),
        'mustExist': (list, [], None),
        'verifyPaths': (list, [], _abs_list),
        'limitUploadKiB': (int, REQ, _positive),
        'packSizeMiB': (int, 64, lambda v: None if 4 <= v <= 128 else 'must be 4 to 128'),
    }, where)
    if not s['paths']:
        raise MachineFileError(f'{where}.paths: is empty')
    s['snapshots'] = [_snapshot(o, f'{where}.snapshots[{i}]') for i, o in enumerate(s['snapshots'])]
    mounts = [x['mount'] for x in s['snapshots']]
    if len(set(mounts)) != len(mounts):
        raise MachineFileError(f'{where}.snapshots: a mount is given twice')
    s['mustExist'] = [_must(o, f'{where}.mustExist[{i}]') for i, o in enumerate(s['mustExist'])]
    for snap in s['snapshots']:
        if not snap.get('onDemand'):
            continue
        mount = snap['mount']
        if ',' in mount or '=' in mount:
            raise MachineFileError(f'{where}: snapshot tag cannot represent {mount}')
        if mount not in s['paths'] or not any(mount_of(m['path'], s['snapshots']) == snap for m in s['mustExist']):
            raise MachineFileError(f'{where}: {mount} needs its own paths entry and a mustExist file inside it')
        if mount_of(snap['dir'], s['snapshots']):
            raise MachineFileError(f'{where}: {snap["dir"]} would be hidden by a snapshot mount')
    s['passwordFile'] = s['passwordFile'][5:]
    return s


def mount_of(path, snapshots):
    """The snapshot entry whose mount holds path (the longest), or None: path is read live."""
    best = None
    for snap in snapshots:
        m = snap['mount']
        if (path == m or path.startswith(m + '/')) and (best is None or len(m) > len(best['mount'])):
            best = snap
    return best
