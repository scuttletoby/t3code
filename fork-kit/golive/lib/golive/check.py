"""The command line (`check`, `settle`, `copy`, `rehearse`; coldcopy.py and rehearse.py have the last two) and
`t3-golive check`: may this T3 home move to the target build now?

check is read only: it never stops, starts or writes to a T3 home, only probes file metadata and reflink support
(the target build reads the database in its read-only report) and never runs a `t3` from PATH. It writes only the kit's own lock file.
Exit 0: ready (the plan is printed), or nothing to do (the live server already runs the target; no database and
nothing ever ran here as a service), and only when no check failed. Exit 1: refused, with every reason.
Exit 2: the kit cannot run here (no config, no adapter for this OS).

settle records that the owner put the home right after a run that stopped half-way or ended with an error (or
moves a damaged journal aside), so changing runs may start again. It writes only the kit's own journal.
"""
import argparse, hashlib, json, os, sys

import machine_file
from golive import config as config_mod, handoff, journal, live, osadapter, strays

MB = 1024 * 1024


def _same_dir(unit_home, home):
    """The unit's home names this folder: an absolute path (a relative one would be read from the service's own
    folder, not ours) to the same folder, a link to it included."""
    try:
        return os.path.isabs(unit_home) and os.path.samefile(unit_home, home)
    except (OSError, TypeError):
        return False


def run_check(cfg, adapter, own_run=None, ssh_clients_ok=False):
    """(exit code, result dict).

    Alone it holds the kit's lock shared, so it never runs beside a changing run. A changing command that must
    pass the check first (the later `switch`) passes its own open journal.run() as own_run: the check then runs
    under that run's exclusive lock, with no gap between check and change, and does not count that run itself as
    unfinished. own_run must be a run that holds the lock on this stateDir right now (ValueError otherwise), so
    no one else gets past the lock this way. ssh_clients_ok: the owner accepts SSH clients on the T3 port
    (--ssh-clients-ok); a stray server is refused all the same (strays.py).
    """
    checks, info = [], []
    result = {'ok': False, 'home': cfg.home, 'target': cfg.target_version, 'checks': checks, 'info': info}

    def add(name, ok, detail):
        checks.append({'name': name, 'ok': ok, 'detail': detail})
        return ok

    if own_run is not None:
        try:
            same = os.path.samefile(own_run.state_dir, cfg.state_dir)
        except OSError:
            same = False
        if not (own_run.holds_lock and same):
            raise ValueError('own_run must be an open journal.run() on this stateDir')
        if own_run.in_step is not None:  # fork #186: a refused pre-check must not leave a run to settle
            raise ValueError(f'the check runs before the first step, not inside step "{own_run.in_step}"')
        return _checks(cfg, adapter, result, add, info, own_run.id, ssh_clients_ok)
    try:
        with journal.lock(cfg.state_dir, 'check', exclusive=False):
            return _checks(cfg, adapter, result, add, info, None, ssh_clients_ok)
    except journal.Busy as e:
        add('one run at a time', False, str(e))
        return 1, result


def _journal(cfg, add, info, own_id):
    try:
        runs, torn = journal.read(cfg.state_dir)
    except journal.Damaged as e:  # Newer included: "update the kit"
        return add('journal', False, str(e))
    if torn:
        info.append(torn)
    runs = [r for r in runs if r['id'] != own_id]
    last = runs[-1] if runs else None
    if last is not None and journal.needs_settling(last):
        return add('journal', False, f'{journal.describe(last)}; {journal.SETTLE_HINT}')
    if last is not None and last.get('scratch') and (last['end'] or {}).get('result') != 'ok':
        info.append(f'last run: {journal.describe(last)}; it changed only its own clone: nothing to settle')
    elif (last is not None and journal.only_throwaway(last) and (last['end'] or {}).get('result') != 'ok'
          and not last['settled']):
        info.append(f'last run: {journal.describe(last)}; ' + (
            'the next update does it again' if last['command'] == 'web-live' else 'it changed only its own pre-copy '
            'folder (no manifest, never used; status names it if it is still there)') + ': nothing to settle')
    elif last is not None and last['end'] is not None and last['end']['result'] != 'ok' and not last['settled']:
        info.append(f'last run: {last["command"]} ended {last["end"]["result"]} before its first step: '
                    f'{last["end"]["detail"]}')
    elif last is not None and last['end'] is None and not last['settled']:
        info.append(f'last run: {last["command"]} (pid {last["pid"]}) stopped before its first step; it changed '
                    'nothing')
    return add('journal', True, 'no run to settle')


