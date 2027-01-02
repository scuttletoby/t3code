"""`t3-golive back`: the way back from a fork build (W1, W2, W3); `t3-golive status`: is T3 up and right?

W1 restore and downgrade (loses everything since the copy): the t3 the copy was taken under is put back into the
home's runtime/versions from the kit's kept copy when upstream pruned it (keptruntime: every `t3 update` prunes old
runtimes, so the switch keeps one first), the pre hooks run, the boot service is disabled (no start at boot on a
half-restored home) and stopped, the newest finished copy of this home is restored (coldcopy.restore: the migrated
database and settings.json are kept aside, never deleted; the copy stays where it is), then that t3 runs
`update <old> --allow-downgrade --yes` (it enables and starts the service), that build is verified, and the post
hooks run. A W1 that is stopped or fails after the stop leaves T3 stopped and not started at boot, and runs no post
hook (background jobs stay paused), on purpose, until a back ends ok. By hand it needs `--lose-work-since <the
copy's time>`; the switch calls restore_and_downgrade(automatic=True) inside its own run.
W2 (loses nothing): the fork adds no migrations, so the upstream nightly a fork build is cut from (its version
without `.fork.N`) runs the migrated database as it is. Read from the code, untried on a live home.
W3: an upstream stable newer than that base, once one is installed or staged. W2 and W3 run that build's
`update <version> --allow-downgrade --yes` on the data as it is, between the pre and the post hooks.

A back may follow a back or switch that stopped half-way (journal.run may_follow): it finishes that back's plan
(journalled in its "plan" step); the restore, the put-back and the update are safe to run again. A W1 that got past
its update (or its verify) is not redone: while the service state names its build, the rerun only verifies (or
finds it verified) and runs the post hooks, so what T3 served since is never restored over. When that verify
finished and failed twice, the newest verify among them (the old build does not come up; a verify that was cut off
by a kill, a stop or the machine going down is not a failed one), W2 or W3 may follow that W1: neither restores, so
no work is restored over; it goes to the base of the fork build the journal's switch names, never to a build older
than the one whose data that W1 put back, runs no pre hook again, and runs the post hooks only when it ends ok. Only
its own rerun follows it: W1, and the other of W2 and W3, are not run behind it. A back after a good back of the
same way, with nothing unfinished since, finds the build that back verified running and does nothing. `t3-golive
back` lists the ways by the same rule its `--way` goes by (possible, _follow).
"""
import functools, json, os, re, sys

from golive import barrier, check as check_mod, coldcopy, handoff, journal, keptruntime, launchers, live, osadapter, \
    space, strays, webfiles
from golive.config import EXACT_VERSION
from golive.keptruntime import installed_t3

UPDATE_TIMEOUT, MB = 900, 1024 * 1024
T3_STUB = None  # tests only: a program run in place of any t3 the kit runs
FOLLOWS = ('back', 'switch')
_FORK = live.FORK_BUILD


def base_of(version):
    """The upstream nightly a fork build is cut from (`.fork.N` off its version), or None for another build."""
    base = _FORK.sub('', version or '')
    return base if base != version and '-nightly.' in base else None


def old_t3(cfg, version):
    """(t3 path in the home, kept folder or None, None) when W1 can run the t3 of `version`: installed whole in the
    home, or kept by the kit (keptruntime) and put back before the downgrade; else (None, None, why)."""
    t3 = installed_t3(cfg.home, version)
    if t3:
        return t3, None, None
    kept, why = keptruntime.check(cfg, version)
    if kept:
        return keptruntime.home_t3(cfg.home, version), kept, None
    return None, None, (f'the t3 {version} it was taken under is not kept: not in '
                        f'{os.path.join(cfg.home, "runtime", "versions")} (every upstream `t3 update` prunes old '
                        f'runtimes: the switch, W2 and W3 each run one) and {why}')


def _upstream_t3(cfg, version):
    """(t3 or None, where or why) of an upstream build: installed in the home, or staged with matching checksums."""
    t3 = installed_t3(cfg.home, version)
    if t3:
        return t3, 'installed in the home'
    try:
        return live.staged_runtime(cfg.stage_dir, version), f'staged in {cfg.stage_dir}'
    except live.NotLive as e:
        return None, str(e)


def copies(cfg):
    """Read only: [(folder, manifest)] of the finished copies of this home in backupDir, newest first: those of
    `t3-golive copy` (t3-copy-*) and of the switch (t3-switch-*, taken while T3 was stopped for it).
    createdAt decides first. It is a whole second: copies of the same second go by the place of their runs in the
    journal (the later run is the newer copy), then by folder name, never by the order the folder happens to list
    them in (W1 restores the first one). A run the journal does not hold (no run id, an id that is not text, a
    journal moved aside, damaged, from a newer kit or unreadable) counts as before every run it holds; then the
    folder name decides. With no usable journal that order is fixed but not always the newer copy (two copies whose
    folders were named in one second); in real use it cannot happen, as a copy takes far more than a second."""
    try:
        names = [n for n in os.listdir(cfg.backup_dir) if n.startswith(('t3-copy-', 't3-switch-'))]
    except FileNotFoundError:
        return []
    found = []
    for n in names:
        try:
            found.append((os.path.join(cfg.backup_dir, n), coldcopy.read_manifest(os.path.join(cfg.backup_dir, n),
                                                                                cfg.home)))
        except (coldcopy.Incomplete, coldcopy.WrongCopy):
            pass
    try:
        runs = journal.read(cfg.state_dir)[0]
    except (journal.Damaged, OSError, ValueError, TypeError, RecursionError):  # unreadable counts as damaged
        runs = []
    place = {r['id']: n for n, r in enumerate(runs) if isinstance(r['id'], str)}

    def key(f):
        rid = f[1].get('runId')
        return str(f[1].get('createdAt')), place.get(rid, -1) if isinstance(rid, str) else -1, f[0]
    return sorted(found, key=key, reverse=True)


