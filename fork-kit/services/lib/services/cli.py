"""fork-services: a project's always-on services, declared by the owner in /etc/fork-kit/services/<project>.json,
run as systemd units that restart on failure, log to the journal and report each crash through unit-watch
(fork-kit/services/README.md).

  fork-services install [PROJECT ...]      as root: write the units of the declared services (all projects when
                                           none is named); starts and restarts nothing
  fork-services uninstall PROJECT [NAME]   as root: stop, disable and remove the kit's units of a project (or one)
  fork-services start|stop|restart PROJECT NAME
                                           start: enable --now (it comes back after a reboot); stop: disable --now
                                           (it stays stopped); restart
  fork-services status PROJECT NAME        one service, its health checked now
  fork-services list [--json]              every declared service and every unit of the kit, health checked now
  fork-services logs PROJECT NAME [-n N]   its last N journal lines (50)
  fork-services hook SCOPE PROJECT NAME    what the unit's ExecStopPost= runs: a stop that was no success (a crash,
                                           a failed health check at start) is sent through `unit-watch note`

Exit codes: 0 done; 1 refused or a step failed (said why); 2 bad arguments or settings."""
import fcntl, json, os, pwd, socket, subprocess, sys

import machine_file
from . import decl, units

KIT = 'services'
SCHEMA = 'fork-services/1'
MACHINE_FILE = None     # tests only: read this file instead of the fixed path
MACHINE_OWNER = 0       # tests only: the uid that must own it (root)
ROOT_UID = 0            # tests only: who counts as root
LOCK = '/run/lock/fork-services.lock'
SYSTEMD_TIMEOUT = 60
PROPS = ('LoadState', 'ActiveState', 'SubState', 'UnitFileState', 'NRestarts', 'ActiveEnterTimestamp',
         'NeedDaemonReload')
STATES = {'active': 'running', 'activating': 'starting', 'deactivating': 'stopping', 'reloading': 'running',
          'inactive': 'stopped', 'failed': 'failed'}


def _abs(v):
    return None if os.path.isabs(v) else 'must be an absolute path'


SPEC = {
    'notifyUser': (str, '', lambda v: None if not v or decl.USER.match(v) else 'must be a login name'),
    'machineName': (str, '', lambda v: None if len(v) <= 64 and '\n' not in v else 'must be one short line'),
    'systemctl': (str, '/usr/bin/systemctl', _abs),
    'journalctl': (str, '/usr/bin/journalctl', _abs),
    'unitWatch': (str, '/usr/local/bin/unit-watch', _abs),
}


class Failed(Exception):
    pass


def settings():
    path = MACHINE_FILE or machine_file.default_path()
    section = machine_file.read_section(KIT, MACHINE_FILE, MACHINE_OWNER, optional=True)
    cfg = machine_file.fields(section or {}, SPEC, f'{path}: {KIT}')
    cfg['machineName'] = cfg['machineName'] or socket.gethostname()
    return cfg


def say(msg):
    print(f'fork-services: {msg}', flush=True)


def run(argv, timeout=SYSTEMD_TIMEOUT, **kw):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(argv, 124, '', str(e))


def manager(scope, user):
    """The systemctl options that reach the unit's manager from this caller; Failed when it cannot."""
    if scope == 'system':
        return []
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        raise Failed(f'user {user!r} does not exist') from None
    if os.geteuid() == uid:
        return ['--user']
    if os.geteuid() == ROOT_UID:
        return ['--user', f'--machine={user}@']
    raise Failed(f'a user unit of {user}: run this as {user} or root')


def systemctl(cfg, scope, user, *args):
    r = run([cfg['systemctl'], *manager(scope, user), '--no-pager', *args])
    if r.returncode != 0:
        raise Failed(f'systemctl {" ".join(args)} exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}')
    return r.stdout


def show(cfg, scope, user, unit):
    out = systemctl(cfg, scope, user, 'show', '--property=' + ','.join(PROPS), '--', unit)
    return dict(line.split('=', 1) for line in out.splitlines() if '=' in line)


def health(svc):
    """('ok' | 'failing', detail) from the declared check run now, as this caller."""
    command = svc.health['command']
    r = run([decl.PREFIX + command[0], *command[1:]], timeout=svc.health['timeoutSeconds'])
    if r.returncode == 0:
        return 'ok', ''
    return 'failing', f'exit {r.returncode}: {(r.stderr or r.stdout).strip()[-200:]}'