def _checks(cfg, adapter, result, add, info, own_id, ssh_clients_ok=False):
    """Every check, in an order where a refusal always wins: "nothing to do" (exit 0) is answered only when no
    check has failed, and "already on the target" only from a live server started by the boot service."""
    from golive import webfiles  # it uses this module
    _journal(cfg, add, info, own_id)

    def all_ok():
        return all(c['ok'] for c in result['checks'])

    if not os.path.isdir(cfg.home):
        add('T3 home', False, f'{cfg.home} does not exist')
        return 1, result
    try:
        svc = adapter.service()
    except osadapter.AdapterError as e:
        add('boot service', False, f'the service manager did not answer: {e}')
        return 1, result
    db_bytes = live.database_bytes(cfg.home)
    found = live.traces(cfg.home)

    aside = live.database_aside(cfg.home)
    if db_bytes is None and not svc['loaded'] and not found and not aside:
        # Nothing ran here as a service: no database, no boot service, no runtime files, no markers.
        if not os.path.isdir(os.path.join(cfg.home, 'userdata')):
            add('T3 home', False, f'{cfg.home} holds no userdata folder: it is not a T3 home (is "home" right?)')
        elif all_ok():
            add('T3 home', True, 'no database, no boot service and no server')
            result.update(ok=True, nothing='no-database')
            info.append(f'no database in {cfg.home}: nothing to protect; use the normal installer')
            return 0, result
        return 1, result

    if not svc['loaded']:
        add('boot service', False, f'T3 is not run as a boot service here ({osadapter.UNIT} is not installed); '
                                   'the kit covers boot-service installs only')
    elif not _same_dir(svc['home'], cfg.home):
        add('boot service', False, f'{osadapter.UNIT} serves {svc["home"]!r}, not {cfg.home}')
    elif not (svc['active'] and svc['enabled']):
        add('boot service', False, f'{osadapter.UNIT} must be enabled and running '
                                   f'(active: {svc["active"]}, enabled: {svc["enabled"]})')
    else:
        add('boot service', True, f'{osadapter.UNIT} serves this home')

    holder = handoff.holder_seen(cfg.home, adapter.unit_active)
    if holder is not None:  # #530: a W1 or switch left the home held on purpose
        add('home holder', False, holder)

    server = None
    try:
        server = live.live_server(cfg.home, svc['mainPid'])
        result['live'] = server
        add('live server', True, f't3 {server["version"]}, pid {server["pid"]}, port {server["port"]}')
        ok, said = live.http_answers(server)  # as the switch's verify asks: it could never pass where this fails
        add('http', ok, said if ok else f'{said}; a switch could not verify T3 here and would go back')
        if web := webfiles.told(cfg.home, server):
            info.append(web)
    except live.NotLive as e:
        add('live server', False, str(e))
    clients_problem(cfg, server, ssh_clients_ok, add, info)

    try:
        active, pending = live.service_state(cfg.home)
        if pending:
            add('no update in flight', False, f'an update to {pending.get("targetVersion")} is pending')
        elif server is not None and active != server['version']:
            add('no update in flight', False, f'the service state says {active}, the server runs {server["version"]}')
        else:
            add('no update in flight', True, f'service state: {active}')
        if server is None and active == cfg.target_version:
            add('no half switch', False, f'the service state says {active} is active but no server of it runs: '
                                         'a switch stopped half-way or the new build does not start; '
                                         'start the service or go back first')
    except live.NotLive as e:
        add('no update in flight', False, str(e))
    marks = live.markers(cfg.home)
    add('no markers', not marks, ', '.join(marks) if marks else 'no restart, stop or restore marker')

    if db_bytes is None:
        has = ([f'{osadapter.UNIT} is installed'] if svc['loaded'] else []) + found + [f'found {a}' for a in aside]
        add('database', False, f'no {live.DATABASE} in {os.path.join(cfg.home, "userdata")}, yet this home has: '
                               f'{", ".join(has)}: a restore may have stopped half-way (database moved aside); do not install '
                                 'over it, put it back first')
        return 1, result

    if server is not None:
        no_move = cfg.names_no_move(server['version'])
        if no_move is not None:  # #2622: a note, not a refusal; the commands that move refuse it (moveNeedsTarget)
            result.update(target=server['version'], moveNeedsTarget=no_move)
            info.append(no_move)
            if all_ok():
                result.update(ok=True, nothing='already-on-target')
                return 0, result
            return 1, result
        order = live.compare_versions(cfg.target_version, server['version'])
        if order == 0:
            if all_ok():
                result.update(ok=True, nothing='already-on-target')
                info.append(f'the live T3 already runs {cfg.target_version}: nothing to do')
                return 0, result
            info.append(f'the live T3 already runs {cfg.target_version}')
            return 1, result
        add('target is newer', order > 0, f'{server["version"]} -> {cfg.target_version}')

    binary = sha = None
    try:
        binary, sha = live.staged_build(cfg.stage_dir, cfg.target_version)
        add('target staged', True, f'{binary} matches the release checksums')
    except live.NotLive as e:
        add('target staged', False, str(e))

    _disk(cfg, db_bytes, add, server and server['version'], sha)

    if binary is not None:
        # Fork #180: the report reads the home only beside a T3 every check above found running steadily. A reader
        # while T3 stops keeps SQLite from tidying its WAL at the stop (nothing is lost, but the WAL with its
        # frames and -shm stay, and a copy takes the WAL without its -shm).
        unsteady = [c['name'] for c in result['checks'] if not c['ok'] and c['name'] in STEADY]
        if server is None or unsteady:
            add('report', False, f'not run: T3 is not running steadily here ({", ".join(unsteady)} failed); the '
                                 'report never reads the home while T3 may be stopping')
        else:
            try:
                report = live.fork_report(binary, cfg.home)
                _report(cfg, report, result, add)
            except live.NotLive as e:
                add('report', False, str(e))
            changed = server_changed(cfg, adapter, server)
            if changed is not None:
                add('T3 steady during the report', False, f'{changed}: T3 stopped, restarted or began an update '
                                                          'while the report read its home, so its answer is not '
                                                          'used; run check again once T3 runs steadily')
                for key in REPORT_ANSWERS:  # not used, so not handed on either (--json, and any caller)
                    result.pop(key, None)

    ok = all_ok()
    result['ok'] = ok
    if ok:
        result['plan'] = _plan(cfg, server['version'], db_bytes, result.get('counts'))
    return (0 if ok else 1), result