def ways(cfg, adapter, stuck=None):
    """Read only: {'w1'|'w2'|'w3': {'ok', 'why', 'version', 't3', ...}}: which way back is possible now, and why,
    for a back that finishes nothing left half-way (possible() is what `t3-golive back` lists).
    stuck (_stuck_w1): a W1 left half-way past its update, stuck on its verify; the service state then names
    its old build, so W2 and W3 start from the fork build the journal's switch names (stuck['left']). That is the
    newest fork build a switch of this kit went to, not always the build that W1 went back from (a build put in by
    hand, a copy taken under a later build): W2 and W3 never go to a build older than the one whose data that W1
    put back (its `--allow-downgrade` would run under data a newer build wrote), nor to that build itself."""
    try:
        active = live.service_state(cfg.home)[0]
    except live.NotLive:
        active = None
    found, out = copies(cfg), {}
    if not found:
        bad = coldcopy.incomplete_copies(cfg.backup_dir)
        out['w1'] = {'ok': False, 'why': f'no finished copy of this home in {cfg.backup_dir}' + (
            f'; incomplete copies are never used: {", ".join(f for f, _ in bad)}' if bad else '')}
    else:
        folder, m = found[0]
        old, at = m.get('liveVersion'), m.get('createdAt')
        t3, kept, why = old_t3(cfg, old)
        w1 = out['w1'] = {'ok': False, 'version': old, 't3': t3, 'copy': folder, 'kept': kept}
        if t3 and active and live.compare_versions(old, active) >= 0:
            w1['why'] = f'the newest copy, {folder}, was taken under t3 {old}, not older than the t3 {active} now'
        elif t3 is None:
            w1['why'] = f'the newest copy is {folder}, but {why}'
        else:
            w1.update(ok=True, why=f'restore {folder} (taken {at} under t3 {old}) and go back to t3 {old}'
                                   + (f' (its runtime is put back from {kept})' if kept else '')
                                   + f': everything since {at} is lost; by hand: --lose-work-since {at}')
    base, follows, floor = base_of(active), '', None
    if base is None and stuck:
        base, follows = base_of(stuck['left']), '; it follows the W1 stuck on its verify (nothing is restored again)'
        floor = base_of(stuck['version']) or stuck['version']  # a fork build's data is its base nightly's
    if base is None:
        why = f'the service runs t3 {active}, not a fork build (.fork.N): W2 and W3 go from a fork build to upstream'
        if stuck:
            why += (f' (a W1 to t3 {stuck["version"]} is stuck on its verify, but no switch in the journal names the '
                    'fork build it left, so their build cannot be told)')
        out['w2'], out['w3'] = {'ok': False, 'why': why}, {'ok': False, 'why': why}
        return out
    t3, where = _upstream_t3(cfg, base)
    out['w2'] = {'ok': bool(t3), 'version': base, 't3': t3, 'why': (
        f'the upstream nightly t3 {base} the fork build is cut from, on the data as it is ({where}); untried live'
        + follows if t3 else f't3 {base} is not available: {where}')}
    if stuck and base == stuck['version']:  # an update to the build the service state names may start nothing
        out['w2'] = {'ok': False, 'why': f't3 {base} is the build the stuck W1 could not verify: W2 would run that '
                                         'same build again; take W3, or put the home right and settle'}
    elif floor and _older(base, floor):
        out['w2'] = {'ok': False, 'why': f't3 {base} is older than t3 {stuck["version"]}, the build whose data the '
                                         'stuck W1 put back: W2 would run a downgrade under data a newer build '
                                         'wrote; take W3 if it is possible, or put the home right and settle'}
    names = set()
    for folder in (cfg.stage_dir, os.path.join(cfg.home, 'runtime', 'versions')):
        try:
            names.update(os.listdir(folder))
        except OSError:
            pass
    stable = sorted((v for v in names if EXACT_VERSION.match(v) and '-' not in v.split('+')[0]
                     and live.compare_versions(v, base) > 0), key=functools.cmp_to_key(live.compare_versions))
    out['w3'] = {'ok': False, 'why': f'no upstream stable newer than {base} is installed or staged'}
    for v in reversed(stable):
        t3, where = _upstream_t3(cfg, v)
        if stuck and v == stuck['version']:
            t3, where = None, 'the build the stuck W1 could not verify (W3 would run that same build again)'
        elif floor and _older(v, floor):
            t3, where = None, f'older than t3 {stuck["version"]}, the build whose data the stuck W1 put back'
        if t3:
            out['w3'] = {'ok': True, 'version': v, 't3': t3, 'why': f'the upstream stable t3 {v} ({where})' + follows}
            break
        out['w3']['why'] += f'; t3 {v}: {where}'
    return out


def _older(version, than):
    """`version` is older than `than`; a version that cannot be compared counts as older (the refusing side)."""
    try:
        return live.compare_versions(version, than) < 0
    except ValueError:
        return True


def _server(cfg, adapter):
    """The live server of the boot service, or None."""
    try:
        svc = adapter.service()
        return live.live_server(cfg.home, svc['mainPid']) if svc['active'] else None
    except (live.NotLive, osadapter.AdapterError):
        return None


def live_report(cfg, adapter):
    """(report, None), from the live fork build, read only beside a T3 running steadily; else (None, why)."""
    try:
        svc = adapter.service()
        server = live.live_server(cfg.home, svc['mainPid']) if svc['active'] else None
        active, pending = live.service_state(cfg.home)
    except (live.NotLive, osadapter.AdapterError) as e:
        return None, str(e)
    if server is None or pending or active != server['version'] or live.markers(cfg.home):
        return None, 'T3 is not running steadily (stopped, restarting or updating), so no report reads its home'
    if not _FORK.search(server['version']):
        return None, f't3 {server["version"]} is not a fork build: it has no report'
    try:
        report = live.fork_report(T3_STUB or server['binary'], cfg.home)
    except live.NotLive as e:
        return None, str(e)
    changed = check_mod.server_changed(cfg, adapter, server)
    return (None, changed) if changed else (report, None)


def launcher_wrong(cfg, svc, version):
    """[] when the boot service's main process runs `version` (or is no runtime of this home: nothing to tell),
    else why (live.service_build): a verified build runs as the service's main process too, not only as its server."""
    at = live.service_build(cfg.home, svc.get('mainPid'))
    return [] if at in (None, version) else [
        f'{osadapter.UNIT}\'s main process (pid {svc.get("mainPid")}) still runs t3 {at}: the service was not '
        f'restarted since its server went to t3 {version}, and a tool that takes the build from the main process '
        'takes the old one; restart T3 at a quiet point (`t3-golive copy` stops it, copies the home and starts it '
        'again)']


def runs_right(cfg, adapter, version, main_process=True):
    """(report, None) when T3 runs `version`, right now and steadily: the boot service active, enabled and serving
    this home, its server on that build with the service state naming it and nothing pending, no markers and no
    stray server, http answering, and the build's own report (returned) reading the home cleanly with no pending or
    unknown migrations, and (main_process) the service's main process on that build too. (None, why) when not. May
    raise (the service manager, a server that goes away)."""
    svc = adapter.service()
    if not (svc['active'] and svc['enabled'] and check_mod._same_dir(svc['home'], cfg.home)):
        return None, f'{osadapter.UNIT} is not active, enabled and serving this home'
    server = live.live_server(cfg.home, svc['mainPid'])
    if server['version'] != version:
        return None, f't3 {server["version"]} runs, not t3 {version}'
    wrong = launcher_wrong(cfg, svc, version) if main_process else []
    if wrong:
        return None, wrong[0]
    found = strays.find(cfg.home)
    if found:
        return None, strays.problem(found)
    ok, said = live.http_answers(server)
    if not ok:
        return None, said
    report, why = live_report(cfg, adapter)  # steady: service state, nothing pending, no markers, unchanged
    if report is None:
        return None, why
    db = _d(report.get('database'))
    if report.get('ok') is not True or db.get('pendingMigrations') != [] or db.get('unknownMigrations') != []:
        return None, (f'its report is not clean (ok: {report.get("ok")}, pending migrations: '
                      f'{db.get("pendingMigrations")}, unknown: {db.get("unknownMigrations")})')
    return report, None


def went_forward(cfg, adapter, run):
    """(version, None) when T3 runs, right now and steadily, the build `run` last updated to (runs_right), and (a
    switch) all of its verify's look against the stopped home's facts and the build install-target checked: settle
    records it as verified (journal.settle). (None, why) when not; (None, None) when the run updated nothing. Never
    raises."""
    aimed = next((s['data'].get('version') for s in reversed(run['steps']) if (s['step'], s['phase']) ==
                  ('update', 'started') and isinstance(s.get('data'), dict)), None)
    if not aimed:
        return None, None
    try:
        report, why = runs_right(cfg, adapter, aimed)
        if report is None:
            return None, why
        done = {s['step']: s['data'] for s in run['steps'] if s['phase'] == 'done' and isinstance(s.get('data'), dict)}
        if 'before' in done:  # a switch: design 4.5 against the stopped home's facts, and the build it checked
            from golive import switch as switch_mod  # here: switch imports this module
            b = done['before']
            before = {'counts': b.get('reportCounts'), 'providers': b.get('providers'), 'features': b.get('features')}
            said = switch_mod._look(cfg, adapter, aimed, before, keptruntime.home_t3(cfg.home, aimed),
                                    done.get('install-target'))
            if said:
                return None, '; '.join(said[:7])
    except Exception as e:  # noqa: BLE001  (settle never fails on this: it only does not record)
        return None, f'{type(e).__name__}: {e}'
    return aimed, None