# --- what is declared and what is there -------------------------------------------------------------------------

def inventory(only=None):
    """(declared {key: Service}, problems [text], unreadable {project}) of every declaration, or of `only`."""
    declared, problems, unreadable = {}, [], set()
    for project in (only or decl.projects()):
        try:
            for svc in decl.load(project):
                declared[svc.key] = svc
        except decl.DeclError as e:
            problems.append(str(e))
            unreadable.add(project)
    return declared, problems, unreadable


def entry(cfg, key, svc, unit_info, unreadable):
    scope, project, name = key
    path = units.path_of(scope, project, name)
    user = svc.user if svc else unit_info['user']
    e = {'project': project, 'name': name, 'unit': units.unit_name(project, name), 'scope': scope, 'user': user,
         'declared': None if project in unreadable else svc is not None, 'installed': unit_info is not None,
         'upToDate': None, 'state': 'not-installed', 'activeState': None, 'subState': None, 'enabled': None,
         'restarts': None, 'since': None, 'health': 'none', 'healthDetail': '', 'problem': None}
    if svc and os.path.lexists(decl.PREFIX + path) and not units.ours(path):
        e['problem'] = f'{path} is there and was not written by this kit: left alone, never overwritten'
        return e
    if svc and unit_info:
        e['upToDate'] = units.read(path) == units.render(svc)
    if not svc and project not in unreadable:
        e['problem'] = f'left over: no longer declared; `fork-services uninstall {project} {name}` removes it'
    if not unit_info:
        return e
    try:
        p = show(cfg, scope, user, e['unit'])
    except Failed as ex:
        e.update(state='unknown', problem=e['problem'] or str(ex))
        return e
    restarts = p.get('NRestarts', '')
    e.update(activeState=p.get('ActiveState'), subState=p.get('SubState'),
             enabled=p.get('UnitFileState') in ('enabled', 'enabled-runtime'),
             restarts=int(restarts) if restarts.isdigit() else None, since=p.get('ActiveEnterTimestamp') or None,
             state=STATES.get(p.get('ActiveState'), 'unknown'))
    if svc and svc.health:
        if e['state'] == 'running':
            e['health'], e['healthDetail'] = health(svc)
        else:
            e['health'] = 'not-checked'
    return e


def entries(cfg, only=None, name=None):
    declared, problems, unreadable = inventory(only)
    there = units.installed()
    keys = sorted(set(declared) | {k for k in there if not only or k[1] in only})
    keys = [k for k in keys if name is None or k[2] == name]
    return [entry(cfg, k, declared.get(k), there.get(k), unreadable) for k in keys], problems


# --- the verbs ----------------------------------------------------------------------------------------------------

def need_root():
    if os.geteuid() != ROOT_UID:
        raise Failed('run this as root (it writes or removes systemd units)')