def clients_problem(cfg, server, ssh_clients_ok, add, info=None):
    """The checks for what may start a server of its own on this home while T3 is stopped (strays.py): a stray
    server now (always refused), and SSH sessions with connections to the T3 port (refused unless ssh_clients_ok).
    Returns the first refusal, or None."""
    found = strays.find(cfg.home)
    if found:
        add('no stray server', False, strays.problem(found))
    else:
        add('no stray server', True, f'no T3 server outside {osadapter.UNIT} serves this home')
    clients = strays.ssh_clients(server['port']) if server is not None else None
    if clients is not None and ssh_clients_ok:
        if info is not None:
            info.append(f'--ssh-clients-ok: {strays.ssh_problem(clients, server["port"]).split(": most likely")[0]}')
    elif clients is not None:
        add('desktop SSH clients', False, strays.ssh_problem(clients, server['port']))
    if found:
        return strays.problem(found)
    return strays.ssh_problem(clients, server['port']) if clients is not None and not ssh_clients_ok else None


STEADY = ('boot service', 'live server', 'no stray server', 'no update in flight', 'no half switch', 'no markers')
# What _report takes from the report into the result.
REPORT_ANSWERS = ('counts', 'pendingMigrations', 'providers', 'features')


def server_changed(cfg, adapter, server):
    """Why the live server is not the one the checks passed (None when it still is): the service is no longer
    active (stopping included), its server or version changed, an update is pending or a marker appeared. The
    auto-updater keeps the copy's quiet contract, so it may restart T3 on a newer build (and migrate its database)
    while a copy waits, and anyone may stop T3 while the report reads."""
    try:
        svc = adapter.service()
        now = live.live_server(cfg.home, svc['mainPid']) if svc['active'] else None
        active, pending = live.service_state(cfg.home)
    except (live.NotLive, osadapter.AdapterError) as e:
        return f'the live server cannot be read again: {e}'
    if now is None:
        return f'{osadapter.UNIT} is not active any more'
    if (now['pid'], now['version']) != (server['pid'], server['version']):
        return (f'the live server changed (t3 {server["version"]} pid {server["pid"]} -> t3 {now["version"]} pid '
                f'{now["pid"]})')
    if active != server['version']:
        return f'the service state now names t3 {active}, not the live {server["version"]}'
    if pending:
        return f'an update to {pending.get("targetVersion")} is pending'
    found = live.markers(cfg.home)
    return f'markers appeared: {", ".join(found)}' if found else None


def _disk(cfg, db_bytes, add, live_version, target_sha):
    from golive import coldcopy, space  # they use this module
    backup_parent = cfg.backup_dir
    while not os.path.isdir(backup_parent) and os.path.dirname(backup_parent) != backup_parent:
        backup_parent = os.path.dirname(backup_parent)
    # Nested subvolumes have different st_dev values but draw on the same free space.
    data = coldcopy._existing(os.path.join(cfg.home, 'userdata'))
    home_fs, backup_fs = coldcopy._device(data), coldcopy._device(backup_parent)

    def free(path):
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize

    if home_fs == backup_fs:
        try:
            floor, floor_why = coldcopy.floor_bytes(cfg, data)
        except journal.Refused as e:
            add('free disk', False, str(e))
            return
        reflink = coldcopy.restores_by_reflink(data, backup_parent)
        if reflink:
            writes, why = space.for_check(cfg, live_version, target_sha, db_bytes)  # as rehearse and switch count
            need, have = writes + coldcopy.reflink_overhead(db_bytes) + floor, free(data)
            add('free disk', have >= need,
                f'{have // MB} MB free, need {need // MB} MB (reflink copy + {why} + {floor_why})')
        else:
            need, have = 2 * db_bytes + floor, free(data)
            add('free disk', have >= need, f'{have // MB} MB free, need {need // MB} MB (2 x database + {floor_why})')
    else:
        for label, path in (('free disk (home)', data), ('free disk (backups)', backup_parent)):
            try:
                floor, floor_why = coldcopy.floor_bytes(cfg, path)
            except journal.Refused as e:
                add(label, False, str(e))
                continue
            need, have = db_bytes + floor, free(path)
            add(label, have >= need, f'{have // MB} MB free, need {need // MB} MB (database + {floor_why})')