def _verified(run):
    """The build status expects after `run`: what its settle recorded as verified (went_forward), else, when it
    has a verify that ended, its newest version; else None."""
    return (_d(run.get('settled')).get('verified') or
            (_facts(run, 'version') if any(s['step'] == 'verify' and s['phase'] == 'done' for s in run['steps'])
             else None))


def _facts(run, key):
    """The newest value of `key` in a journalled run's step facts, or None."""
    found = [s['data'][key] for s in run['steps'] if isinstance(s.get('data'), dict) and key in s['data']]
    return found[-1] if found else None


def _counts(report):
    db = report.get('database') if isinstance(report, dict) else None
    return db.get('counts') if isinstance(db, dict) and isinstance(db.get('counts'), dict) else {}


def _since_copy(cfg, adapter, copy_dir, at):
    runs = journal.read(cfg.state_dir)[0]
    before = next((_facts(r, 'reportCounts') for r in reversed(runs) if any(
        s['step'] == 'cold-copy' and (s['data'] or {}).get('dest') == copy_dir for s in r['steps'])), None)
    report, why = live_report(cfg, adapter)
    lost = f'every thread, message and setting since {at} is lost (kept aside, not deleted)'
    if not isinstance(before, dict) or report is None:
        return f'counts since the copy: cannot tell ({why or "the copy journalled no counts"}); {lost}'
    now = _counts(report)
    said = [f'{k}: {before.get(k)} at the copy, {now.get(k)} now' for k in ('projects', 'threads')]
    return f'{"; ".join(said)} (threads that only got new messages are not counted); {lost}'


def _stamp(text):
    return re.sub(r'[-:]', '', str(text).strip())


def restore_and_downgrade(run, cfg, adapter, copy_dir, *, automatic, lose_work_since=None, say=print, hooks=True):
    """W1 in `run` (a back run, or the switch's own automatic way back). By hand (automatic=False) it is refused,
    before any change, unless lose_work_since is the copy's time, and it first says how the counts moved since the
    copy. Then: put the old runtime back from the kit's kept copy if upstream pruned it, the pre hooks, disable and
    stop the service, restore the copy, `<old t3> update <old> --allow-downgrade --yes`, verify, the post hooks
    (hooks=False: the caller's run runs them itself). Returns {'version', 'pid'}."""
    try:
        m = coldcopy.read_manifest(copy_dir, cfg.home)
    except (coldcopy.Incomplete, coldcopy.WrongCopy) as e:
        raise journal.Refused(f'{e}; nothing was changed') from None
    old, at = m.get('liveVersion'), m.get('createdAt')
    t3, kept, why = old_t3(cfg, old)
    if t3 is None:
        raise journal.Refused(f'{why}; nothing was changed')
    if not automatic:
        if lose_work_since is None:
            raise journal.Refused(f'W1 loses everything since the copy was taken ({at}); to go on, give '
                                  f'--lose-work-since {at}')
        if _stamp(lose_work_since) != _stamp(at):
            raise journal.Refused(f'--lose-work-since {lose_work_since} does not match the copy\'s time {at}; '
                                  'nothing was changed')
        say(_since_copy(cfg, adapter, copy_dir, at))
    data = os.path.join(cfg.home, 'userdata')

    def no_room(copy_bytes, runtime_bytes):  # looks at file sizes and free space only: asked again before the stop
        why = space.way_back(cfg, copy_bytes, runtime_bytes)
        return why and why + coldcopy.held_note(cfg.home, coldcopy.stopped_restore(cfg.home, copy_dir))
    try:
        running, margin = _running(adapter), None  # None: judged below (it runs), or by restore() (it is down)
        runtime_bytes = space.tree_bytes(os.path.join(kept, 'runtime')) if kept else 0
        if not running and runtime_bytes and (gone := coldcopy.clear_temps(data)):  # the runtime goes back before
            say(f'removed {len(gone)} temp file(s) a stopped restore left')  # restore() could remove and count them
        if not running and not coldcopy._leftover_temps(data):
            same = coldcopy._device(data) == coldcopy._device(coldcopy._existing(os.path.join(cfg.home, 'runtime')))
            margin = space.ROLLBACK_MARGIN + runtime_bytes * same
        files, want = coldcopy.plan_restore(copy_dir, cfg.home, from_home=cfg.home, version=old, floor_bytes=margin)
        copy_bytes = sum(files[n]['bytes'] for n in want)
        if why := no_room(copy_bytes if running else None, runtime_bytes):
            raise OSError(why)
    except (coldcopy.Incomplete, coldcopy.WrongCopy, journal.Refused, RuntimeError, OSError, ValueError) as e:
        raise journal.Refused(f'the copy cannot be restored: {e}; nothing was changed') from None
    # the backstop: W1 would restore under a server it cannot stop
    refuse_foreign(cfg, adapter, f'`t3-golive back --way w1 --lose-work-since {at}`')
    why = _blind(cfg, adapter, old, at)  # before the runtime is put back and the pre hooks run (#580)
    if why is not None:
        raise journal.Refused(f'{why}; nothing was changed')
    with run.step('plan', way='w1', version=old, t3=t3, copy=copy_dir, at=at, automatic=automatic, kept=kept):
        pass
    with run.step('runtime', version=old) as facts:
        facts.update(keptruntime.put_back(run, cfg, old))

    stopped, verified = [], []

    def stop_restore_update():
        server = _server(cfg, adapter)
        # before the stop and before saying so: T3 must not stop without the marker, nor where the kit cannot tell
        # the new launcher (handoff.handover_blind)
        why = no_room(copy_bytes, 0) if _running(adapter) else None  # the runtime is back, and the pre hooks took time
        why = why or _blind(cfg, adapter, old, at, say) or coldcopy.open_gap(cfg.home)
        if why is not None:
            raise journal.Refused(f'{why}; T3 was not stopped')
        say('stopping T3 for W1: until this back ends ok, T3 stays stopped and is not started at boot, and background '
            'jobs stay paused (on purpose: the home may be half-restored); if it stops or fails, run the same back '
            'again')
        stopped.append(True)
        with run.step('stop-service', pid=server and server['pid'], marker=handoff.marker_path(cfg.home)) as facts:
            adapter.disable()  # first: from here T3 must not start at boot until the update enables it again
            adapter.stop()
            coldcopy._wait_stopped(adapter, server['pid'] if server else 0)
            # kept until the update starts T3; by the holder, so a failed or killed W1 leaves the home owned (#530)
            lock, held = coldcopy.hold_home(adapter, cfg.home, coldcopy.STOP_WAIT)
            handoff.adopt(cfg.home, lock)
            facts.update(held)
        with run.step('restore', copy=copy_dir) as facts:
            facts.update(coldcopy.restore(run, copy_dir, cfg.home, from_home=cfg.home, version=old,
                                          floor_bytes=space.ROLLBACK_MARGIN))
        verified.append(_update(run, cfg, adapter, t3, old, say))
        return verified[0]
    try:
        return _hooked(run, cfg, adapter, hooks, stop_restore_update, post_on_failure=lambda: not stopped,
                       rerun=W1_RERUN)
    except Exception as e:
        if verified:  # only a post hook failed: T3 runs (said in the error)
            pass
        elif stopped and run._broken == 'verify':
            e.add_note(f'its update to t3 {old} ran, but T3 is not verified (`t3-golive status` says whether it '
                       'runs); the same `t3-golive back --way w1` verifies it again, with no second restore; '
                       + _follow_note(cfg, old))
        elif stopped:
            e.add_note('T3 was stopped for this W1: T3 stays stopped and is not started at boot (on purpose: the '
                       'home may be half-restored) until the same `t3-golive back --way w1` ends ok')
        raise


