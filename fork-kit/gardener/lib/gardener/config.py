"""gardener.config: the machine file's "gardener" section (fork-kit/gardener/README.md, Config).

  "gardener": {
    "stateDir": "~/.local/state/gardener",
    "gh": "gh",
    "unitsCheck": true,
    "projects": [{
      "name": "example", "repo": "OWNER/REPO", "reportRepo": "OWNER/REPO", "root": "/srv/example/repo", "pull": true,
      "schedule": "04:00", "quietHours": "02:00-07:00", "timeZone": "Europe/London",
      "model": {"endpoint": "http://127.0.0.1:8080/v1", "model": "example-model"},
      "checks": [{"name": "context-budget", "options": {...}},
                 {"path": "/srv/example/bin/doc-check", "id": "docs"}]
    }]
  }

A check is a general one shipped with the kit ("name") or a project's own script ("path"); the kit never names a
project's checks. Anything it does not fully understand is refused whole (machine_file's rules): a typo is never
ignored. Paths are absolute or start with "~/" (the home of the user the gardener runs as). Plain Python 3.
"""
import json, os, re, sys

_kit = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
_common = os.path.join(_kit, 'common')
sys.path.insert(0, _common if os.path.isfile(os.path.join(_common, 'machine_file.py'))
                else os.path.join(os.path.dirname(_kit), 'common'))
import machine_file, t3_api  # noqa: E402

KIT = 'gardener'
MACHINE_PATH = None   # tests only; shipped commands read the fixed path
OWNER_UID = 0         # tests only
REQ = machine_file.REQUIRED
MachineFileError = machine_file.MachineFileError

CHECKS_DIR = os.path.join(_kit, 'checks')
GENERAL_CHECKS = ('align', 'checkouts', 'ci-cost', 'cleaner-daily', 'context-budget', 'disk', 'efficiency-done',
                  'facts', 'flakes', 'install-drift', 'label-hygiene', 'machine-tools', 'measurement-ledger',
                  'queue-wait', 'reservations', 'review-tiers', 'tool-turns', 'units', 'usage-pace', 'waiting-list',
                  'workflows-off', 'worktrees')
NAME_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
REPO_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$')
TIME_RE = re.compile(r'^([01][0-9]|2[0-3]):([0-5][0-9])$')
COMMAND_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$')
REPO_PATH_RE = re.compile(r'^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$')


def _path(value):
    if not (os.path.isabs(value) or value.startswith('~/')) or '\0' in value:
        return 'must be an absolute path or start with "~/"'
    return None


def _path_or_empty(value):
    return _path(value) if value else None


def _name(value):
    return None if NAME_RE.match(value) and value not in ('.', '..') else \
        'must be lower case letters, digits, ".", "_" or "-" (at most 64)'


def _repo(value):
    return None if not value or (REPO_RE.match(value) and value.split('/')[1] not in ('.', '..')) else \
        'must be OWNER/REPO'


def _repo_path_or_empty(value):
    return None if not value or (REPO_PATH_RE.match(value) and '..' not in value.split('/')) else \
        'must be a path in the repository (relative, no "..")'


def _thread_or_empty(value):
    return None if not value or (value.strip() == value and len(value) <= 200 and not any(c.isspace() for c in value)) \
        else 'must be a T3 thread id (no blanks, at most 200 characters)'


def _time(value):
    return None if TIME_RE.match(value) else 'must be HH:MM (24 hours)'


def _time_or_empty(value):
    return _time(value) if value else None


def _quiet(value):
    if not value:
        return None
    parts = value.split('-')
    if len(parts) != 2 or not all(TIME_RE.match(p) for p in parts) or parts[0] == parts[1]:
        return 'must be "HH:MM-HH:MM" (two different times; it may wrap past midnight)'
    return None


def _zone(value):
    if not value:
        return None
    try:
        import zoneinfo
        zoneinfo.ZoneInfo(value)
    except Exception:
        return 'is not a time zone this machine knows'
    return None


def _command(value):
    return None if COMMAND_RE.match(value) or not _path(value) else \
        'must be a command name (found on PATH) or an absolute path'


def _endpoint(value):
    return None if re.match(r'^https?://[^\s/]+(/[^\s]*)?$', value) else 'must be an http:// or https:// URL'