def _report(cfg, report, result, add):
    version = report.get('version')
    add('report: target build', version == cfg.target_version, f'the staged build says it is {version}')
    fork = report.get('fork') if isinstance(report.get('fork'), dict) else {}
    state, said = features_answer(cfg, fork, result['live'])
    if state is not None:  # the switch keeps them as they are: its re-read, `before` and verify require this
        result['features'] = state
    add('fork features', state is not None, said)
    problems = report.get('problems') if isinstance(report.get('problems'), list) else []
    named = '; '.join(f'{p.get("code")}: {p.get("message")}' for p in problems if isinstance(p, dict))
    readable = report.get('ok') is True
    add('report: home readable', readable,
        'database and settings read cleanly' if readable else named or 'the report says it is not ok')
    automatic, button, note = update_path(cfg, report)  # the target's report: the live build may not know the
    if automatic is not None:                            # setting yet, so only automatic updates refuse here
        add('updates through the kit', False, automatic)
    result['info'] += [said for said in (button, note) if said is not None]
    db = report.get('database') if isinstance(report.get('database'), dict) else {}
    result['counts'] = db.get('counts')
    result['pendingMigrations'] = db.get('pendingMigrations')
    result['providers'] = providers_sum(report)  # switch's verify: the same after as before


UPDATE_COMMAND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), 'bin',
                              't3-golive-update')


def stable_update_command(real=None):
    """Prefer `<libexec>/current/bin/t3-golive-update` when it resolves to this kit's `UPDATE_COMMAND`, so
    `settings.json` stays valid across kit updates; fall back to `UPDATE_COMMAND` (e.g. a repo checkout)."""
    target = UPDATE_COMMAND if real is None else real
    kit_dir = os.path.dirname(os.path.dirname(target))
    versions_dir = os.path.dirname(kit_dir)
    if os.path.basename(versions_dir) == 'versions':
        candidate = os.path.join(os.path.dirname(versions_dir), 'current', 'bin', 't3-golive-update')
        try:
            if os.path.realpath(candidate) == os.path.realpath(target):
                return candidate
        except OSError:
            pass
    return target


def update_path(cfg, report):
    """Who installs this home's updates (#1656), from a fork build's report on the home and the home's settings.json:
    (automatic, button, note), each None or a sentence. T3 hands an in-app update (the button, a client's request,
    automatic updates) to the fork setting updateCommand when it is set; on a golive-managed home that must be this
    kit's bin/t3-golive-update, so every update is a switch. When it is not: `automatic` while automatic updates are
    on; else `button` when the build knows updateCommand (its report has fork.settings.updateCommandSet), or `note`
    when it does not (older than the setting): its button cannot be routed yet."""
    fork = report.get('fork') if isinstance(report.get('fork'), dict) else {}
    said = fork.get('settings') if isinstance(fork.get('settings'), dict) else {}
    features = fork.get('features') if isinstance(fork.get('features'), dict) else {}
    automatic = said.get('automaticUpdates') is True or features.get('automaticUpdates') == 'on'
    try:
        with open(os.path.join(cfg.home, 'userdata', 'settings.json'), encoding='utf-8') as f:
            named = json.load(f).get('updateCommand')
    except (OSError, ValueError, AttributeError):
        named = None
    if isinstance(named, str) and named.strip() and os.path.realpath(named.strip()) == UPDATE_COMMAND:
        return None, None, None
    now = f'updateCommand is {json.dumps(named.strip()) if isinstance(named, str) and named.strip() else "not set"}'
    set_it = f'set updateCommand (Settings, Updates, Advanced) to {stable_update_command()}'
    if automatic:
        return (f'automatic updates are on and {now}: T3 would install updates past the kit (no copy, rehearsal or '
                f'way back); {set_it}, or switch automatic updates off'), None, None
    if 'updateCommandSet' in said:
        return None, f'{now}: the Update button installs past the kit (no copy, rehearsal or way back); {set_it}', None
    return None, None, ('this build has no updateCommand setting: its Update button installs past the kit until a '
                        'build that has it runs here (then set it to the kit\'s bin/t3-golive-update)')


def features_answer(cfg, target_fork, server):
    """(the fork features the switch keeps, what check says) or (None, why it refuses), from the staged target
    build's report `target_fork` on the live home and, when the live build `server` is a fork build, its own report
    (run beside the running T3, like the target's): a switch keeps the features as they are only when both builds
    read the same values in the same places. A target that reads more (a new feature on by default, a key or a
    policy default the old build read otherwise, `usagePacingGate` advise -> enforce) refuses before anything
    stops. A feature only one of them knows, and reads off, is no difference (#1757: no setting makes the old build
    report a new name). A live build that gives no report of its own (an older report version) passes only with all off."""
    state, version = live.features_state(target_fork), server['version']
    if state is None:
        return None, 'the report has no fork.featuresOn list and fork.features map'
    if not live.fork_build(version):
        if state['on']:
            return None, (f'switched on in settings while the live build {version} is not a fork build: the first '
                          f'switch starts with all off ({live.features_on(target_fork)})')
        return state, 'all off'
    try:
        own = live.fork_report(server['binary'], cfg.home)
        was, why = live.features_state(own.get('fork')), 'it has no fork.featuresOn list and fork.features map'
    except live.NotLive as e:
        was, why = None, str(e)
    if was is None:
        if state['on']:
            return None, (f'the live build {version} gives no report of its own fork features ({why}), so the kit '
                          'cannot tell whether the target keeps them as they are, and the target reads some on '
                          f'({live.features_on(target_fork)}): switch them off first, as for a first switch')
        return state, f'all off (the live build {version} gives no report of its own: {why})'
    skip = live.features_off_in_one(was, state)
    known = [{**s, 'values': {k: v for k, v in s['values'].items() if k not in skip}} for s in (was, state)]
    differ = live.features_differ(*known, f'in the live {version}', 'in the target')
    if differ:
        return None, (f'the target build reads other fork features than the live build: {differ}; the switch would '
                      'go live with them changed: set them in settings so both builds read the same, or switch '
                      'them off')
    only = f'; off, and known to one of the two builds only: {", ".join(skip)}' if skip else ''
    if state['on']:
        return state, f'on, kept as they are (the live build reads the same): {live.features_on(target_fork)}{only}'
    return state, f'all off (the live build reads the same){only}'