def _running(adapter):
    """Whether the boot service runs; yes when it cannot be read (the stricter checks then hold)."""
    try:
        return bool(adapter.service().get('active'))
    except osadapter.AdapterError:
        return True


def _blind(cfg, adapter, old, at, say=None):
    """handoff.handover_blind for W1 (it starts `old` after the stop), or None when T3 is stopped already: a rerun
    behind its own stop, or a T3 that is down. No stop is left to refuse then, and a refusal would leave the owner no
    way back (#580): W1 goes on, and says (say) what the handover may cost. at: the copy's time (the remedy's
    command)."""
    try:
        svc = adapter.service()
    except osadapter.AdapterError as e:  # cannot tell whether T3 runs, nor look at its launcher: refused (a stop by
        # hand is not offered: it would fail the same way, and the rerun would land here again)
        return (f'the boot service cannot be read ({e}), so the kit cannot tell whether T3 runs, nor look at its '
                'launcher; run the same W1 again once `systemctl --user show t3code.service` works')
    if not svc.get('active'):
        why = handoff.handover_blind(cfg.home, [old])
        if why is not None and say is not None:
            say(f'note: {why}; T3 is stopped already, so this W1 goes on: once its update starts T3, T3 may take '
                'about a minute to come up, and as its update is a pending trial, that trial\'s database backup may be '
                'lost')
        return None
    server = _server(cfg, adapter)
    why = handoff.handover_blind(cfg.home, [old], server and server['version'], adapter.service)
    if why is None:
        return None
    if why.service_unread:  # a stop by hand fails too, and a rerun counts the service as running again
        return f'{why}; run the same W1 again once `systemctl --user show t3code.service` works'
    # the running build is often the one W1 leaves: a restart would only start it again (#580). Stopped by hand,
    # this W1 goes on (above). Until it runs, T3 is down with no marker and no owner lock: an SSH launch may start a
    # server of its own on the home (the rerun then refuses, refuse_foreign), so at once.
    return (f'{why}; to go back anyway, stop T3 (`systemctl --user stop t3code.service`), then at once run '
            f'`t3-golive back --way w1 --lose-work-since {at}`: it then goes on, with that cost (until it runs, T3 is '
            'stopped with no update marker and no owner lock, so a T3 desktop app connected over SSH may start a '
            'server of its own on the home)')


def refuse_foreign(cfg, adapter, again, stopped=None):
    """The backstop before a way back changes anything: Refused (nothing changed) while a server the boot service
    did not start holds the home, with the remedy for where T3 stands. again: the command to run once that server is
    gone. stopped: a way back stopped T3 and has not ended ok (None: read from the journal; when the journal cannot
    be read, the safe side: T3 must not be started on a home that may be half-restored). The error carries the
    server as .foreign (the switch says it in its own words)."""
    svc = adapter.service()
    found = handoff.foreign(cfg.home, svc)
    if found is None:
        return
    if stopped is None:
        try:
            stopped = any(s['step'] == 'stop-service' for r in _chain(journal.read(cfg.state_dir)[0])
                          for s in r['steps'])
        except Exception:
            stopped = True
    e = journal.Refused(f'{handoff.said(found, svc, again, stopped)}; nothing was changed')
    e.foreign = found
    raise e


W1_RERUN = '; run the same `t3-golive back --way w1` again: it runs only the post hooks (no second stop or restore)'
MAY_FOLLOW = '`t3-golive back --way w2` or `--way w3` may follow it (neither restores: no work is restored over)'
# W2 or W3 may follow a W1 past its update only after this many of its verifies finished and failed: its first, and
# that of the rerun (docs/fork/go-live.md: "fails, and fails again on the rerun"). The rerun only verifies, so it is
# the safer first try: a build that starts late, or a service manager that did not answer once, must not send the
# home on to another build.
FAILS_TO_FOLLOW = 2
CUT_OFF = 'was cut off (killed, stopped, or the machine went down before it finished), which does not count as failed'


def _not_yet(fails):
    """When W2 or W3 may follow a W1 past its update that is not stuck yet, after `fails` failed verifies."""
    return (f'if its verify then fails{" again" if fails else ""}'
            f'{", and again on the rerun after that" if FAILS_TO_FOLLOW - fails > 1 else ""}, {MAY_FOLLOW}')


def _follow_note(cfg, version):
    """Said in the error of a W1 to `version` whose verify just failed: whether W2 or W3 may follow it now, read
    from the journal like the next back reads it (this run's own steps included)."""
    try:
        runs = journal.read(cfg.state_dir)[0]
        fails, stuck = _w1_scan(_chain(runs), version)[2], _stuck_w1(runs)
    except Exception:
        return '`t3-golive status` says what may follow it'
    if stuck and stuck['version'] == version:
        return f'its verify finished and failed {fails} times: {MAY_FOLLOW}'
    return _not_yet(fails)


def _hooked(run, cfg, adapter, hooks, body, *, pre=True, post_on_failure=lambda: True, rerun=''):
    """body (it stops or restarts T3) between the machine's pre hooks and post hooks, as the copy run runs them
    (coldcopy.run_copy): a failed pre hook runs the post hooks and refuses before T3 is touched; the post hooks run
    after body, and after a failure only while post_on_failure() (W1: T3 was never stopped; once W1 stopped T3, the
    background jobs stay paused until a back ends ok, as after a kill). A kill runs no post hook: the next back runs
    them (each hook must be safe twice, config.py). pre=False: a rerun that only finishes a stopped W1, or a W2 or
    W3 behind a W1 that stopped T3 (that W1 ran the pre hooks)."""
    if hooks and pre:
        failed = coldcopy._hooks(run, 'pre-hooks', cfg.pre_hooks, cfg.home)
        if failed is not None:
            again = coldcopy._hooks(run, 'post-hooks', cfg.post_hooks, cfg.home)
            if again:  # jobs may stay paused: not a clean refusal
                raise RuntimeError(f'pre hook failed: {failed}; T3 was not stopped; then a post hook failed: {again}')
            raise journal.Refused(f'pre hook failed: {failed}; T3 was not stopped')
    try:
        result = body()
    except BaseException as e:
        if hooks and not post_on_failure():
            e.add_note('no post hook ran: background jobs stay paused until the same back ends ok')
        elif hooks:
            try:
                again = coldcopy._hooks(run, 'post-hooks', cfg.post_hooks, cfg.home)
                if again:
                    e.add_note(f'then a post hook failed: {again}')
            except BaseException as later:
                e.add_note(f'then: {type(later).__name__}: {later}')
        raise
    if hooks:
        if line := barrier.told(barrier.release(cfg, adapter)):  # one a stopped switch left up, on the T3 it left
            with run.step('barrier-lift', said=line):
                pass
        again = coldcopy._hooks(run, 'post-hooks', cfg.post_hooks, cfg.home)
        if again:
            raise RuntimeError(f't3 {result["version"]} runs, verified, and starts at boot, but a post hook failed: '
                               f'{again}{rerun}')
    return result