def lock():
    real = decl.PREFIX + LOCK
    os.makedirs(os.path.dirname(real), mode=0o755, exist_ok=True)
    fd = os.open(real, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise Failed('another fork-services install or uninstall is running: run again when it is done') from None
    return fd


def install(cfg, projects):
    need_root()
    fd, code = lock(), 0
    try:
        for project in projects or decl.projects():
            try:
                install_one(cfg, project)
            except (decl.DeclError, Failed) as e:
                say(f'{project}: {e}')
                code = 1
        declared, _, unreadable = inventory()
        for key, info in sorted(units.installed().items()):
            if key not in declared and key[1] not in unreadable:
                say(f'left over: {info["path"]} is no longer declared: `fork-services uninstall {key[1]} {key[2]}` '
                    'stops and removes it')
    finally:
        os.close(fd)
    return code


def install_one(cfg, project):
    """All of one project's units, or none: everything is checked before the first one is written."""
    svcs = decl.load(project)
    problems = [p for s in svcs for p in decl.install_problems(s, cfg['notifyUser'])]
    for s in svcs:
        path = units.path_of(s.scope, s.project, s.name)
        if os.path.lexists(decl.PREFIX + path) and not units.ours(path):
            problems.append(f'{path} is there and was not written by this kit: never overwritten (remove or rename '
                            'it by hand, or name the service differently)')
    if problems:
        raise Failed('nothing written: ' + '; '.join(problems))
    reload = {}
    for s in svcs:
        path = units.path_of(s.scope, s.project, s.name)
        if units.write(path, units.render(s)):
            say(f'wrote {path}')
            reload[(s.scope, s.user)] = reload.get((s.scope, s.user), []) + [s]
    for s in svcs:      # written by a run stopped before its reload, or edited since: systemd still has the old one
        if s not in reload.get((s.scope, s.user), []):
            try:
                p = show(cfg, s.scope, s.user, units.unit_name(s.project, s.name))
                stale = p.get('NeedDaemonReload') == 'yes' or p.get('LoadState') != 'loaded'
            except Failed:
                stale = True            # unknown: the reload below says why it cannot reach that manager
            if stale:
                reload[(s.scope, s.user)] = reload.get((s.scope, s.user), []) + [s]
    for (scope, user), changed in sorted(reload.items()):
        systemctl(cfg, scope, user, 'daemon-reload')
        say(f'reloaded the {scope} manager' + (f' of {user}' if scope == 'user' else ''))
        for s in changed:
            p = show(cfg, scope, user, units.unit_name(s.project, s.name))
            if p.get('ActiveState') in ('active', 'activating'):
                say(f'{s.project}/{s.name} runs the old unit: `fork-services restart {s.project} {s.name}` to use '
                    'the new one')
    for s in svcs:
        say(f'{s.project}/{s.name}: installed ({s.scope} unit {units.unit_name(s.project, s.name)})')


def uninstall(cfg, project, name):
    need_root()
    decl.path_of(project)
    fd, code = lock(), 0
    try:
        mine = {k: v for k, v in units.installed().items() if k[1] == project and name in (None, k[2])}
        if not mine:
            say(f'{project}' + (f'/{name}' if name else '') + ': no unit of this kit to remove')
        reload = set()
        for (scope, p, n), info in sorted(mine.items()):
            try:
                systemctl(cfg, scope, info['user'], 'disable', '--now', '--', units.unit_name(p, n))
            except Failed as e:
                say(f'{info["path"]} kept: it could not be stopped ({e})')
                code = 1
                continue
            os.unlink(decl.PREFIX + info['path'])
            say(f'stopped, disabled and removed {info["path"]}')
            reload.add((scope, info['user']))
        for scope, user in sorted(reload):
            try:
                systemctl(cfg, scope, user, 'daemon-reload')
            except Failed as e:
                say(f'{e}: that manager forgets the removed unit at its next reload')
    finally:
        os.close(fd)
    return code


def control(cfg, verb, project, name):
    declared, problems, unreadable = inventory([project])
    there = units.installed()
    key = next((k for k in list(declared) + list(there) if k[1:] == (project, name)), None)
    if key is None:
        raise Failed(f'{project}/{name}: neither declared nor installed' + (f' ({problems[0]})' if problems else ''))
    if key not in there:
        raise Failed(f'{project}/{name}: not installed: run `fork-services install {project}` as root first')
    svc, user = declared.get(key), there[key]['user']
    if verb == 'start' and svc is None:
        raise Failed(f'{project}/{name}: not started: ' + (problems[0] if project in unreadable else
                                                            'no longer declared (uninstall removes it)'))
    args = {'start': ('enable', '--now'), 'stop': ('disable', '--now'), 'restart': ('restart',)}[verb]
    systemctl(cfg, key[0], user, *args, '--', units.unit_name(project, name))
    say(f'{project}/{name}: {verb} done')
    return 0


def logs(cfg, project, name, n):
    there = units.installed()
    key = next((k for k in there if k[1:] == (project, name)), None)
    if key is None:
        raise Failed(f'{project}/{name}: no unit of this kit')
    unit = units.unit_name(project, name)
    match = ['-u', unit] if key[0] == 'system' else [f'--user-unit={unit}']
    r = run([cfg['journalctl'], *match, '-n', str(n), '--no-pager', '-o', 'short-iso'])
    sys.stdout.write(r.stdout)
    if r.returncode != 0:
        raise Failed(f'journalctl exited {r.returncode}: {r.stderr.strip()[-300:]}')
    return 0


def text_of(e):
    line = f'{e["project"]}/{e["name"]} ({e["scope"]}, {e["user"]}): {e["state"]}'
    if e['health'] not in ('none',):
        line += f', health {e["health"]}' + (f' ({e["healthDetail"]})' if e['healthDetail'] else '')
    if e['restarts']:
        line += f', {e["restarts"]} restarts'
    if e['upToDate'] is False:
        line += ', unit differs from the declaration (install writes it)'
    return line + (f'; {e["problem"]}' if e['problem'] else '')


def listing(cfg, as_json, only=None, name=None):
    items, problems = entries(cfg, only, name)
    if as_json:
        print(json.dumps({'schema': SCHEMA, 'machine': cfg['machineName'], 'services': items, 'problems': problems},
                         indent=2, sort_keys=True))
        return 0
    for e in items:
        print(text_of(e))
    for p in problems:
        print(f'problem: {p}')
    if not items and not problems:
        print(f'no services declared ({decl.ETC}/<project>.json) and no unit of this kit')
    return 0


def hook(cfg, scope, project, name, env):
    """ExecStopPost=: systemd sets SERVICE_RESULT, EXIT_CODE and EXIT_STATUS. A stop that was a success (asked for,
    or the program ended well) sends nothing; any other is one message: this run of the unit stopped, and systemd
    starts it again. Always 0: a report that cannot go out is in the journal and unit-watch's outbox."""
    result = env.get('SERVICE_RESULT', '')
    if result in ('', 'success'):
        return 0
    unit = units.unit_name(project, name)
    how = ' '.join(x for x in (env.get('EXIT_CODE', ''), env.get('EXIT_STATUS', '')) if x)
    text = (f'[services] {cfg["machineName"]}: {project}/{name} ({scope} unit {unit}) stopped: {result}'
            + (f' ({how})' if how else '') + '. systemd starts it again (Restart=on-failure) unless it hits its start '
            'limit; then unit-watch reports it failed. Find out why: '
            f'`fork-services logs {project} {name}`, `fork-services status {project} {name}`.')
    say(text)
    kw = {}
    if scope == 'system':
        if not cfg['notifyUser']:
            say('no "services".notifyUser in the machine file: this crash is in the journal only')
            return 0
        pw = pwd.getpwnam(cfg['notifyUser'])
        kw['env'] = {'HOME': pw.pw_dir, 'USER': pw.pw_name, 'LOGNAME': pw.pw_name, 'PATH': '/usr/bin:/bin',
                     'XDG_RUNTIME_DIR': f'/run/user/{pw.pw_uid}'}
        if os.geteuid() != pw.pw_uid:
            kw.update(user=pw.pw_uid, group=pw.pw_gid, extra_groups=os.getgrouplist(pw.pw_name, pw.pw_gid))
    r = run([cfg['unitWatch'], 'note', text], **kw)
    if r.returncode != 0:
        say(f'unit-watch note exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}')
    return 0


def main(argv, env=None):
    a = list(argv)
    usage = __doc__
    try:
        if not a or a[0] in ('-h', '--help'):
            print(usage, file=sys.stdout if a else sys.stderr)
            return 0 if a else 2
        cmd, rest = a[0], a[1:]
        if cmd == 'install' and all(decl.NAME.match(p) for p in rest):
            return install(settings(), rest)
        if cmd == 'uninstall' and len(rest) in (1, 2):
            return uninstall(settings(), rest[0], rest[1] if len(rest) == 2 else None)
        if cmd in ('start', 'stop', 'restart') and len(rest) == 2:
            return control(settings(), cmd, *rest)
        if cmd == 'status' and len(rest) == 2:
            return listing(settings(), False, [rest[0]], rest[1])
        if cmd == 'list' and rest in ([], ['--json']):
            return listing(settings(), bool(rest))
        if cmd == 'logs' and len(rest) in (2, 4) and (len(rest) == 2 or (rest[2] == '-n' and rest[3].isdigit())):
            return logs(settings(), rest[0], rest[1], min(int(rest[3]) if len(rest) == 4 else 50, 10000))
        if cmd == 'hook' and len(rest) == 3 and rest[0] in decl.SCOPES:
            return hook(settings(), *rest, os.environ if env is None else env)
        print(usage, file=sys.stderr)
        return 2
    except machine_file.MachineFileError as e:
        say(str(e))
        return 2
    except (decl.DeclError, Failed, OSError) as e:
        say(str(e))
        return 1