def _seconds(lo, hi):
    return lambda v: None if lo <= v <= hi else f'must be {lo} to {hi}'


def model(obj, where):
    return machine_file.fields(obj, {
        'endpoint': (str, REQ, _endpoint),
        'model': (str, REQ, lambda v: None if v.strip() else 'must not be empty'),
        'timeoutSeconds': (int, 120, _seconds(1, 3600)),
        'maxFiles': (int, 5, _seconds(0, 50)),
        'maxFileBytes': (int, 20000, _seconds(0, 200000)),
    }, where)


def check(obj, where):
    c = machine_file.fields(obj, {
        'name': (str, '', None),
        'path': (str, '', _path_or_empty),
        'id': (str, '', lambda v: _name(v) if v else None),
        'options': (dict, None, None),
        'fix': (bool, False, None),
        'timeoutSeconds': (int, None, _seconds(1, 3600)),     # a hard cap only where a check needs one
        'publicText': (bool, False, None),
    }, where)
    if bool(c['name']) == bool(c['path']):
        raise MachineFileError(f'{where}: give exactly one of "name" (a general check: {", ".join(GENERAL_CHECKS)}) '
                               'or "path" (a project check)')
    if c['name'] and c['name'] not in GENERAL_CHECKS:
        raise MachineFileError(f'{where}.name: {c["name"]!r} is not a general check '
                               f'(known: {", ".join(GENERAL_CHECKS)}); a project check is given by "path"')
    if c['name'] and c['publicText']:
        raise MachineFileError(f'{where}.publicText: only for a project check ("path"); a general check\'s text is '
                               'always shown')
    c['options'] = c['options'] or {}
    c['id'] = c['id'] or c['name'] or _name_from_path(c['path'])
    return c


def brief(obj, where):
    b = machine_file.fields(obj, {'rules': (list, None, None), 'files': (list, None, None)}, where)
    b['rules'], b['files'] = b['rules'] or [], b['files'] or []
    if len(b['rules']) > 10 or not all(isinstance(x, str) and 0 < len(x.encode()) <= 300 and x.isprintable()
                                       for x in b['rules']):
        raise MachineFileError(f'{where}.rules: must be at most 10 paths or links, one line of 300 bytes each')
    if len(b['files']) > 10:
        raise MachineFileError(f'{where}.files: at most 10')
    b['files'] = [machine_file.fields(f, {
        'path': (str, REQ, _path),
        'title': (str, REQ, lambda v: None if v.strip() and len(v) <= 100 and v.isprintable() else
                  'must be one line of 1 to 100 characters'),
        'maxAgeHours': (int, 24, _seconds(1, 8760)),
        'include': (int, 0, _seconds(0, 12000)),
    }, f'{where}.files[{i}]') for i, f in enumerate(b['files'])]
    return b


def _name_from_path(path):
    base = re.sub(r'[^a-z0-9._-]+', '-', os.path.basename(path).lower()).strip('-.') or 'check'
    return base[:64]


def project(obj, where):
    p = machine_file.fields(obj, {
        'name': (str, REQ, _name),
        'repo': (str, '', _repo),
        'reportRepo': (str, '', _repo),
        'reportLabels': (list, None, None),
        'root': (str, '', _path_or_empty),
        'pull': (bool, False, None),
        'schedule': (str, '', _time_or_empty),
        'quietHours': (str, '', _quiet),
        'timeZone': (str, '', _zone),
        'model': (dict, None, None),
        'checks': (list, None, None),
        'checksFile': (str, '', _repo_path_or_empty),
        'thread': (str, '', _thread_or_empty),  # unused since fork #2167; kept so old files load
        'repair': (dict, None, None),
        'brief': (dict, None, None),
    }, where)
    p['repair'] = machine_file.fields(p['repair'] or {}, {
        'overdueDays': (int, 14, _seconds(1, 365)),
        'holdHours': (int, 6, _seconds(1, 72)),
    }, f'{where}.repair')
    p['brief'] = brief(p['brief'] or {}, f'{where}.brief')
    if p['pull'] and not p['root']:
        raise MachineFileError(f'{where}.pull: needs "root" (the git checkout to bring up to date)')
    p['model'] = model(p['model'], f'{where}.model') if p['model'] is not None else None
    labels = [] if p['reportLabels'] is None else p['reportLabels']
    if not all(isinstance(x, str) and x.strip() == x and x and len(x) <= 50 and ',' not in x for x in labels) \
            or len({x.lower() for x in labels}) != len(labels):
        raise MachineFileError(f'{where}.reportLabels: must be a list of different label names (1-50 characters, '
                               'no comma, no blanks around)')
    p['reportLabels'] = labels
    if p['checksFile'] and not p['repo']:
        raise MachineFileError(f'{where}.checksFile: needs "repo" (the repository it is read from)')
    if p['checksFile'] and p['checks'] is not None:
        raise MachineFileError(f'{where}: give "checks" or "checksFile", not both (the file in the repository is '
                               'the one list; a copy here would go stale)')
    if not p['checksFile'] and p['checks'] is None:
        raise MachineFileError(f'{where}: "checks" is missing (or name the project\'s file with "checksFile")')
    p['checks'] = checks(p['checks'] or [], f'{where}.checks')
    return p