def _update(run, cfg, adapter, t3, version, say):
    """`<t3> update <version> --allow-downgrade --yes` (it installs the version if needed, points the service at it,
    enables and starts it), then verify: that version runs, the service state names it, the service is enabled."""
    before = _server(cfg, adapter)
    old_pid = before['pid'] if before and before['version'] != version else 0
    if handoff.held(cfg.home) is None:  # W2, W3 (W1 opened it before its stop): a marker before the restart
        why = coldcopy.open_gap(cfg.home)
        if why is not None:
            raise journal.Refused(f'{why}; T3 was not restarted')
    with run.step('update', t3=t3, version=version, marker=handoff.marker_path(cfg.home)) as facts:
        argv = [T3_STUB or t3, 'update', version, '--allow-downgrade', '--yes', '--base-dir', cfg.home]
        # the fixed environment (no release server can be pointed elsewhere), and the child dies with this run;
        # the update restarts T3, and the owner lock W1 holds goes to its new launcher (handoff.py)
        code, out, err = handoff.starting(cfg.home, lambda: live.run_t3(argv, UPDATE_TIMEOUT, cwd=cfg.home),
                                          version, adapter.service)
        if code is None:
            raise RuntimeError(f'{t3} update failed: {err.strip()[-300:]}')
        facts['exit'] = code
        if code != 0:
            raise RuntimeError(f'{t3} update {version} exited {code}: {(err or out).strip()[-300:]}')
    return _verify(run, cfg, adapter, version, old_pid, say)


def _verify(run, cfg, adapter, version, old_pid, say):
    """That version runs (a server other than old_pid), the service state names it, the service is enabled.
    A verify that finished and failed is journalled as such (a "verify-failed" step): one that was cut off (a kill,
    a stop, the machine going down) leaves no such mark, and only finished failed verifies let W2 or W3 follow a W1
    (_w1_scan). A kill between the failure and its mark reads as cut off: the safe side."""
    try:
        with run.step('verify') as facts:
            # a holder a killed W1 left after its update restarted T3 (#530): the running T3 needs the home
            let_go = handoff.find_holder(cfg.home) and handoff.holder_to_service(cfg.home, adapter.service())
            if let_go:
                facts['holderLetGo'] = let_go
            again = coldcopy._wait_started(cfg, adapter, version, old_pid)
            if live.service_state(cfg.home)[0] != version or not adapter.service()['enabled']:
                raise RuntimeError(f't3 {version} runs, but the service state does not name it or {osadapter.UNIT} '
                                   'is not enabled')
            facts.update(version=version, pid=again['pid'], **handoff.served(cfg.home))
    except Exception:  # not a stop or an interrupt (BaseException): those did not finish the verify
        with run.step('verify-failed', version=version):
            pass
        raise
    say(f't3 {version} runs again (pid {again["pid"]}), verified')
    _relink(run, cfg, version)
    webfiles.after_move(run, cfg, adapter, say)
    return {'version': version, 'pid': again['pid']}


def _relink(run, cfg, version):
    """Point the user's `t3` launchers (symlinks and upstream's scripts: launchers.py) at the verified `version`.
    Run from the runtime's own t3, upstream's update moves none of them, so they would still run the build gone back
    from. After the verify, in a step of its own: a failure here is no failed verify, and a rerun (which finds the
    build verified) does it again; nothing to move journals nothing."""
    if all(at == version for _, _, at in launchers.found(cfg.home)):
        return
    with run.step('links', version=version) as facts:
        facts['links'] = launchers.repoint(cfg.home, version)


def _steady_on(cfg, adapter, version):
    server = _server(cfg, adapter)
    try:
        active, pending = live.service_state(cfg.home)
    except live.NotLive:
        return False
    return bool(server) and server['version'] == active == version and not pending and not live.markers(cfg.home)


def _names(cfg, version):
    """The service state names `version`, with no update pending."""
    try:
        active, pending = live.service_state(cfg.home)
    except live.NotLive:
        return False
    return active == version and not pending


def _chain(runs):
    """The back and switch runs left half-way at the end of `runs`, oldest first (each follows the one before)."""
    chain = []
    for r in reversed(runs):
        if not (journal.needs_settling(r) and r['command'] in FOLLOWS):
            break
        chain.insert(0, r)
    return chain


def _w1_scan(chain, version):
    """(got, verify, fails) of the stopped W1 to `version` in `chain` since its plan. got: None (it never stopped
    T3), 'stopped', 'updated' (its `t3 update` exited 0) or 'verified'; a later stop (a whole rerun) starts it over.
    verify: how its newest verify since (its own or a rerun's) ended when it did not pass: 'failed' (it finished
    and failed: the "verify-failed" mark follows it) or 'cut' (it began and nothing more is journalled: killed,
    stopped, the machine went down; a journal from a kit before the mark reads like this too, the safe side); None
    when it passed or none began. fails: the verifies that finished and failed since its update, or since its last
    verify that passed."""
    steps = [s for r in chain for s in r['steps']]
    plans = [i for i, s in enumerate(steps) if s['step'] == 'plan' and s['phase'] == 'started'
             and _d(s['data']).get('way') == 'w1' and _d(s['data']).get('version') == version]
    got, to_version, verify, fails = None, False, None, 0
    for s in steps[plans[-1]:] if plans else ():
        step, done, data = s['step'], s['phase'] == 'done', _d(s['data'])
        if step == 'stop-service':
            got, verify, fails = 'stopped', None, 0
        elif step == 'update' and not done:
            to_version = data.get('version') == version
        elif step == 'update' and got == 'stopped' and to_version:
            got = 'updated'
        elif step == 'verify' and got in ('updated', 'verified'):
            if not done:
                verify = 'cut'
            elif data.get('version') == version:
                got, verify, fails = 'verified', None, 0
        elif step == 'verify-failed' and not done and verify == 'cut' and data.get('version') == version:
            verify, fails = 'failed', fails + 1  # the mark of the verify that began before it; it counts once
    return got, verify, fails


def _w1_got(chain, version):
    """How far the stopped W1 to `version` in `chain` got: see _w1_scan."""
    return _w1_scan(chain, version)[0]


def _plan_of(chain):
    """{'way', 'version', 't3', 'copy'} of the newest way back begun in `chain`, or None."""
    for r in reversed(chain):
        if _facts(r, 'way'):
            return {k: _facts(r, k) for k in ('way', 'version', 't3', 'copy')}
    return None


def _stuck_w1(runs):
    """{'version', 'left'} when what `runs` ends with, left half-way, is a W1 (a back's, or a switch's automatic
    one) that got past its update and is stuck on its verify, else None: FAILS_TO_FOLLOW verifies finished and
    failed (the W1's own and its reruns'), the newest verify among them. A verify that was cut off is not a failed
    one: the build may be up, or coming up. Only then may W2 or W3 follow it: from its update on, nothing but a
    verify is left of that W1, and neither restores. left: the newest fork build a switch in the journal names (the
    build that W1 went back from), or None."""
    chain = _chain(runs)
    plan = _plan_of(chain)
    if not plan or plan['way'] != 'w1':
        return None
    got, verify, fails = _w1_scan(chain, plan['version'])
    if verify != 'failed' or fails < FAILS_TO_FOLLOW:
        return None
    named = [_d(s['data']).get('version') for r in runs if r['command'] == 'switch' for s in r['steps']]
    return {'version': plan['version'], 'left': next((v for v in reversed(named) if base_of(v)), None)}


def _follow(runs, way):
    """(plan, stuck, why not) of a back `way` behind what `runs` ends with: the one rule that `back --way` (run_back)
    and the list of ways (possible) both go by. plan: the way back left half-way that this back finishes (its own
    way: only its rerun follows it), or None: it makes a plan of its own, from ways(stuck). stuck: the W1 stuck on
    its verify that this W2 or W3 follows (_stuck_w1). why not: refused, with nothing changed: another way was left
    half-way and is not a W1 stuck on its verify (a W1 before its update may have half-restored the home: only W1
    finishes that)."""
    chain = _chain(runs)
    plan = _plan_of(chain)
    if not plan or plan['way'] == way:
        return plan, None, None
    stuck = _stuck_w1(runs)
    if stuck:
        return None, stuck, None
    why = f'the last back ({plan["way"]}) stopped half-way: run `t3-golive back --way {plan["way"]}` again to finish it'
    if plan['way'] == 'w1':
        got, verify, fails = _w1_scan(chain, plan['version'])
        if got in ('updated', 'verified'):
            why += f'; {f"its last verify {CUT_OFF}: " if verify == "cut" else ""}{_not_yet(fails)}'
    return plan, None, why