def providers_sum(report):
    """SHA256 of the report's provider instances (only the sum: the journal and --json never hold settings)."""
    settings = report.get('settings') if isinstance(report.get('settings'), dict) else {}
    text = json.dumps(settings.get('providerInstances'), sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode()).hexdigest()


def _plan(cfg, live_version, db_bytes, counts):
    return [
        f'stop {osadapter.UNIT} at a quiet point (later command)',
        f'cold copy of the database ({db_bytes // MB} MB) and small files to a new folder in {cfg.backup_dir}',
        f'update {live_version} -> {cfg.target_version} with the staged build, then verify'
        + (f' (the report counts {counts.get("threads")} threads (sub-agent and archived ones included, all '
           f'projects), {counts.get("projects")} projects; verify compares report with report, never with t3 thread '
           'list)' if isinstance(counts, dict) else ''),
        'expected downtime: unknown until a rehearsal of this target has run',
    ]


def _print(code, result, out):
    for c in result['checks']:
        print(f'{"ok  " if c["ok"] else "FAIL"}  {c["name"]}: {c["detail"]}', file=out)
    for line in result['info']:
        print(f'note  {line}', file=out)
    if result.get('plan'):
        print('Ready. Plan:', file=out)
        for n, step in enumerate(result['plan'], 1):
            print(f'  {n}. {step}', file=out)
    elif code == 1:
        print('Refused: nothing was changed.', file=out)


def _settle(cfg, reason, out, err):
    stopped = []  # the owner says the home is right: a holder a W1 or switch left (#530) has nothing to keep
    forward, why_not = None, []
    try:
        adapter = osadapter.for_this_os()
    except osadapter.Unsupported as e:
        why_not.append(f'the service cannot be read here: {e}')
    else:
        from golive import back  # it uses this module

        def forward(run):
            version, why = back.went_forward(cfg, adapter, run)
            if version is None and why:
                why_not.append(why)
            return version
    try:
        what, value = journal.settle(cfg.state_dir, reason, then=lambda: stopped.append(handoff.stop_holder(cfg.home)),
                                     forward=forward)
    except (journal.Busy, journal.Newer, ValueError) as e:
        print(f't3-golive: {e}', file=err)
        return 1
    if stopped and stopped[0] is not None:
        print(f'stopped the kit\'s holder {handoff.holder_unit(cfg.home)} (pid {stopped[0]}): the home is not kept '
              'owned any more, and T3 is left as it is', file=out)
    verified = ((value or {}).get('settled') or {}).get('verified') if what in ('settled', 'forward') else None
    if what == 'settled':
        print(f'settled: {journal.describe(value)}; reason: {reason.strip()}', file=out)
    elif what == 'forward':
        print(f'recorded: run {value["id"]} ({value["command"]}) was settled before, and T3 now runs the build it '
              f'went to', file=out)
    elif what == 'moved':
        print(f'moved the damaged journal aside to {value}; the next run starts a new journal', file=out)
    else:
        print('nothing to settle: the last run ended ok (or there is none)', file=out)
    if verified:
        print(f'went forward: t3 {verified} runs, answers over http and has no pending or unknown migrations, so it '
              'is recorded as verified (`t3-golive status` expects it from now on)', file=out)
    elif what == 'settled' and why_not:
        print(f'not recorded as verified: {why_not[0]}', file=out)
    return 0


AUTOMATIC_HELP = ('an automatic update: with runs still busy when the wait ends, wait until the calls it named end and '
                  'try again')
SSH_OK_HELP = ('go on although SSH sessions hold connections to the T3 port (a T3 desktop app connected over SSH may '
               'start a server of its own while T3 is stopped; a switch stops such servers)')


def _update_origin(parser):
    origin = parser.add_mutually_exclusive_group()
    origin.add_argument('--automatic', action='store_true', help=AUTOMATIC_HELP)
    origin.add_argument('--manual-update', action='store_true', help=argparse.SUPPRESS)


def _seconds(text):
    value = int(text)
    if value <= 0:
        raise ValueError(text)
    return value