def checks(items, where):
    """A checked list of checks (the machine file's, or a project's checksFile). Raises MachineFileError."""
    if not isinstance(items, list):
        raise MachineFileError(f'{where}: must be a list')
    out = [check(c, f'{where}[{i}]') for i, c in enumerate(items)]
    ids = [c['id'] for c in out]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        raise MachineFileError(f'{where}: the id {twice[0]!r} is given twice (set "id" on one of them)')
    return out


def file_checks(project, text, extra):
    """The checks of a project's checksFile (its text): a JSON object with "checks" (a gardener project entry kept
    in the repository, as review-tiers' tiersFile may be), checked like the machine file's; then extra (what the
    machine adds: the units backstop) unless the file has a check of that name. Raises MachineFileError."""
    where = f'{project["repo"]}:{project["checksFile"]}'
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise MachineFileError(f'{where}: not JSON ({type(e).__name__})') from None
    if not isinstance(obj, dict) or 'checks' not in obj:
        raise MachineFileError(f'{where}: no "checks" in it')
    got = checks(obj['checks'], f'{where}: checks')
    names = {c['name'] for c in got} | {c['id'] for c in got}
    return got + [c for c in extra if c['name'] not in names and c['id'] not in names]


def parse(section, where):
    """The checked section with defaults filled in. Raises MachineFileError."""
    s = machine_file.fields(section, {
        'stateDir': (str, '~/.local/state/gardener', _path),
        'gh': (str, 'gh', _command),
        'projects': (list, REQ, None),
        'unitsCheck': (bool, True, None),
        't3': (dict, None, None),
    }, where)
    s['t3'] = s['t3'] if s['t3'] is None else machine_file.fields(s['t3'], {
        'serverUrl': (str, t3_api.DEFAULT_URL, lambda v: None if re.match(r'^https?://[^\s/]+/?$', v) else
                      'must be an http:// or https:// origin'),
        'tokenFile': (str, REQ, lambda v: _path(v[len('file:'):]) if v.startswith('file:') else
                      'must be "file:PATH", the file that holds the T3 session token'),
    }, f'{where}.t3')
    s['projects'] = [project(p, f'{where}.projects[{i}]') for i, p in enumerate(s['projects'])]
    if s['unitsCheck'] and s['projects'] and not any(c['name'] == 'units' for p in s['projects']
                                                      for c in p['checks']):
        # the daily backstop for failed systemd units is on by default: once per machine, in the first project
        first = s['projects'][0]
        ids = {c['id'] for c in first['checks']}
        first['checks'].append(check({'name': 'units', 'id': 'units' if 'units' not in ids else 'systemd-units'},
                                     f'{where}.unitsCheck'))
    names = [p['name'] for p in s['projects']]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise MachineFileError(f'{where}.projects: the name {twice[0]!r} is given twice')
    return s


def load():
    """The machine file's gardener section, checked. Raises MachineFileError (a missing file or section too)."""
    path = MACHINE_PATH or machine_file.default_path()
    section = machine_file.read_section(KIT, path=path, owner_uid=OWNER_UID)
    return parse(section, f'{path}: {KIT}')


def expand(path, home=None):
    """A configured path for the user who runs the gardener ("~/" is that user's home)."""
    if path.startswith('~/'):
        return os.path.join(home or os.path.expanduser('~'), path[2:])
    return path