def _gone(version, where):
    return f'the stopped back\'s t3 {version} is not available any more: {where}; stage it again, then run this again'


def _rerun(cfg, chain, plan):
    """Read only: {'ok', 'why', ...} of the same way again behind its own back left half-way (`plan`): what
    run_back then does."""
    way, version = plan['way'], plan['version']
    if way != 'w1':
        t3, where = _upstream_t3(cfg, version)
        if t3 is None:
            return {'ok': False, 'why': _gone(version, where)}
        return {'ok': True, 'version': version, 't3': t3,
                'why': f'run it again: it runs the update to t3 {version} again ({where})'}
    if _w1_got(chain, version) in ('updated', 'verified') and _names(cfg, version):
        return {'ok': True, 'version': version, 'why': f'run it again: it only verifies t3 {version} and runs the post '
                                                       'hooks (no second stop or restore)'}
    try:
        m = coldcopy.read_manifest(plan['copy'] or '', cfg.home)
    except (coldcopy.Incomplete, coldcopy.WrongCopy) as e:
        return {'ok': False, 'why': f'the W1 left half-way cannot be finished: {e}'}
    old, at = m.get('liveVersion'), m.get('createdAt')
    t3, kept, why = old_t3(cfg, old)
    if t3 is None:
        return {'ok': False, 'why': f'the W1 left half-way cannot be finished: {why}'}
    return {'ok': True, 'version': old, 't3': t3, 'copy': plan['copy'], 'kept': kept,
            'why': f'run it again: it finishes the W1 left half-way: it restores {plan["copy"]} (taken {at} under t3 '
                   f'{old}) and goes back to t3 {old}: everything since {at} is lost; by hand: --lose-work-since {at}'}


def possible(cfg, adapter, runs):
    """Read only: what `t3-golive back` lists: ways(), as `back --way <each>` would find it behind what `runs` ends
    with (_follow): refused behind another way left half-way, or the rerun of its own."""
    out, chain = ways(cfg, adapter, _stuck_w1(runs)), _chain(runs)
    for way in out:
        plan, stuck, why = _follow(runs, way)
        if why:
            out[way] = {'ok': False, 'why': why}
        elif plan:
            out[way] = _rerun(cfg, chain, plan)
    return out


def _resume_w1(run, cfg, adapter, plan, got, say):
    """A stopped W1 that got past its update ('updated') or its verify ('verified'), whose build the service state
    still names: no second stop or restore (T3 may have served new work since). It verifies, unless that build is
    verified and runs steadily, then runs the post hooks. A failure here runs no post hook (that W1 stopped T3)."""
    version = plan['version']
    with run.step('resume', way='w1', version=version, t3=plan['t3'], copy=plan['copy'], got=got):
        pass

    def finish():
        server = _server(cfg, adapter)
        if got == 'verified' and server and _steady_on(cfg, adapter, version) and adapter.service()['enabled']:
            say(f'the stopped W1 got past its verify: t3 {version} runs (pid {server["pid"]}); only the post hooks '
                'are left')
            _relink(run, cfg, version)
            return {'version': version, 'pid': server['pid']}
        say(f'the stopped W1 got past its update: verifying t3 {version} (the copy is not restored again)')
        return _verify(run, cfg, adapter, version, 0, say)
    try:
        return _hooked(run, cfg, adapter, True, finish, pre=False, post_on_failure=lambda: False, rerun=W1_RERUN)
    except Exception as e:
        if run._broken == 'verify':
            e.add_note(f't3 {version} is still not verified; {_follow_note(cfg, version)}')
        raise


def run_back(cfg, adapter, way, *, lose_work_since=None, automatic=False, say=print):
    """Take the way back `way` ('w1', 'w2', 'w3') in this process. Returns {'version', 'nothing'?}; raises
    journal.Refused (nothing changed), Busy (another run holds the lock: a guard timer firing during a manual back
    included), Unfinished, or the error that ended the run (running back again finishes it). From just before T3
    stops or restarts until a build is verified, upstream's update marker is kept (handoff.py)."""
    with handoff.run_scope(cfg.home):
        return _run_back(cfg, adapter, way, lose_work_since, automatic, say)


def _run_back(cfg, adapter, way, lose_work_since, automatic, say):
    with journal.run(cfg.state_dir, 'back', may_follow=FOLLOWS) as run:
        runs = journal.read(cfg.state_dir)[0][:-1]
        following = bool(runs) and journal.needs_settling(runs[-1])  # a switch or back left half-way
        verified = [r for r in runs if _facts(r, 'version') and any(
            s['step'] == 'verify' and s['phase'] == 'done' for s in r['steps'])]
        last = verified[-1] if verified else None
        if (not following and last and last['command'] == 'back' and _facts(last, 'way') == way
                and _steady_on(cfg, adapter, _facts(last, 'version'))):
            say(f'already back: t3 {_facts(last, "version")} runs, verified by the {way} back of {last["began"]}; '
                'nothing to do')
            return {'version': _facts(last, 'version'), 'nothing': True}
        # plan: the back (or its followers) that stopped half-way: finish its plan. None behind a W1 stuck on its
        # verify (stuck) that this W2 or W3 follows: its own plan, from what is possible now.
        chain = _chain(runs)
        plan, stuck, why = _follow(runs, way)
        if why:
            raise journal.Refused(why)
        if plan and way == 'w1':
            got = _w1_got(chain, plan['version'])
            if got in ('updated', 'verified') and _names(cfg, plan['version']):
                return _resume_w1(run, cfg, adapter, plan, got, say)
        if plan and way != 'w1':  # its t3 may be gone since (unstaged, pruned): look again
            t3, where = _upstream_t3(cfg, plan['version'])
            if t3 is None:
                raise journal.Refused(_gone(plan['version'], where))
            plan['t3'] = t3
        if plan is None:
            w = ways(cfg, adapter, stuck)[way]
            if not w['ok']:
                raise journal.Refused(f'{way} is not possible now: {w["why"]}')
            plan = {'way': way, **{k: w.get(k) for k in ('version', 't3', 'copy')}}
        if way == 'w1':
            return restore_and_downgrade(run, cfg, adapter, plan['copy'], automatic=automatic,
                                         lose_work_since=lose_work_since, say=say)
        # Behind a W1 that stopped T3 (this run, or the one it reruns, follows a stuck W1): that W1 ran the pre
        # hooks and left the background jobs paused; they stay paused until a back ends ok, so no post hook runs
        # after a failure here.
        held = any(s['step'] == 'stop-service' for r in chain for s in r['steps'])
        # the backstop: its update would restart T3 into a home another server holds
        refuse_foreign(cfg, adapter, f'`t3-golive back --way {way}`', stopped=held)
        with run.step('plan', **plan):
            pass
        if stuck:
            say(f'following the W1 to t3 {stuck["version"]} that is stuck on its verify: {way.upper()} goes to t3 '
                f'{plan["version"]} on the data as that W1 left it; nothing is restored again')
        return _hooked(run, cfg, adapter, True, lambda: _update(run, cfg, adapter, plan['t3'], plan['version'], say),
                       pre=not held, post_on_failure=lambda: not held)