def main(argv, out=sys.stdout, err=sys.stderr):
    parser = argparse.ArgumentParser(prog='t3-golive', description='Move a T3 boot service to a new build.')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('check', help='read only: may the live T3 move to the target now?',
                       description='Read only: may the live T3 move to the target build now? Exit 0: ready, or '
                                   'nothing to do. 1: refused, with every reason. 2: the kit cannot run here.')
    p.add_argument('--json', action='store_true', help='print the result as JSON')
    p.add_argument('--ssh-clients-ok', action='store_true', help=SSH_OK_HELP)
    p.add_argument('--target', help='check moving to this exact version instead of golive.targetVersion')
    p = sub.add_parser('settle', help='after a run stopped half-way or failed: say the home is right again',
                       description='Record that you put the T3 home right after a run that stopped half-way or '
                                   'ended with an error (or move a damaged journal aside), so runs may start '
                                   'again. When T3 then runs the build that run went to (http answers, no pending '
                                   'or unknown migrations), that build is recorded as verified, also for a run '
                                   'settled before. Writes only the kit\'s journal.')
    p.add_argument('--reason', required=True, help='what you did to put the T3 home right')
    p = sub.add_parser('copy', help='the practice stop: at a quiet point, stop T3, copy its data, start it again',
                       description='At a quiet point: stop the boot service, copy the T3 home\'s userdata (database '
                                   'with its WAL, settings, small files) to a new folder in backupDir, read both '
                                   'sides back, write the manifest last, start the same build again and verify it. '
                                   'Runs detached (a transient unit) unless --here.')
    p.add_argument('--owner-says-go', action='store_true',
                   help='do not wait for a quiet point (the owner says now is fine)')
    p.add_argument('--ssh-clients-ok', action='store_true', help=SSH_OK_HELP)
    p.add_argument('--target', help='check against this exact version instead of golive.targetVersion (e.g. the '
                                    'staged build you go on to rehearse on this copy)')
    p.add_argument('--here', action='store_true',
                   help='what the detached unit runs: refused anywhere but inside its own t3-golive-switch unit')
    p = sub.add_parser('back', help='the way back from a fork build: say which of W1-W3 is possible, or take one',
                       description='Without --way: read only, says which way back is possible now and why. W1 '
                                   'restores the newest copy and goes back to the build it was taken under (loses '
                                   'everything since the copy); W2 goes to the upstream nightly the fork build is cut '
                                   'from; W3 to a newer upstream stable. Runs detached unless --here.')
    p.add_argument('--way', choices=('w1', 'w2', 'w3'))
    p.add_argument('--lose-work-since', metavar='TIME', help="W1 by hand: the copy's time, as `back` prints it")
    p.add_argument('--here', action='store_true',
                   help='what the detached unit runs: refused anywhere but inside its own t3-golive-switch unit')
    p = sub.add_parser('copy-database', help='a copy of the live database to look at, made while T3 runs',
                       description='Copies the live T3 database to a new file while T3 runs, as one moment of it, '
                                   'without holding up its reads and writes as cp does (#3459). Refused when the disk '
                                   'has too little room or the file exists. Changes nothing in the T3 home.')
    p.add_argument('file', help='the new file, outside the T3 home')
    sub.add_parser('quiet', help='read only: is the live T3 busy? (bin/t3-golive-quiet is the no-argument form)',
                   description='Read only: asks the live server which threads are working (its activity probe, '
                               'fork setting server.activityProbe); alwaysOnThreads do not hold the window with '
                               'their turns. Exit 0 quiet, 1 busy, 2 cannot tell.')
    sub.add_parser('status', help='read only: is T3 up and right?', description='Read only: the light checks of '
                   'verify, the fork features that are on, and the copies on disk. Exit 0 only when all pass.')
    p = sub.add_parser('rehearse', help='try the target build on a clone of a copy, in its own home and port',
                       description='R0-R5 on a clone of a finished copy (the newest, or --copy): preflights, the '
                                   'migration, `serve --hold-work`, report-to-report checks, the way back. Never '
                                   'touches the live T3 home; the result is journalled.')
    p.add_argument('--copy', help='the copy folder to rehearse on (default: the newest in backupDir)')
    p.add_argument('--port', type=int, help='the rehearsal server port (default: a free one)')
    p.add_argument('--json', action='store_true', help='print the result as JSON')
    p.add_argument('--target', help='rehearse this exact version instead of golive.targetVersion')
    p = sub.add_parser('guard', help=argparse.SUPPRESS)
    p.add_argument('--run', required=True)
    p = sub.add_parser('hold', help=argparse.SUPPRESS)  # the holder's unit (handoff.serve_holder)
    p.add_argument('--home', required=True)
    p = sub.add_parser('switch', help='move the live T3 to the target build, verify it, go back on its own if not',
                       description='Needs a passed, fresh rehearsal of this staged build (its archive sha256) from '
                                   'the live build. Keeps the old runtime outside the home, then at a quiet point: '
                                   'stop the boot service, cold copy its userdata to a new folder in backupDir, '
                                   'check the old build can start on the copy, install the staged build it '
                                   'rehearsed, update to it and verify (the build that runs is checked byte for '
                                   'byte). A failed or late verify goes back on its own (W1, once); a guard unit '
                                   'puts T3 back if the run dies. Runs detached unless --here.')
    p.add_argument('--owner-says-go', action='store_true',
                   help='do not wait for a quiet point (the owner says now is fine)')
    p.add_argument('--ssh-clients-ok', action='store_true', help=SSH_OK_HELP)
    p.add_argument('--target', help='switch to this exact version instead of golive.targetVersion')
    p.add_argument('--here', action='store_true',
                   help='what the detached unit runs: refused anywhere but inside its own t3-golive-switch unit')
    _update_origin(p)
    p = sub.add_parser('stage-plan', help='list staged releases a verified switch would remove, with byte counts')
    p.add_argument('--keep', type=int, help='preview keeping this many extra releases, even when cleanup is off')
    p.add_argument('--target', help='also protect this exact target version')
    p = sub.add_parser('stage', help='download, verify and extract a release into stageDir',
                       description='Download SHA256SUMS and the release archive from golive.releaseBaseUrl, verify '
                                   'checksums, extract safely and verify byte-for-byte into stageDir.')
    p.add_argument('version', nargs='?', help='exact version to stage (default: golive.targetVersion)')
    p = sub.add_parser('rollout', help='stage, copy if needed, rehearse and switch to a target build',
                       description='Run the full safe rollout (stage -> copy if no copy of the live build exists -> '
                                   'rehearse -> switch with verify and automatic W1 rollback). Runs detached unless '
                                   '--here.')
    p.add_argument('--target', help='exact version to roll out (default: golive.targetVersion)')
    p.add_argument('--owner-says-go', action='store_true',
                   help='do not wait for a quiet point (the owner says now is fine)')
    p.add_argument('--ssh-clients-ok', action='store_true', help=SSH_OK_HELP)
    p.add_argument('--here', action='store_true',
                   help='what the detached unit runs: refused anywhere but inside its own t3-golive-rollout unit')
    _update_origin(p)
    sub.add_parser('update-request', help='what T3 runs for an in-app update (bin/t3-golive-update, the fork setting '
                   'updateCommand): start the switch', description='Run by T3 (bin/t3-golive-update) for the button, '
                   'a client\'s request or automatic updates, with T3CODE_UPDATE_TARGET_VERSION and '
                   'T3CODE_UPDATE_ORIGIN (manual or automatic) set: checks the asked build is the rehearsed target and '
                   'starts `t3-golive switch` detached: it stops T3 once every run is paused (manual: SSH clients '
                   'included). Exit 0: it started; else the first line says why.')
    p = sub.add_parser('follow', help='a release was published: move to it as an automatic update, until it is live',
                       description='What a wake on "release published" runs (the caretaker\'s onRelease), again until '
                                   'it exits 0. Exit 0: this build or a newer one is live. 75: a golive run is going, '
                                   'or this started the rollout (stage, copy, rehearse, switch at the quiet point); '
                                   'ask again later. 1: refused, the first line says why.')
    p.add_argument('--target', dest='follow_tag', required=True, metavar='TAG',
                   help='the published release tag (v<version>) or its exact version')
    p = sub.add_parser('pause', help='stop new starts here (the machine\'s preHooks) until `t3-golive resume`',
                       description='Run the machine file\'s preHooks, the jobs that start agents here, and keep the '
                                   'pause marker <stateDir>/paused.json until `t3-golive resume` ends it, or its own '
                                   'end below. A golive run inside the pause does not end it. Waits for a paused job '
                                   'that still runs as long as systemd lets it run. Safe to run twice. Prints the '
                                   'T3 wait (a file wait on the marker, until gone) that wakes a thread at its end: '
                                   'a wait is not background work, so it never holds a switch, as a shell loop does.')
    p.add_argument('--reason', required=True, help='why new starts are paused (kept in the marker)')
    p.add_argument('--owner', metavar='UNIT', help='the user unit that will end the pause: when that unit is gone '
                                                   'without `resume` or a hand-over, starts are resumed by themselves')
    p.add_argument('--max-seconds', type=_seconds, metavar='N', help='and so they are after this time at the latest')
    p = sub.add_parser('pause-hand-over', help='a pause with an owner goes on under the next step',
                       description='Give a pause that has an owner or a longest time to the next step, so the end of '
                                   'the owner does not end it: to a user unit that runs now (--to), or to a step '
                                   'without one yet (--next, only with --max-seconds), whose own `pause --owner` then '
                                   'takes it. Without --max-seconds the longest time stays as it was.')
    to = p.add_mutually_exclusive_group(required=True)
    to.add_argument('--to', metavar='UNIT', help='the user unit that owns the pause from now on')
    to.add_argument('--next', metavar='STEP', help='what comes next, in words (kept in the marker)')
    p.add_argument('--max-seconds', type=_seconds, metavar='N', help='end it by itself this long from now')
    sub.add_parser('pause-watch', help=argparse.SUPPRESS)  # its own unit (pause.WATCH_UNIT)
    sub.add_parser('resume', help='end `t3-golive pause`: run the postHooks; the marker goes when each ran ok',
                   description='Run the machine file\'s postHooks and remove the pause marker once every one ran ok. '
                               'Refused while a golive run is between its own pre and post hooks (they end it).')
    p = sub.add_parser('switch-guard', help='after a switch run that died: put T3 back as its journal says',
                       description='What the switch guard runs (its unit and timer). Waits for the kit lock, then '
                                   'acts only if the given switch run is the last run and has no end line (it was '
                                   'killed): starts the old build again, or runs W1 once, never after a W1 stopped '
                                   'T3. After a reboot it runs that W1 only with --lose-work-since (the target may '
                                   'have served work since). Going back by hand is `t3-golive back`.')
    p.add_argument('--run', required=True, help='the switch run id (in the journal)')
    p.add_argument('--lose-work-since', metavar='TIME',
                   help="after a reboot, to let it run W1: the switch copy's time, as `t3-golive back` prints it")
    p.add_argument('--wait', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.command == 'hold':  # it only holds the lock of the home it was started for: no machine file needed
        return handoff.serve_holder(args.home)
    try:
        cfg = config_mod.load()
    except machine_file.MachineFileError as e:
        print(f't3-golive: {e}\nThe machine file needs a "golive" section like this (placeholder values):\n'
              f'{config_mod.TEMPLATE}', file=err)
        return 2
    if args.command not in ('status', 'quiet', 'stage-plan') and (
            why := journal.as_root_problem(cfg.home, cfg.state_dir)):
        print(f't3-golive: {why}', file=err)
        return 2
    if args.command == 'settle':
        return _settle(cfg, args.reason, out, err)
    if getattr(args, 'target', None):
        try:
            cfg = cfg.with_target(args.target)
        except ValueError as e:
            print(f't3-golive: --target: {e}', file=err)
            return 1
    if (cfg.target_version is None and args.command in ('stage', 'rehearse', 'switch', 'rollout')
            and getattr(args, 'version', None) is None):  # follow mode with no pin: these need a build
        print(f't3-golive: {args.command}: the machine file pins no golive.targetVersion: name the build '
              f'({"`stage <version>`" if args.command == "stage" else "--target <version>"})', file=err)
        return 1
    if args.command in ('pause', 'pause-hand-over', 'pause-watch', 'resume'):  # the machine's own jobs, never T3
        from golive import coldcopy, pause  # no run lock; an adapter only for a unit's state
        return pause.main(args, cfg, lambda path: coldcopy._run_hook(path, cfg.home, coldcopy.HOOK_TIMEOUT),
                          osadapter.for_this_os, out, err)
    if args.command == 'stage-plan':
        from golive import prune
        try:
            prune.preview_stage(cfg, args.keep, lambda line: print(line, file=out))
        except (journal.Refused, journal.Busy, journal.Damaged, live.NotLive, osadapter.Unsupported, OSError) as e:
            print(f't3-golive: stage-plan: {e}', file=err)
            return 1
        return 0
    if args.command == 'stage':
        from golive import stage
        try:
            stage.ensure_staged(cfg, args.version, say=lambda line: print(line, file=out, flush=True))
        except (journal.Refused, journal.Busy) as e:
            print(f't3-golive: stage: {e}', file=err)
            return 1
        return 0
    if args.command == 'rehearse':  # it never stops or starts the boot service: no adapter needed
        from golive import rehearse
        return rehearse.main(cfg, args.copy, args.port, args.json, out, err)
    try:
        adapter = osadapter.for_this_os()
    except osadapter.Unsupported as e:
        print(f't3-golive: {e}', file=err)
        return 2
    if args.command == 'copy-database':
        from golive import dbcopy
        return dbcopy.main(cfg, args.file, out, err)
    if args.command == 'quiet':
        from golive import quiet
        return quiet.main(cfg, adapter, out)
    if args.command in ('back', 'status'):
        from golive import back  # it uses this module
        return back.main(args, cfg, adapter, out, err)
    if args.command in ('switch', 'switch-guard', 'update-request', 'rollout', 'follow'):
        from golive import switch
        if args.command == 'follow':
            return switch.follow(cfg, adapter, args.follow_tag, out, err)
        if args.command == 'update-request':
            return switch.update_request(cfg, adapter, os.environ, out, err)
        if args.command in ('switch', 'rollout'):
            cfg.manual_update = args.manual_update
        if args.command == 'rollout':
            return switch.main_rollout(cfg, adapter, args.here, args.owner_says_go, out, err,
                                       ssh_clients_ok=args.ssh_clients_ok, target=args.target,
                                       automatic=args.automatic)
        if args.command == 'switch-guard':
            switch.guard(cfg, adapter, args.run, args.wait, say=lambda line: print(line, file=out, flush=True),
                         lose_work_since=args.lose_work_since)
            return 0
        return switch.main_switch(cfg, adapter, args.here, args.owner_says_go, out, err,
                                  ssh_clients_ok=args.ssh_clients_ok, target=args.target, automatic=args.automatic)
    if args.command in ('copy', 'guard'):
        from golive import coldcopy  # it uses run_check from this module
        if args.command == 'guard':
            coldcopy.guard(cfg, adapter, args.run)
            return 0
        return coldcopy.main_copy(cfg, adapter, args.here, args.owner_says_go, out, err,
                                  ssh_clients_ok=args.ssh_clients_ok, target=args.target)
    try:
        code, result = run_check(cfg, adapter, ssh_clients_ok=args.ssh_clients_ok)
    except Exception as e:  # fork #187: --json always prints JSON; never reads as ok
        code, result = 1, {'ok': False, 'home': cfg.home, 'target': cfg.target_version, 'info': [],
                           'checks': [{'name': 'check ran', 'ok': False, 'detail': f'{type(e).__name__}: {e}'}]}
    if args.json:
        print(json.dumps(result, indent=2), file=out)
    else:
        _print(code, result, out)
    return code