# --- status: read only ---

def _d(value):
    return value if isinstance(value, dict) else {}


def _links(cfg, expected, add, notes):
    """Each `t3` launcher of this home (launchers.py: the recorded ones and upstream's default, symlinks and scripts)
    must run the expected build; a recorded one that is no launcher of this home is noted."""
    found = launchers.found(cfg.home)
    for kind, path, version in found:
        add('t3 link', version == expected, f'{path} -> t3 {version}' + (' (script)' if kind == 'script' else ''))
    try:
        with open(os.path.join(cfg.home, 'runtime', 'launchers'), encoding='utf-8') as f:
            recorded = [line.strip() for line in f if line.strip()]
    except OSError:
        recorded = []
    for path in recorded:
        if launchers.which(cfg.home, path) is None:
            notes.append(f't3 launcher {path}: not a launcher of a runtime of this home')
    if not found:
        notes.append('no t3 launcher of this home found (runtime/launchers, the default bin dir)')


def _report(cfg, adapter, add, notes, runs):
    report, why = live_report(cfg, adapter)
    if report is None:
        return notes.append(why) if 'not a fork build' in why else add('report', False, why)
    db, fork = _d(report.get('database')), _d(report.get('fork'))
    add('report', report.get('ok') is True, 'the live build reads its home cleanly' if report.get('ok') is True
        else '; '.join(str(_d(p).get('message')) for p in report.get('problems') or []) or 'not ok')
    pending, unknown = db.get('pendingMigrations'), db.get('unknownMigrations')
    add('migrations', pending == [] and unknown == [], f'{len(db.get("appliedMigrations") or [])} applied; pending: '
        f'{pending or "none"}; unknown: {unknown or "none"}')
    before = next((_facts(r, 'reportCounts') for r in reversed(runs) if isinstance(_facts(r, 'reportCounts'), dict)),
                  None)
    now = _counts(report)
    if before is None:
        notes.append('no counts from before the switch in the journal to compare with')
    else:
        low = [f'{k}: {now.get(k)} now, {before.get(k)} before' for k in ('projects', 'threads')
               if not (type(now.get(k)) is int and type(before.get(k)) is int and now[k] >= before[k])]
        add('counts', not low, '; '.join(low) or f'projects {now["projects"]}, threads {now["threads"]}: not below '
                                                 'the counts before the switch')
    automatic, button, note = check_mod.update_path(cfg, report)  # #1656: every update a switch
    if note is not None:
        notes.append(note)
    else:
        add('updates through the kit', not (automatic or button),
            automatic or button or f'updateCommand runs {check_mod.stable_update_command()}')
    on = fork.get('featuresOn')
    notes.append(f'fork features on: {live.features_on(fork)}' if on else 'fork features: all off')
    notes.append(f'fork switches: {json.dumps(_d(fork.get("features")), sort_keys=True)}')
    insts = [_d(i) for i in _d(report.get('settings')).get('providerInstances') or []]
    notes.append('provider instances: ' + (', '.join(f'{i.get("id")} ({i.get("driver")}, '
                                                       f'{"on" if i.get("enabled") else "off"})' for i in insts)
                                           or 'none'))


def _rerun_hint(runs):
    """What status says about a back or switch left half-way: what it left and what the next back does."""
    chain = _chain(runs)
    if chain[-1]['command'] == 'switch' and any(
            (s['step'], s['phase']) == ('verify', 'done') and _d(s['data']).get('result') == 'verified'
            for s in chain[-1]['steps']):
        hooks = any((s['step'], s['phase']) == ('post-hooks', 'done') for s in chain[-1]['steps'])
        return (f'the switch verified t3 {_facts(chain[-1], "version")}, so nothing is put back; it stopped after '
                'that (in its prune of old copies, which the next verified switch finishes'
                + (')' if hooks else ', or before its post hooks: background jobs may stay paused until they run)')
                + f'. Then settle: {journal.SETTLE_HINT}')
    named = [r for r in chain if _facts(r, 'way')]
    if not named:
        return ('no way back was begun: take a way back (`t3-golive back` lists the possible ones), or put the home '
                f'right and settle: {journal.SETTLE_HINT}')
    way, version = _facts(named[-1], 'way'), _facts(named[-1], 'version')
    again = f'`t3-golive back --way {way}`'
    if way != 'w1':
        return f'run {again} again: it runs the update to t3 {version} again'
    got, verify, fails = _w1_scan(chain, version)
    if verify:
        said = 'did not pass: T3 may be down' if verify == 'failed' else f'{CUT_OFF}: T3 may be up, coming up or down'
        then = (f'. If t3 {version} does not come up, {MAY_FOLLOW}' if _stuck_w1(runs) else f'; {_not_yet(fails)}')
        return (f'W1 got past its update to t3 {version}, but its last verify {said}, and background jobs stay '
                f'paused. Run {again} again: it only verifies and runs the post hooks (no second restore while the '
                f'service state names that build){then}')
    if got == 'verified':
        return (f'W1 got past its verify (t3 {version} runs and starts at boot); only its post hooks are left: '
                f'background jobs may stay paused until {again} runs them (no second stop or restore while the '
                'service state names that build)')
    if got == 'updated':
        return (f'W1 got past its update to t3 {version}; background jobs stay paused until {again} verifies it and '
                'runs the post hooks (no second restore while the service state names that build)')
    if got == 'stopped':
        return (f'W1 stopped T3: T3 stays stopped and is not started at boot, and background jobs stay paused, until '
                f'{again} ends ok (it finishes the restore and the downgrade)')
    return f'W1 did not stop T3; run {again} again to finish it'


NO_HOLDER = ('none, but a run that stopped and disabled T3 has not ended ok (a reboot ends the kit\'s holder): the '
             'home is free, and a T3 desktop app connected over SSH may start its own server on it while it may be '
             'half-restored; quit or disconnect that app until the same `t3-golive back` ends ok')


def _status(cfg, adapter, add, notes, seen):
    """The checks; returns 'up', 'restarting', 'down' or 'unknown' (the live server goes in seen['server'])."""
    try:
        svc = adapter.service()
    except osadapter.AdapterError as e:
        add('service', False, f'the service manager did not answer: {e}')
        return 'unknown'
    add('service', svc['loaded'] and svc['active'] and svc['enabled'] and check_mod._same_dir(svc['home'], cfg.home),
        f'{osadapter.UNIT} {svc.get("state")}, enabled: {svc["enabled"]}, serves {svc["home"]}')
    holder = handoff.holder_seen(cfg.home, adapter.unit_active)
    if holder is not None:  # #530
        add('home holder', False, holder)
    try:
        runs = journal.read(cfg.state_dir)[0]
    except journal.Damaged as e:  # a journal from a newer kit included
        runs = []
        add('journal', False, str(e))
    else:
        open_run = runs[-1] if runs and journal.needs_settling(runs[-1]) else None
        if holder is None and open_run is not None and not svc['active'] and not svc['enabled']:
            add('home holder', False, NO_HOLDER)  # a reboot ended the holder a W1 or switch left (#530)
        if open_run is None:
            add('journal', True, 'no golive run was left half-way')
        elif open_run['command'] in FOLLOWS:
            add('journal', False, f'{journal.describe(open_run)}; {_rerun_hint(runs)}')
        else:
            add('journal', False, f'{journal.describe(open_run)}; {journal.SETTLE_HINT}')
    expected = next((v for v in map(_verified, reversed(runs)) if v), None)
    try:
        active, pending = live.service_state(cfg.home)
        expected = expected or active
        add('service state', active == expected and not pending, f'names t3 {active}'
            + (f', expected t3 {expected} (the last build a golive run verified; ' + (
                f't3 {active} is the target: `t3-golive switch` checks the live build and records it as verified)'
                if active == cfg.target_version else
                f'if T3 was taken to t3 {active} by hand after a run that went there and it is right, '
                '`t3-golive settle --reason "<what you did>"` records it)') if active != expected else '')
            + (f'; an update to {_d(pending).get("targetVersion")} is pending' if pending else ''))
    except live.NotLive as e:
        add('service state', False, str(e))
    marks = live.markers(cfg.home)
    add('no markers', not marks, ', '.join(marks) or 'no restart, stop or restore marker')
    if marks or svc.get('state') in ('activating', 'deactivating', 'reloading'):
        return 'restarting'
    if not svc['active']:
        return 'down'
    try:
        server = live.live_server(cfg.home, svc['mainPid'])
    except live.NotLive as e:
        add('live server', False, str(e))
        return 'restarting'
    seen['server'] = server
    wrong = launcher_wrong(cfg, svc, expected)
    add('service main process', not wrong, wrong[0] if wrong else
        f'pid {svc["mainPid"]}: t3 {live.service_build(cfg.home, svc["mainPid"]) or "(not a runtime of this home)"}')
    add('live server', server['version'] == expected, f't3 {server["version"]}, pid {server["pid"]}, port '
        f'{server["port"]}' + (f'; expected t3 {expected}' if server['version'] != expected else ''))
    add('http', *live.http_answers(server))
    if web := webfiles.told(cfg.home, server):
        notes.append(web)
    _links(cfg, expected, add, notes)
    _report(cfg, adapter, add, notes, runs)
    return 'up'


def status(cfg, adapter):
    """Read only (it holds the kit's lock shared, like check): (exit code, lines). Exit 0 only when T3 is up and
    every check passed; a golive run holding the lock, a marker or a service starting or stopping read as
    restarting; anything that goes wrong in here is a failed check, never a crash or an OK."""
    checks, notes, verdict, seen = [], [], 'unknown', {}

    def add(name, ok, detail):
        checks.append((bool(ok), name, detail))

    try:
        with journal.lock(cfg.state_dir, 'status', exclusive=False, create=False):
            verdict = _status(cfg, adapter, add, notes, seen)
    except journal.Busy as e:
        add('no golive run', False, f'{e}: T3 may be stopping or restarting')
        verdict = 'restarting'
    except Exception as e:
        add('status ran', False, f'{type(e).__name__}: {e}')
    try:
        for folder, m in copies(cfg):
            notes.append(f'copy {folder}: taken {m.get("createdAt")} under t3 {m.get("liveVersion")}, '
                         f'{(m.get("bytes") or 0) / MB:.1f} MB')
        notes += [f'incomplete copy (never used) {f}: {b / MB:.1f} MB' for f, b in
                  coldcopy.incomplete_copies(cfg.backup_dir)]
        notes += [f'removal stopped half-way (never used; the next verified switch finishes it) {f}' for f in
                  coldcopy.leftovers(cfg.backup_dir)]
        notes += [f'kept by a restore {f}: {b / MB:.1f} MB' for f, b in coldcopy.kept_files(cfg.home)]
        for v, f, b, why in keptruntime.listing(cfg):
            notes.append(f'kept runtime of t3 {v} (for W1) {f}: {b / MB:.1f} MB' + (f'; NOT usable: {why}' if why
                                                                                     else ''))
            if why and EXACT_VERSION.match(v):  # present but damaged: W1's safety net is gone
                add('way back W1', False, f'not available: the kept runtime of t3 {v} is damaged: {why}')
    except Exception as e:  # a hand-edited manifest included: a note, never a crash
        notes.append(f'the copies cannot be listed: {type(e).__name__}: {e}')
    ok = verdict == 'up' and all(c[0] for c in checks)
    failed = ', '.join(name for good, name, _ in checks if not good)
    server = seen.get('server') or {}
    on = f': t3 {server.get("version")} (pid {server.get("pid")}, port {server.get("port")})'
    head = {'up': 'T3 is up' + (on if ok else f' but not right ({failed}){on}'),
            'restarting': f'T3 is restarting or starting ({failed})', 'down': f'T3 is DOWN ({failed or "stopped"})',
            'unknown': f'T3 state unknown ({failed})'}[verdict]
    lines = [head] + [f'{"ok  " if good else "FAIL"}  {name}: {detail}' for good, name, detail in checks]
    return (0 if ok else 1), lines + [f'note  {n}' for n in notes] + [
        f'note  a verified switch keeps the newest {cfg.keep_copies} known-good copies (keepCopies) and removes older '
        'ones; the kit deletes no incomplete copy, kept file or kept runtime']


def main(args, cfg, adapter, out=sys.stdout, err=sys.stderr):
    if args.command == 'status':
        code, lines = status(cfg, adapter)
        print('\n'.join(lines), file=out)
        return code
    if args.way is None:
        runs, unread = [], None
        try:  # read only, like status: what a back or switch left half-way decides what may follow it
            with journal.lock(cfg.state_dir, 'back', exclusive=False, create=False):
                runs = journal.read(cfg.state_dir)[0]
        except (journal.Busy, journal.Damaged) as e:
            unread = e
        for way, w in possible(cfg, adapter, runs).items():
            print(f'{way.upper()} {"possible" if w["ok"] else "not possible"}: {w["why"]}', file=out)
        if runs and journal.needs_settling(runs[-1]) and runs[-1]['command'] in FOLLOWS:
            print(f'Left half-way: {journal.describe(runs[-1])}; {_rerun_hint(runs)}', file=out)
        if unread:
            print(f'The journal was not read ({unread}): what a run left half-way is not counted in here; see '
                  '`t3-golive status`', file=out)
        print('Take one with: t3-golive back --way w1|w2|w3 (W1 also needs --lose-work-since <the copy\'s time>)',
              file=out)
        return 0
    if not args.here:
        unit = f't3-golive-back-{coldcopy._stamp().lower()}'
        argv = [coldcopy.KIT_BIN, 'back', '--way', args.way, '--here'] + (
            ['--lose-work-since', args.lose_work_since] if args.lose_work_since else [])
        try:
            adapter.run_detached(unit, argv)
        except osadapter.AdapterError as e:
            print(f't3-golive: {e}', file=err)
            return 1
        print(f'started detached as {unit}. Follow it with: journalctl --user -u {unit} -f; then t3-golive status'
              + ('. If it is stopped or fails after it stopped T3, T3 stays stopped and is not started at boot, and '
                 'background jobs stay paused, until the same back is run again and ends ok' if args.way == 'w1'
                 else ''), file=out)
        return 0
    if adapter.inside_service():
        print(f't3-golive: this runs inside {osadapter.UNIT}; stopping it would kill this back half-way. Run '
              '`t3-golive back` without --here (it runs detached).', file=err)
        return 1
    try:
        result = run_back(cfg, adapter, args.way, lose_work_since=args.lose_work_since,
                          say=lambda line: print(line, file=out, flush=True))
    except journal.Refused as e:
        print(f'Refused: {e}', file=err)
        return 1
    except (journal.Busy, journal.Unfinished, journal.Damaged) as e:
        print(f't3-golive: {e}', file=err)
        return 1
    except Exception as e:
        notes = ''.join(f'\n{n}' for n in getattr(e, '__notes__', ()))
        print(f't3-golive: back failed: {type(e).__name__}: {e}{notes}\nRun the same `t3-golive back` again: it '
              'finishes where this one stopped. `t3-golive status` says where T3 is.', file=err)
        return 1
    print('nothing to do' if result.get('nothing') else f'back on t3 {result["version"]}, verified', file=out)
    return 0
