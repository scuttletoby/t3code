"""`t3-golive switch`: move the live T3 home to the staged target build (design 4.4), `verify` it (4.5), and go
back on its own (W1, 4.6) when verify fails or runs out of time.

The build that runs is the one the rehearsal ran: the switch installs the staged archive itself (its sha256 must be
the one `rehearse` journalled; the files are checked against it again after the copy into the home), so upstream's
`t3 update` finds the target already installed and never downloads it; verify ends by checking that the runtime the
server runs is still byte for byte that archive. Before any stop it keeps the old build's runtime outside the home
(keptruntime.keep: the update prunes it); the way back is #397's W1, back.restore_and_downgrade(automatic=True).

A guard (a second detached unit, `t3-golive switch-guard --run <id> --wait`, plus a timer that runs it again without
--wait) takes the kit lock for recovery only after a switch was killed (no end line): it finishes what the
journal says (the old build started again, or W1 once), runs the post hooks, and ends the run "failed". It never
repeats a way back that ran: once W1 stopped T3, T3 stays stopped and is not started at boot until `t3-golive back
--way w1` ends ok (#397's W1 contract). A reboot ends both units: the guard step journals the boot, and a guard run
by hand on a later boot runs W1 only with --lose-work-since (the target may have served work since); else `t3-golive
back` by hand.

From the guard step on, SIGINT (Ctrl-C), SIGTERM and SIGHUP never end the run half-way: each is noted, the run stops
at its next step and puts T3 back itself (_Stops). An interrupt that still gets through (it is not an Exception)
leaves no end line, as a kill does, so the guard acts on it. `--here` runs only inside the kit's own switch unit,
which gives a stop time to put T3 back; the `t3` children die with the run (live.run_t3).

Every change is made inside a journalled step (journal.py); the refusals all come first.
"""
import contextlib, datetime, errno, fcntl, functools, hashlib, http.client, json, math, os, queue, re, shutil, signal, sys, \
    threading, time

from golive import back as back_mod, check as check_mod, coldcopy, handoff, journal, keptruntime, live, osadapter, \
    prune, rehearse as rehearse_mod, space, stage as stage_mod
from golive import barrier, launchers, pause, strays, webfiles
from golive.config import EXACT_VERSION

MIN_LIMIT = 600     # verify's time limit: 3 x the rehearsal's time, at least this (seconds)
GUARD_MARGIN = 600  # the guard timer fires this long after the latest the run should have ended
FINAL = {'verify': 'verified', 'rolled-back': 'rolled back', 'back-start': 'old build runs'}
INSTALL = '.golive-install-'  # not a version name: upstream's install and prune pass it by
MB = coldcopy.MB
UPDATE_ENV = live.T3_ENV  # the update runs with this environment only (live.run_t3)
BOOT_ID = '/proc/sys/kernel/random/boot_id'
STOP_SIGNALS = ('SIGINT', 'SIGTERM', 'SIGHUP')
SWITCH_UNIT = re.compile(r'^t3-golive-switch-[0-9a-z]+\.service$')  # main_switch's unit name, not the guard's
ROLLOUT_UNIT = re.compile(r'^t3-golive-rollout-[0-9a-z]+\.service$')
ROLLOUT_LOCK = 'rollout.lock'
W1_HOLDS = ('T3 stays stopped and is not started at boot, and background jobs stay paused (on purpose: the home may '
            'be half-restored), until `t3-golive back --way w1` ends ok; `t3-golive status` says where it stopped')


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def _t3(binary, args, timeout):
    """(exit code, output) of a t3 build run directly (never from PATH), with the fixed environment only; the child
    dies with the run (live.run_t3). Tests replace it."""
    code, out, err = live.run_t3([binary, *args], timeout)
    return (-1 if code is None else code), out + err


class Interrupted(RuntimeError):
    """A noted SIGINT, SIGTERM or SIGHUP stopped the switch at its next step (it then puts T3 back)."""


class _Stops:
    """From the guard step on: SIGINT, SIGTERM and SIGHUP are noted (and said on stderr), never raised, so the run
    finishes the step it is in, stops at its next one and puts T3 back. The old handlers come back on exit. Outside
    the main thread no handler can be set: journal.Run.hold_end then keeps such a run open for its guard."""

    def __init__(self):
        self.got, self._old = [], {}

    def __enter__(self):
        for name in STOP_SIGNALS:
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                self._old[sig] = signal.signal(sig, self._note)
            except ValueError:  # not the main thread
                break
        return self

    def __exit__(self, *exc):
        for sig, old in self._old.items():
            signal.signal(sig, signal.SIG_DFL if old is None else old)
        return False

    def _note(self, signum, frame):
        name = signal.Signals(signum).name
        self.got.append(name)
        try:
            os.write(2, f't3-golive: {name}: the switch stops at its next step and puts T3 back first\n'.encode())
        except OSError:
            pass

    def names(self, since=0):
        return ', '.join(dict.fromkeys(self.got[since:]))

    def check(self):
        if self.got:
            raise Interrupted(f'stopped by {self.names()}')


def _boot_id():
    """This boot's id (Linux), or None when it cannot be read."""
    try:
        with open(BOOT_ID, encoding='utf-8') as f:
            return f.read().strip() or None
    except OSError:
        return None


def _report(binary, home):
    return live.fork_report(back_mod.T3_STUB or binary, home)


def passed_rehearsal(cfg, from_version, target_sha):
    """The record of the last `rehearse` run if it passed for this target build (the staged archive's sha256) and
    from-version and is fresh; Refused otherwise. It reads the record `rehearse` (go-live PR 5) writes: the run ends
    "ok" and its step "result" is done with {fromVersion, targetVersion, targetSha256: the staged archive it ran,
    migrations: the ids the target runs, migrateSeconds, readySeconds: how long the target took to migrate and get
    ready on the clone}. The returned record adds `seconds`, their sum rounded up."""
    runs, _ = journal.read(cfg.state_dir)
    tried = [r for r in runs if r['command'] == 'rehearse']
    if not tried:
        raise journal.Refused('no rehearsal in the journal: run `t3-golive rehearse` first')
    last = tried[-1]
    data = next((s['data'] for s in last['steps'] if (s['step'], s['phase']) == ('result', 'done')), None)
    if not (last['end'] and last['end']['result'] == 'ok' and isinstance(data, dict)):
        raise journal.Refused(f'the last rehearsal (began {last["began"]}) did not pass: rehearse again')
    if data.get('targetVersion') != cfg.target_version:
        raise journal.Refused(f'the last rehearsal was for another target ({data.get("targetVersion")}): rehearse '
                              f'{cfg.target_version}')
    if data.get('targetSha256') != target_sha:
        raise journal.Refused(f'the last rehearsal ran another build of {cfg.target_version} (staged archive sha256 '
                              f'{data.get("targetSha256")}, staged now {target_sha}): rehearse again')
    if data.get('fromVersion') != from_version:
        raise journal.Refused(f'the last rehearsal moved t3 {data.get("fromVersion")}, the live T3 runs '
                              f'{from_version}: rehearse again')
    ended = datetime.datetime.strptime(last['end']['at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc)
    age = _utcnow() - ended
    if age < datetime.timedelta(0):
        raise journal.Refused(f'the last rehearsal ended {last["end"]["at"]}, after the clock\'s now: check the clock, '
                              'then rehearse again')
    if age > datetime.timedelta(hours=cfg.rehearsal_max_age_hours):
        raise journal.Refused(f'the last rehearsal ({last["end"]["at"]}) is too old (rehearsalMaxAgeHours '
                              f'{cfg.rehearsal_max_age_hours}): rehearse again')
    took = [data.get('migrateSeconds'), data.get('readySeconds')]
    if not (isinstance(data.get('migrations'), list)
            and all(type(t) in (int, float) and 0 <= t < float('inf') for t in took)):
        raise journal.Refused('the rehearsal record has no migration list or time: rehearse again')
    return dict(data, seconds=math.ceil(sum(took)))


def failed_rehearsal(cfg, target_sha):
    """Why the staged build (archive sha256 target_sha) may not go without a passed rehearsal even when no migration
    would run (live.rehearsal_needed), or None: the last rehearsal that ran it did not pass (it did not start, the
    counts differed). A pass that is only stale or from another live version does not stop it. A rehearsal refused
    before its first step ran no build; a failed one that does not name its build (an older kit's) counts when last."""
    runs, _ = journal.read(cfg.state_dir)
    tried = [r for r in runs if r['command'] == 'rehearse' and r['steps']]
    for n, run in enumerate(reversed(tried)):
        data = next((s['data'] for s in run['steps'] if (s['step'], s['phase']) == ('result', 'done')), None)
        passed = bool(run['end'] and run['end']['result'] == 'ok' and isinstance(data, dict))
        if not passed:
            data = next((s['data'] for s in run['steps'] if (s['step'], s['phase']) == ('clone', 'started')), None)
        sha = (data or {}).get('targetSha256')
        if sha == target_sha or (sha is None and not passed and n == 0):
            return None if passed else (f'the last rehearsal of this build (began {run["began"]}) did not pass: '
                                        f'{(run["end"] or {}).get("detail") or "it never ended"}; rehearse again')
    return None


def _repoint(run, home, version):
    """Point every `t3` launcher of this home at `version` (launchers.py: symlinks and upstream's scripts)."""
    run.require_step('repoint the t3 links')
    return launchers.repoint(home, version)


def _identity(cfg, archive, sha):
    """[] when the home's runtime of the target holds exactly the staged archive the rehearsal ran (sha), and
    upstream's .install-complete; else what differs."""
    runtime = keptruntime.runtime_dir(cfg.home, cfg.target_version)
    try:
        got = live.runtime_matches(archive, runtime, extra_ok=(keptruntime.SENTINEL,))
    except live.NotLive as e:
        return [f'the installed target is not the rehearsed build: {e}']
    if got != sha:
        return [f'{archive} is not the rehearsed build any more (sha256 {got}, rehearsed {sha})']
    if keptruntime.installed_t3(cfg.home, cfg.target_version) is None:
        return [f'{runtime} is not a whole runtime (.install-complete)']
    return []


def _runtime_sum(runtime):
    """sha256 of a runtime folder's entries (path, kind, content sha256 or link target; upstream's .install-complete
    left out): what install-target journals after it checked the folder against the rehearsed archive."""
    rows = [[e['path'], e['kind'], e.get('sha256', e.get('target'))] for e in keptruntime._entries(runtime)
            if e['path'] != keptruntime.SENTINEL]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def _installed_changed(cfg, version, build):
    """[] when the home's runtime of `version` is still what install-target checked (build: its record
    {'runtime', 'runtimeSha256'}), else what differs. Nothing in the run can make it right again."""
    runtime = keptruntime.runtime_dir(cfg.home, version)
    if keptruntime.installed_t3(cfg.home, version) is None:
        return [f'{runtime} is not a whole runtime (.install-complete)']
    try:
        got = _runtime_sum(runtime)
    except (OSError, ValueError) as e:
        return [f'the installed target is not the rehearsed build any more: {e}']
    if got != build.get('runtimeSha256'):
        return [f'the installed target is not the rehearsed build any more: {runtime} changed since install-target '
                'checked it against the rehearsed archive']
    return []


def _look(cfg, adapter, version, before, binary, build=None):
    """What is wrong with the live T3 now ([] when nothing): design 4.5, for `version`. The migrations must all have
    run, the counts must not shrink from the stopped home's before the update, the provider instances and the fork
    features on must be those, and (build=install-target's record) the server must run the build install-target
    checked, byte for byte."""
    try:
        svc = adapter.service()
        if not svc['active']:
            return [f'{osadapter.UNIT} is not active']
        server = live.live_server(cfg.home, svc['mainPid'])
        active, pending = live.service_state(cfg.home)
    except (live.NotLive, osadapter.AdapterError) as e:
        return [str(e)]
    said = [f'the server runs t3 {server["version"]}'] if server['version'] != version else []
    said += back_mod.launcher_wrong(cfg, svc, version)
    if active != version or pending:
        said.append(f'the service state names t3 {active}{" with an update pending" if pending else ""}')
    said += [f'marker {m}' for m in live.markers(cfg.home)]
    ok, http = live.http_answers(server)
    said += [] if ok else [f'no HTTP answer: {http}']
    said += [f'the t3 {kind} {p} points at t3 {at}' for kind, p, at in launchers.found(cfg.home) if at != version]
    if said:
        return said
    try:
        report = _report(binary, cfg.home)
    except live.NotLive as e:
        return [f'report: {e}']
    db = report.get('database') if isinstance(report.get('database'), dict) else {}
    if db.get('pendingMigrations') != []:
        said.append(f'pending migrations {db.get("pendingMigrations")}, expected []')
    counts = db.get('counts') if isinstance(db.get('counts'), dict) else {}
    said += [f'{k}: {before["counts"].get(k)} before, {counts.get(k)} now' for k in live.COUNTS
             if not (type(counts.get(k)) is int and counts[k] >= before['counts'][k])]
    fork = report.get('fork') if isinstance(report.get('fork'), dict) else {}
    now = live.features_state(fork)
    if now != before['features']:
        said.append(f'fork features: {live.features_differ(before["features"], now, "before the switch", "now")}')
    if check_mod.providers_sum(report) != before['providers']:
        said.append('the provider instances differ from before the switch')
    if report.get('ok') is not True:
        said.append('the report is not ok')
    changed = check_mod.server_changed(cfg, adapter, server)
    said += [changed] if changed else []
    if not said and build is not None:
        said += _installed_changed(cfg, version, build)
    return said


def verify(cfg, adapter, version, before, seconds, build=None, stops=None, old_pid=None, strays_watch=None):
    """Look until all of design 4.5 holds or `seconds` pass: (True, facts) or (False, {'problems', 'foreign'?}).
    build: install-target's record; the installed runtime is checked against it first and once all else holds, and a
    mismatch fails at once (it cannot heal). stops: the run's _Stops; a noted signal fails at once. old_pid: the
    server the switch stopped (still exiting, it is no foreign server). A server the boot service did not start that
    holds the home fails it within handoff.FOREIGN_GRACE ('foreign': that server). strays_watch: the run's strays.Watch;
    once it stopped too many strays, verify fails."""
    binary = keptruntime.home_t3(cfg.home, version)  # the installed target: build= checks it is that build
    wrong = _installed_changed(cfg, version, build) if build is not None else []
    if wrong:
        return False, {'problems': wrong}
    end, watch = time.monotonic() + seconds, handoff.ForeignWatch(cfg.home, old_pid)
    while True:
        if stops is not None and stops.got:
            return False, {'problems': [f'stopped by {stops.names()}']}
        if strays_watch is not None and strays_watch.too_many:
            return False, {'problems': [strays_watch.why()]}
        said = _look(cfg, adapter, version, before, binary)
        if not said:
            wrong = _installed_changed(cfg, version, build) if build is not None else []
            return (False, {'problems': wrong}) if wrong else (True, {'version': version})
        found = watch.check(adapter.service())  # the backstop: no use waiting for a home another server holds
        if found is not None:
            return False, {'problems': [handoff.described(found)] + said[:7], 'foreign': found}
        if time.monotonic() >= end:
            return False, {'problems': said[:8]}
        time.sleep(coldcopy.POLL)


def _extra_sources(cfg, unit_path):
    sources = [(os.path.join(cfg.home, 'runtime', 'service-state.json'), 'runtime/service-state.json')]
    if unit_path:
        sources.append((unit_path, f'unit/{os.path.basename(unit_path)}'))
    return sources


def _extra_bytes(cfg, adapter):
    try:
        return sum(os.path.getsize(src) for src, _ in _extra_sources(cfg, adapter.service()['unitPath']))
    except (OSError, osadapter.AdapterError) as e:
        raise journal.Refused(f'cannot size the service files for the switch copy: {e}') from None


def _copy_extras(cfg, unit_path, dest, deadline, reserve):
    """Into dest/extra: service-state.json and the unit file, entries hashed (the old runtime is kept by
    keptruntime.keep, outside the copy)."""
    sources = [(src, rel, os.path.getsize(src)) for src, rel in _extra_sources(cfg, unit_path)]
    remaining = reserve + sum(size for _, _, size in sources)
    entries = []
    for src, rel, expected in sources:
        out = os.path.join(dest, 'extra', rel)
        os.makedirs(os.path.dirname(out), 0o700, exist_ok=True)
        size, digest = coldcopy._copy_file(src, out, deadline, 0o600, remaining, expected)
        remaining -= expected
        entries.append({'path': rel, 'from': src, 'bytes': size, 'sha256': digest})
    return entries


def _tree_bytes(path):
    return sum(os.lstat(os.path.join(d, n)).st_size for d, _, names in os.walk(path) for n in names)


def _growth(rehearsal, db_bytes):
    growth = (rehearsal or {}).get('bytesGrown')
    if type(growth) is not int or growth <= 0:
        return 0
    then = rehearsal.get('databaseBytes')
    return math.ceil(growth * db_bytes / then) if type(then) is int and 0 < then < db_bytes else growth


def _switch_costs(
    cfg,
    copy_bytes,
    keep_bytes,
    install_bytes,
    reflink,
    extras,
    has_migrations,
    rehearsal,
    *,
    copying=False,
    before_rehearsal=False,
):
    """Charge each write to its destination. The home, userdata and runtime can all be on different disks."""
    copy = 0 if copying else coldcopy.copy_cost(copy_bytes, reflink)
    label = 'reflink overhead' if reflink else 'switch rollback copy'
    items = [
        (cfg.backup_dir, copy + extras, f'{label} and service files {(copy + extras) // MB} MB'),
        (cfg.state_dir, keep_bytes, f'kept old runtime {keep_bytes // MB} MB'),
        (os.path.join(cfg.home, 'runtime', 'versions'), install_bytes, f'target runtime {install_bytes // MB} MB'),
    ]
    data = os.path.join(cfg.home, 'userdata')
    kept = copy_bytes
    try:
        kept += os.lstat(os.path.join(data, live.DATABASE + '-shm')).st_size
    except FileNotFoundError:
        pass
    if has_migrations:
        db = live.database_bytes(cfg.home) or copy_bytes
        writes = space.start(db)[:2] if reflink and before_rehearsal else space.measured(rehearsal, db)
        growth = _growth(rehearsal, db)
        if reflink:
            kept += growth  # shared blocks, but the overhead is based on the larger file
        # Migration scratch is gone by W1. Growth remains in the home and also in a plain kept copy.
        persistent = growth if reflink else 2 * growth
        if persistent > writes[0]:
            writes = persistent, f'migration growth {growth // MB} MB in live and kept data'
        items.append((data, *writes))
    back = coldcopy.restore_cost(copy_bytes, kept, reflink)
    items.append((data, back, f'way back {back // MB} MB'))
    return items


def _check_space(cfg, peaks, purpose=''):
    """Check each disk's largest peak including one floor. Return what must stay free on the backup disk."""
    need = {}
    for peak in peaks:
        disks = {}
        for folder, size, label in peak:
            path = coldcopy._existing(folder)
            dev = coldcopy._device(path)
            if dev not in disks:
                fl, fl_why = coldcopy.floor_bytes(cfg, path)
                disks[dev] = [path, fl, fl_why, []]
            disks[dev][1] += size
            disks[dev][3].append(label)
        for dev, disk in disks.items():
            need[dev] = max(need.get(dev, disk), disk, key=lambda d: d[1])
    for path, want, fl_why, what in need.values():
        free = coldcopy._free_bytes(path)
        if free < want:
            raise journal.Refused(
                f'{path}: {free // MB} MB free, needs {want // MB} MB{purpose} '
                f'({", ".join(what)}, {fl_why}); nothing was changed'
            )
    return need[coldcopy._device(coldcopy._existing(cfg.backup_dir))][1]


def _disk(cfg, copy_bytes, keep_bytes, install_bytes, *, has_migrations=True, reflink=None, rehearsal=None, extras=0):
    if reflink is None:
        reflink = coldcopy.supports_reflink(os.path.join(cfg.home, 'userdata'), cfg.backup_dir)

    def costs(total, kept=False, copying=False):
        return _switch_costs(
            cfg,
            total,
            0 if kept else keep_bytes,
            install_bytes,
            reflink,
            extras,
            has_migrations,
            rehearsal,
            copying=copying,
        )

    def reserve(total, kept=False):
        # The writer budgets its own remaining files. The runtime has already been kept at the stop.
        return _check_space(cfg, [costs(total, kept, copying=True)])

    _check_space(cfg, [costs(copy_bytes)])
    return reserve


def _install_target(run, cfg, archive, sha):
    """Inside a step: put the staged runtime into <home>/runtime/versions/<target>/ as upstream's install leaves it
    (the archive's files and .install-complete naming the version), so the update finds it installed and downloads
    nothing. Copied to a staging folder first, checked against the archive (sha) there, renamed into place whole.
    A target folder already there is used when it is that build, else set aside, never deleted. Safe to run again."""
    run.require_step('install the target build')
    v = cfg.target_version
    target, versions = keptruntime.runtime_dir(cfg.home, v), os.path.join(cfg.home, 'runtime', 'versions')
    if os.path.isdir(target) and not os.path.islink(target) and not _identity(cfg, archive, sha):
        return {'runtime': target, 'installed': False, 'runtimeSha256': _runtime_sum(target)}
    staging = os.path.join(versions, f'{INSTALL}{v}')
    if os.path.lexists(staging):  # this kit's own unfinished copy from an install that was stopped
        shutil.rmtree(staging)
    src = os.path.join(cfg.stage_dir, v)
    keptruntime._copy_tree(src, staging, keptruntime._entries(src))
    with open(os.path.join(staging, keptruntime.SENTINEL), 'w', encoding='utf-8') as f:
        f.write(f'{v}\n')
        f.flush()
        os.fsync(f.fileno())
    os.chmod(staging, 0o755)
    try:
        got = live.runtime_matches(archive, staging, extra_ok=(keptruntime.SENTINEL,))
    except live.NotLive as e:
        raise RuntimeError(f'the copy of the staged target does not match its archive: {e}') from None
    if got != sha:
        raise RuntimeError(f'{archive} changed since the rehearsal (sha256 {got}, rehearsed {sha}): not installed')
    facts = {'runtime': target, 'installed': True}
    if os.path.lexists(target):
        if webfiles.ours(target):  # this release's web files, live before the whole of it: no runtime to keep
            webfiles.aside(run, cfg.home, v)
        else:
            aside = os.path.join(versions, f'.golive-aside-{v}-{keptruntime._stamp()}')
            os.rename(target, aside)
            facts['setAside'] = aside
    os.rename(staging, target)
    keptruntime._fsync_dir(versions)
    facts['runtimeSha256'] = _runtime_sum(target)
    if _identity(cfg, archive, sha):
        raise RuntimeError(f'{target} is not the rehearsed build after the install: {_identity(cfg, archive, sha)}')
    return facts


def _update(cfg, adapter, binary, version, timeout):
    """`t3 update` restarts the service itself; the kit's owner lock goes to its new launcher (handoff.py)."""
    def update():
        code, out = _t3(binary, ['update', version, '--base-dir', cfg.home, '--yes'], timeout)
        if code != 0:
            raise RuntimeError(f'{binary} update {version} exited {code}: {out.strip()[-300:]}')
        if not adapter.service()['active']:
            adapter.start()
    handoff.starting(cfg.home, update, version, adapter.service)


def _started(steps):
    return {s['step'] for s in steps if s['phase'] == 'started'}


def w1_holds(steps):
    """True when a W1 in these steps stopped T3 and did not end ok: T3 stays stopped and disabled, and the jobs
    paused, until `t3-golive back --way w1` ends ok (#397's W1 contract)."""
    done = {s['step'] for s in steps if s['phase'] == 'done'}
    return 'stop-service' in _started(steps) and 'rolled-back' not in done


def _put_back(run, cfg, adapter, steps, say, lose_work_since=None):
    """After a failed or killed switch: what its journal says it got to decides. Its update started: W1, once
    (back.restore_and_downgrade: automatic, or by hand with lose_work_since); never again once a W1 stopped T3,
    unless that W1 got past its own update: then it is only verified again and recorded. Stopped before the update:
    start the old build again (nothing in the home was changed but the target's runtime folder). Returns what was
    done, or None when T3 was never stopped."""
    rec = next((s['data'] for s in steps if (s['step'], s['phase']) == ('stopping', 'started')), None)
    if rec is None:
        return None
    started = _started(steps)
    if 'stop-service' in started:
        got = back_mod._w1_got([{'steps': steps}], rec['version'])
        if got not in ('updated', 'verified'):
            raise RuntimeError(f'the way back W1 already stopped T3 in this run and did not end ok, so it is not run '
                               f'again from here: {W1_HOLDS}')
        say(f'the way back W1 got past its {"verify" if got == "verified" else "update"}: verifying t3 '
            f'{rec["version"]} again (no second stop or restore)')
        try:
            again = back_mod._verify(run, cfg, adapter, rec['version'], 0, say)
        except Exception as e:
            e.add_note(f't3 {rec["version"]} is still not verified; {back_mod._follow_note(cfg, rec["version"])}')
            raise
        with run.step('rolled-back', version=again['version'], copy=rec['copy']) as facts:
            facts.update(version=again['version'], pid=again['pid'], result=FINAL['rolled-back'])
        return f'rolled back to t3 {again["version"]} from {rec["copy"]} (its W1 had got past its {got})'
    if 'update' in started:  # the forward update (a W1 plan comes only after it)
        say(f'going back to t3 {rec["version"]} (W1: restore {rec["copy"]}, then downgrade)')
        try:
            got = back_mod.restore_and_downgrade(run, cfg, adapter, rec['copy'], automatic=lose_work_since is None,
                                                 lose_work_since=lose_work_since, hooks=False, say=say)
        except journal.Refused as e:
            if getattr(e, 'foreign', None) is None:
                raise
            raise HomeHeld(_home_held(cfg, rec, e.foreign)) from None
        with run.step('rolled-back', version=got['version'], copy=rec['copy']) as facts:
            facts.update(version=got['version'], pid=got['pid'], result=FINAL['rolled-back'])
        return f'rolled back to t3 {got["version"]} from {rec["copy"]}'
    with run.step('back-start') as facts:
        stopped = not adapter.service()['active']  # active: the stop never happened, the old server still runs
        if stopped:
            handoff.starting(cfg.home, adapter.start, rec['version'], adapter.service)
        again = coldcopy._wait_started(cfg, adapter, rec['version'], rec['pid'] if stopped else None)
        facts.update(version=again['version'], pid=again['pid'], result=FINAL['back-start'],
                     **handoff.served(cfg.home))
    return f'started t3 {again["version"]} again; nothing it reads was changed'


class HomeHeld(RuntimeError):
    """The switch's way back W1 was refused (nothing changed) because a server the boot service did not start holds
    the home: the message says where T3 stands and what to do."""


def _home_held(cfg, rec, found):
    """Where T3 stands when the backstop stopped the switch and W1 refused to restore under that server."""
    try:
        at = coldcopy.read_manifest(rec['copy'], cfg.home)['createdAt']
    except Exception:
        at = '<the copy\'s time, as `t3-golive back` prints it>'
    then = (f'`t3-golive back --way w1 --lose-work-since {at}` to go back to t3 {rec["version"]} (do not just restart '
            f'the service: it runs t3 {cfg.target_version}, never verified; once that server is gone the service may '
            f'start it by itself, and W1 stops it again); `t3-golive status` says where T3 is')
    return (f'the way back W1 was refused too (it restores nothing under a server it cannot stop), so nothing was put '
            f'back: t3 {cfg.target_version} is installed and its service waits for the home, never verified, and the '
            f'copy {rec["copy"]} is kept; {handoff.remedy(found, then)}')


def final(run):
    """True when a switch run needs no putting back: it ended ok or refused, was settled, or its journal says
    "verified", "rolled back" or that the old build runs again."""
    if run['settled'] is not None or (run['end'] and run['end']['result'] in ('ok', 'refused')):
        return True
    return any(s['phase'] == 'done' and s['step'] in FINAL and (s['data'] or {}).get('result') == FINAL[s['step']]
               for s in run['steps'])


def guard_after(cfg, limit):
    """When the guard's timer fires, in seconds from the guard step: after the latest the run can end (each wait
    it has at its longest; the restore and the copy have the copy's limit), plus a margin. The timer's guard waits
    for the kit's lock, so a run still going then is waited for, never acted on."""
    hooks = (len(cfg.pre_hooks) + len(cfg.post_hooks)) * coldcopy.HOOK_TIMEOUT
    forward = (2 * coldcopy.STOP_WAIT + cfg.stop_limit_seconds + live.REPORT_TIMEOUT + coldcopy.HOOK_TIMEOUT
               + 2 * limit)
    way_back = coldcopy.STOP_WAIT + cfg.stop_limit_seconds + back_mod.UPDATE_TIMEOUT + coldcopy.START_WAIT
    return hooks + forward + way_back + GUARD_MARGIN


def stop_grace(cfg):
    """How long a stop of the switch's unit waits (TimeoutStopSec) before it kills it: the run, told by SIGTERM,
    finishes its step and puts T3 back (W1 at its longest). Past it the unit is killed, the run has no end line,
    and the guard (its own unit) acts."""
    return guard_after(cfg, MIN_LIMIT)


def _blind(cfg, adapter, server):
    """handoff.handover_blind for a switch: after the stop it starts the target, or the old build on its way back,
    or, after an update caught at the stop, whatever build the service state names then (#580)."""
    return handoff.handover_blind(cfg.home, [cfg.target_version, server['version'], handoff.ANY_BUILD],
                                  server['version'], adapter.service)


def _prechecks(cfg, adapter, owner_says_go, say, run, ssh_clients_ok=False):
    """Every refusal before the first step. Returns what the switch needs."""
    code, result = check_mod.run_check(cfg, adapter, own_run=run, ssh_clients_ok=ssh_clients_ok)
    if result.get('moveNeedsTarget') and code == 0:  # follow mode, no --target, the pin behind the live build (#2622)
        raise journal.Refused(f'{result["moveNeedsTarget"]}; nothing was changed')
    if code == 0 and result.get('nothing') == 'already-on-target':
        return None
    if code != 0 or result.get('nothing'):
        raise journal.Refused('; '.join([f'{c["name"]}: {c["detail"]}' for c in result['checks']
                                         if not c['ok']] + result['info']) or 'check refused')
    server = result['live']
    counts = result.get('counts')
    if not (isinstance(counts, dict) and all(type(counts.get(k)) is int for k in live.COUNTS)):
        raise journal.Refused(f'the live report gave no counts ({counts}): the switch cannot tell what it must keep; '
                              'nothing was changed')
    try:
        binary, sha = live.staged_build(cfg.stage_dir, cfg.target_version)
        archive = live.staged_archive(cfg.stage_dir, cfg.target_version)[0]
    except live.NotLive as e:
        raise journal.Refused(f'{e}; nothing was changed') from None
    if not isinstance(result.get('features'), dict):
        raise journal.Refused('the check gave no list of the fork features: the switch cannot tell what it must '
                              'keep; nothing was changed')
    try:
        rehearsal = passed_rehearsal(cfg, server['version'], sha)
    except journal.Refused:
        need_reh, mig_reason = live.rehearsal_needed(server['binary'], binary, result.get('pendingMigrations'))
        if need_reh:
            raise
        failed = failed_rehearsal(cfg, sha)
        if failed is not None:
            raise journal.Refused(failed) from None
        say(f'rehearsal skipped: {mig_reason}')
        rehearsal = {'migrations': [], 'seconds': 0, 'skipped': True, 'reason': mig_reason}
    if result.get('pendingMigrations') != rehearsal['migrations']:
        raise journal.Refused(f'the target would run migrations {result.get("pendingMigrations")}, the '
                              f'rehearsal ran {rehearsal["migrations"]}: rehearse again')
    # and whether the kit can tell the new launcher after the stop: before the wait, a kept runtime, the guard and the
    # pre hooks, so a refusal touches nothing and waits for nothing (#580)
    why = coldcopy._home_problem(cfg) or _blind(cfg, adapter, server)
    if why is not None:
        raise journal.Refused(f'{why}; nothing was changed')
    try:
        keep_bytes = keptruntime.plan_keep(cfg, server['version'], coldcopy.floor_bytes(cfg, cfg.state_dir)[0])
    except ValueError as e:
        raise journal.Refused(f'{e}; nothing was changed') from None
    install_bytes = _tree_bytes(os.path.join(cfg.stage_dir, cfg.target_version))
    has_migs = bool(rehearsal['migrations'])
    extras = _extra_bytes(cfg, adapter)
    reserve = _disk(cfg, coldcopy._plan_total(cfg), keep_bytes, install_bytes,
                    has_migrations=has_migs, rehearsal=rehearsal, extras=extras)
    with_barrier = barrier.usable(cfg, server, owner_says_go, say)
    if cfg.quiet_command is None and not owner_says_go and not with_barrier:
        raise journal.Refused(barrier.NO_QUIET)
    if not owner_says_go and not with_barrier:
        coldcopy.wait_quiet(cfg, server['version'], say)
        extras = _extra_bytes(cfg, adapter)
        reserve = _disk(cfg, coldcopy._plan_total(cfg), keep_bytes, install_bytes,
                        has_migrations=has_migs, rehearsal=rehearsal, extras=extras)
    # the wait may have taken hours: again
    why = check_mod.server_changed(cfg, adapter, server) or _blind(cfg, adapter, server)
    if why is not None:
        raise journal.Refused(f'{why}; nothing was changed')
    dest = os.path.join(cfg.backup_dir, f't3-switch-{coldcopy._stamp()}-{server["version"]}')
    if os.path.lexists(dest):
        raise journal.Refused(f'{dest} already exists; a copy never goes over another: try again in a second')
    return {'server': server, 'binary': binary, 'archive': archive, 'sha': sha, 'rehearsal': rehearsal, 'dest': dest,
            'reserve': reserve, 'extras': extras,
            'features': result['features'], 'sshClientsOk': ssh_clients_ok, 'barrier': with_barrier}


def features_changed(cfg, binary, server, features):
    """Why the fork features in the live home are not `features` (what check read), or None: read again just before
    the stop, as check read them (by the staged build and the live fork build's own report), so a change since the
    check refuses with T3 still running."""
    try:
        fork = live.fork_report(binary, cfg.home).get('fork')
        differ = live.features_differ(features, live.features_state(fork), 'then', 'now')
        if differ:
            return f'the fork features changed since the check: {differ}'
        now, why = check_mod.features_answer(cfg, fork, server)  # and the live build still reads the same
    except live.NotLive as e:
        return f'the fork features cannot be read again before the stop: {e}'
    return None if now is not None else f'the fork features, read again before the stop: {why}'


def _before(cfg, binary, migrations, features):
    """The stopped home's facts the verify compares with, read under the owner lock (nothing can write): raises
    unless the report is whole and says what the rehearsal said, with the fork features `features` on (what the
    check read: a switch keeps them as they are)."""
    report = _report(binary, cfg.home)
    db = report.get('database') if isinstance(report.get('database'), dict) else {}
    counts = db.get('counts') if isinstance(db.get('counts'), dict) else {}
    fork = report.get('fork') if isinstance(report.get('fork'), dict) else {}
    facts = {'reportCounts': {k: counts.get(k) for k in live.COUNTS}, 'providers': check_mod.providers_sum(report),
             'pendingMigrations': db.get('pendingMigrations'), 'features': live.features_state(fork)}
    facts['featuresOn'] = facts['features']['on'] if facts['features'] else None
    if not all(type(counts.get(k)) is int for k in live.COUNTS):
        raise RuntimeError(f'the stopped home\'s report gave no counts ({counts})')
    if report.get('ok') is not True:
        raise RuntimeError('the stopped home\'s report is not ok')
    if facts['features'] != features:
        raise RuntimeError(f'the stopped home\'s report has other fork features than the check read: '
                           f'{live.features_differ(features, facts["features"], "at the check", "now")}')
    if db.get('pendingMigrations') != migrations:
        raise RuntimeError(f'the stopped home would run migrations {db.get("pendingMigrations")}, the rehearsal ran '
                           f'{migrations}')
    return facts


def run_switch(cfg, adapter, owner_says_go=False, say=print, ssh_clients_ok=False):
    """From just before the stop until a build is verified again, upstream's update marker is kept and the home
    stays owned (handoff.py); a run that dies leaves the marker to run out by itself (60 s)."""
    with handoff.run_scope(cfg.home):
        return _run_switch(cfg, adapter, owner_says_go, say, ssh_clients_ok)


def _adopt(run, cfg, adapter, say):
    """The check found the live T3 already on the target (#1656: T3 was moved there outside the kit, by an in-app
    update of a build that did not hand it to the kit, or by hand). Nothing to do when the journal's newest verified
    build is the target already. Else this verifies the live target with the switch's own checks (adopt_problems)
    and journals a 'verify' step for it, so status, back and settle expect it as they expect a switched build. No
    rehearsal is asked for: it foretells a move, and this move is done; its result is what is checked. Nothing is
    stopped, started or written to the home. The step is throwaway (journal.py): it only reads, so a stop half-way
    needs no settling, and the next switch adopts again from the start."""
    runs = [r for r in journal.read(cfg.state_dir)[0] if r['id'] != run.id]
    target = cfg.target_version
    if _newest_verified(runs) == target:
        say(f'the live T3 already runs {target}, verified: nothing to do')
        return {'nothing': 'already-on-target'}
    wrong, sha, now = adopt_problems(cfg, adapter, runs)
    if wrong:
        raise journal.Refused(f't3 {target} runs but is not recorded as verified, and the switch\'s checks do not '
                              f'hold: {"; ".join(wrong[:8])}. Nothing was changed')
    with run.step('verify', version=target, adopted=True, throwaway=True) as facts:
        facts.update(version=target, sha256=sha, adopted=True, result=FINAL['verify'], reportCounts=now)
    say(f'the live T3 already runs {target}; it passed the switch\'s checks and is recorded as the verified build')
    return {'adopted': target}


def _newest_verified(runs):
    return next((v for v in map(back_mod._verified, reversed(runs)) if v), None)


def adopt_problems(cfg, adapter, runs, main_process=True):
    """([], sha, counts) when the live target passes the switch's checks: it runs right and steadily
    (back.runs_right; with main_process, the service's main process on it too), its runtime is byte for byte the
    staged target archive (_identity), every t3 launcher of the home runs it, and the counts are not below the newest
    ones the journal (`runs`) holds; else (what is wrong, ...). A target older than the newest verified build is
    refused (a downgrade is `t3-golive back`'s). A copy (coldcopy) asks this without main_process before it records
    a live target it restarts."""
    target, verified = cfg.target_version, _newest_verified(runs)
    if verified is not None and live.compare_versions(target, verified) < 0:
        raise journal.Refused(f't3 {target} runs, older than t3 {verified}, the last build a golive run verified: '
                              'a golive run never records a downgrade; `t3-golive back` lists the ways back')
    try:
        archive = live.staged_archive(cfg.stage_dir, target)[0]
        sha = live.staged_build(cfg.stage_dir, target)[1]
    except live.NotLive as e:
        raise journal.Refused(f't3 {target} runs but is not recorded as verified, and the kit cannot check it is '
                              f'the target build: {e}') from None
    report, why = back_mod.runs_right(cfg, adapter, target, main_process=main_process)
    wrong = [why] if report is None else _identity(cfg, archive, sha)
    wrong += [f'the t3 {kind} {path} points at t3 {at}' for kind, path, at in launchers.found(cfg.home) if at != target]
    before = next((c for c in (back_mod._facts(r, 'reportCounts') for r in reversed(runs)) if isinstance(c, dict)), {})
    now = back_mod._counts(report) if report is not None else {}
    wrong += [f'{k}: {before[k]} in the journal, {now.get(k)} now' for k in live.COUNTS
              if report is not None and type(before.get(k)) is int
              and not (type(now.get(k)) is int and now[k] >= before[k])]
    return wrong, sha, now


def _run_switch(cfg, adapter, owner_says_go, say, ssh_clients_ok=False):
    with journal.run(cfg.state_dir, 'switch') as run:
        coldcopy.drop_left_pre_copies(run, cfg.backup_dir, cfg.state_dir)  # first: a killed run's folder takes no room
        prune.before_copy(run, cfg, say)  # prune old copies beyond keepCopies before space check and pre-copy
        p = _prechecks(cfg, adapter, owner_says_go, say, run, ssh_clients_ok)
        if p is None:
            return _adopt(run, cfg, adapter, say)
        dest = p['dest']
        say(f'pre-copy of the home into {dest}, while T3 runs')
        # a refusal or error before the stop began removes this run's pre-copy; from then it is kept
        with coldcopy.dropped_if_unused(run, cfg.backup_dir, dest, lambda: p.get('stopping', False)) as made:
            with run.step('pre-copy', dest=dest, throwaway=True) as facts:
                p['held'] = coldcopy.precopy(run, cfg.home, dest, made, reserve=p['reserve'])
                facts['files'] = sum(h[0] == 'file' for h in p['held'].values())
            server, rehearsal = p['server'], p['rehearsal']
            old = server['version']
            # throwaway: outside the home, and an unfinished keep is done again
            with run.step('keep-runtime', version=old, throwaway=True) as facts:  # the update prunes the old runtime W1 needs
                try:
                    facts.update(keptruntime.keep(run, cfg, old))
                except Exception as e:  # a failed keep changed nothing live: the step is done, the run refuses
                    facts['error'] = why = f'{type(e).__name__}: {e}'
            if 'error' in facts:
                raise journal.Refused(f'keeping the old build {old} failed: {why}; T3 was not stopped')
            p['remaining'] = functools.partial(p['reserve'], kept=True)
            coldcopy.check_precopy(cfg, p['held'], p['remaining'])
            boot = _boot_id()
            if boot is None:
                raise journal.Refused(f'cannot read this boot\'s id ({BOOT_ID}): the guard could not tell a reboot '
                                      '(after one, its W1 needs the owner\'s consent); T3 was not stopped')
            limit = max(MIN_LIMIT, 3 * rehearsal['seconds'])
            rec = {'version': old, 'pid': server['pid'], 'copy': p['dest'], 'limit': limit,
                   'migrations': rehearsal['migrations'], 'targetSha256': p['sha']}
            with run.step('guard', throwaway=True) as facts:
                unit = facts['unit'] = f't3-golive-switch-{os.getpid()}-{os.urandom(3).hex()}'
                facts['boot'] = boot
                guard = [coldcopy.KIT_BIN, 'switch-guard', '--run', run.id]
                try:
                    adapter.run_detached(unit, guard + ['--wait'], guard_after_seconds=guard_after(cfg, limit),
                                         guard_argv=guard)
                    facts['waiting'] = coldcopy._guard_waiting(cfg.state_dir, run.id)
                except osadapter.AdapterError as e:
                    facts.update(waiting=False, error=str(e))
            if not facts['waiting']:
                raise journal.Refused(f'the guard {unit} did not come up within {coldcopy.GUARD_WAIT} s'
                                      f'{": " + facts["error"] if "error" in facts else ""}; T3 was not stopped')
            run.hold_end = True  # from here an interrupt that gets through is a kill to the journal: the guard acts
            with _Stops() as stops:
                return _switch_on(run, cfg, adapter, owner_says_go, say, p, rec, unit, stops)


def _switch_on(run, cfg, adapter, owner_says_go, say, p, rec, unit, stops):
    """run_switch from the guard step on: a noted signal (stops) refuses before the stop, or stops the run at its
    next step and puts T3 back."""
    server, dest, rehearsal, limit = p['server'], p['dest'], p['rehearsal'], rec['limit']
    old, build = server['version'], (p['archive'], p['sha'])
    busy = (barrier.hold(run, cfg, server, owner_says_go, say, stopped=lambda: bool(stops.got)) if p['barrier']
            else None)
    if busy is not None:  # no pre hook ran, so no post hook does
        raise barrier.refusal(run, cfg, adapter, busy, say)
    failed = coldcopy._hooks(run, 'pre-hooks', cfg.pre_hooks, cfg.home)
    if failed is None and not owner_says_go:
        failed = barrier.changed(run, cfg, server, p['barrier'], lambda: coldcopy.quiet_now(cfg, old))
    failed = failed or check_mod.server_changed(cfg, adapter, server)
    # Read beside the running T3 only, as check's (fork #180): the server is checked again after the read.
    failed = (failed or features_changed(cfg, p['binary'], server, p['features'])
              or check_mod.server_changed(cfg, adapter, server) or coldcopy._home_problem(cfg)
              or check_mod.clients_problem(cfg, server, p.get('sshClientsOk'), lambda *_: True))
    if failed is None:  # check asked too, but the wait for quiet may have been long (a VPN address can go)
        ok, http = live.http_answers(server)
        failed = None if ok else f'no HTTP answer, so the new build could not be verified: {http}'
    if failed is None and not coldcopy._guard_alive(adapter, unit):
        failed = f'the guard {unit} is not running any more'
    failed = failed or coldcopy.precopy_problem(cfg, p['held'], p['remaining'])
    if failed is None and stops.got:
        failed = f'stopped by {stops.names()}'
    failed = failed or _blind(cfg, adapter, server) or coldcopy.open_gap(cfg.home)
    if failed is not None:
        again = coldcopy._hooks(run, 'post-hooks', cfg.post_hooks, cfg.home)
        if again:
            raise RuntimeError(f'{failed}; T3 was not stopped; then a post hook failed: {again}')
        raise barrier.refusal(run, cfg, adapter, failed, say)
    say(f'stopping {osadapter.UNIT} (t3 {old}) to switch to {cfg.target_version}')
    error, lock, noted, watch = None, None, 0, None

    def checkpoint(copied=False):  # between two steps: a noted signal, then the strays the watch met (strays.py)
        stops.check()
        strays.checkpoint(run, watch, say, copied)
    try:
        # From before the stop until the verify (and any way back) ends: a server a desktop app's SSH launch starts
        # on the home is stopped (strays.py), never left to take the home.
        watch = strays.Watch(cfg.home, adapter.own_unit())
        p['stopping'] = True  # from here the copy folder is kept, whatever happens (dropped_if_unused)
        with run.step('stopping', **rec, marker=handoff.marker_path(cfg.home)) as facts:
            adapter.stop()
            coldcopy._wait_stopped(adapter, server['pid'])
            # by the holder: a switch killed before its guard puts T3 back leaves the home owned (#530)
            lock, held = coldcopy.hold_home(adapter, cfg.home, coldcopy.STOP_WAIT)
            facts.update(held)
            if handoff.adopt(cfg.home, lock):  # held until the update's restart hands the home over
                lock = None
            coldcopy._same_after_stop(cfg, server)
        checkpoint()
        deadline = coldcopy._clock() + cfg.stop_limit_seconds
        with run.step('cold-copy', dest=dest, copy=dest) as facts:
            entries, total, left_out, fresh = coldcopy.finish_copy(
                run, cfg.home, dest, deadline, p['held'], p['remaining'])
            extras = _copy_extras(cfg, adapter.service()['unitPath'], dest, deadline,
                                  p['remaining'](total) - p['extras'])
            facts.update(bytes=total, leftOut=left_out, extras=len(extras), copiedAtStop=len(fresh),
                         bytesAtStop=sum(e['bytes'] for e in fresh))
        checkpoint(copied=True)
        with run.step('read-back'):
            coldcopy.read_back(cfg.home, dest, fresh, deadline)  # the rest the pre-copy read back, and is unchanged
            for e in extras:
                for side in (os.path.join(dest, 'extra', e['path']), e['from']):
                    if coldcopy._hash(side, deadline, drop_cache=True) != e['sha256']:
                        raise RuntimeError(f'read-back: {side} differs from what the copy read')
        checkpoint(copied=True)
        with run.step('manifest'):
            coldcopy.write_manifest(run, dest, {
                'manifestVersion': coldcopy.MANIFEST_VERSION, 'complete': True, 'createdAt': coldcopy._stamp(),
                'runId': run.id, 'home': cfg.home, 'liveVersion': old, 'bytes': total,
                'files': entries, 'leftOut': left_out, 'extras': extras})
        checkpoint(copied=True)
        with run.step('old-preflight') as facts:
            with open(os.path.join(dest, 'extra', 'runtime', 'service-state.json'), encoding='utf-8') as f:
                protocol = json.load(f)['protocol']
            code, out = _t3(server['binary'], ['__service-preflight', '--database-path',
                                               os.path.join(dest, 'userdata', live.DATABASE),
                                               '--launcher-protocol', str(protocol)], coldcopy.HOOK_TIMEOUT)
            start = out.rfind('{"')
            said = json.loads(out[start:]) if start >= 0 else {}
            facts['status'] = said.get('status')
            if said.get('status') != 'ready':
                raise RuntimeError(f'the old build\'s preflight on the copy says {said.get("status")} (exit '
                                   f'{code}): {said.get("reason") or out.strip()[-200:]}')
        checkpoint(copied=True)
        with run.step('install-target', version=cfg.target_version, sha256=p['sha']) as facts:
            facts.update(_install_target(run, cfg, *build))
        installed = facts
        checkpoint(copied=True)
        # Read now, under the owner lock (nothing changed the home since the copy), with the target build just
        # installed and checked: never the stage, which nothing checked again since the prechecks.
        with run.step('before') as facts:
            facts.update(_before(cfg, keptruntime.home_t3(cfg.home, cfg.target_version), rehearsal['migrations'],
                                 p['features']))
        before = {'counts': facts['reportCounts'], 'providers': facts['providers'], 'features': facts['features']}
        checkpoint(copied=True)
        with run.step('update', version=cfg.target_version) as facts:
            _update(cfg, adapter, keptruntime.home_t3(cfg.home, cfg.target_version), cfg.target_version, limit)
            facts['links'] = _repoint(run, cfg.home, cfg.target_version)
        checkpoint()
        with run.step('verify', version=cfg.target_version) as facts:  # done only when verified
            verified, found = verify(cfg, adapter, cfg.target_version, before, limit, installed, stops,
                                     old_pid=server['pid'], strays_watch=watch)
            facts.update(strays.stopped_facts(watch))
            if not verified:
                facts.update(found)
                raise RuntimeError(f'verify failed: {"; ".join(found["problems"])}')
            facts.update(found, sha256=p['sha'], result=FINAL['verify'], **handoff.served(cfg.home))
    except Exception as e:
        error, noted = e, len(stops.got)
    finally:
        if lock is not None:
            lock.close()
    if error is None:  # verified: what the watch stopped since is only told, never a reason to go back
        watch.close()
        try:
            strays.journal_stops(run, watch, say)
        except Exception as e:  # noqa: BLE001
            say(f'the strays stopped after the verify could not be journalled: {type(e).__name__}: {e}')
    errors = [error] if error else []
    if error is not None:
        try:
            did = _put_back(run, cfg, adapter, journal.read(cfg.state_dir)[0][-1]['steps'], say)
            if did:
                errors[0] = RuntimeError(f'{error}; {did}')
        except HomeHeld as e:
            errors[0] = RuntimeError(f'{error}; {e}')
        except Exception as e:
            notes = ''.join(f'; {n}' for n in getattr(e, '__notes__', ()))
            errors[0] = RuntimeError(f'{error}; then putting T3 back failed: {type(e).__name__}: {e}{notes}')
        errors[0].__cause__ = error
        if watch is not None:  # it ran through the way back too
            watch.close()
            try:
                steps = journal.read(cfg.state_dir)[0][-1]['steps']
                if strays.journal_stops(run, watch, say) and 'restore' in _started(steps):
                    errors[0].add_note('a stray server ran during the way back, which restored the copy: the '
                                       'restored home may hold its writes; look before you settle')
            except Exception as e:  # noqa: BLE001  (the journal says what it can; the run's error comes first)
                errors[0].add_note(f'the strays stopped could not be journalled: {type(e).__name__}: {e}')
    if error is not None and w1_holds(journal.read(cfg.state_dir)[0][-1]['steps']):
        errors[0].add_note(f'no post hook ran: {W1_HOLDS}')
    else:
        if p['barrier'] and (why := barrier.let_go(run, cfg, adapter, say)):  # a T3 is verified: work goes on
            errors.append(RuntimeError(why))
        failed = coldcopy._hooks(run, 'post-hooks', cfg.post_hooks, cfg.home)
        if failed:
            errors.append(RuntimeError(f'post hook failed: {failed}'))
    if stops.got[noted:]:
        late = f'{stops.names(noted)} came while the switch finished; it finished first'
        if errors:
            errors[0].add_note(late)
        else:
            say(late)
    if errors:
        for later in errors[1:]:
            errors[0].add_note(f'then: {type(later).__name__}: {later}')
        raise errors[0]
    say(f'verified: the live T3 runs {cfg.target_version}; the copy is {dest}')
    if stops.got:  # a stop was asked: the switch finished, and nothing more is done
        say('old copies: not pruned, as a stop was asked')
        return {'verified': cfg.target_version, 'copy': dest, 'pruned': []}
    webfiles.after_move(run, cfg, adapter, say)
    pruned = prune.after_switch(run, cfg, dest, say, stopped=lambda: bool(stops.got))  # the last steps (#1628)
    return {'verified': cfg.target_version, 'copy': dest, 'pruned': pruned}


def _needs_consent(cfg, run, lose_work_since):
    """Why the guard must not run W1 for this killed run now, or None. W1 loses the work since the copy: on the boot
    the switch journalled in its guard step, the switch's automatic W1 may do that (the target never got verified);
    on another boot (or a journal with no boot) the target may have served work since, so it needs the owner's
    --lose-work-since, as `t3-golive back --way w1` does."""
    started = _started(run['steps'])
    if lose_work_since is not None or final(run) or 'update' not in started or 'stop-service' in started:
        return None
    boot = next(((s['data'] or {}).get('boot') for s in run['steps'] if (s['step'], s['phase']) == ('guard', 'done')),
                None)
    if boot is not None and boot == _boot_id():
        return None
    rec = next((s['data'] for s in run['steps'] if (s['step'], s['phase']) == ('stopping', 'started')), {})
    try:
        at = coldcopy.read_manifest(rec.get('copy'), cfg.home)['createdAt']
    except Exception:
        at = '<the copy\'s time, as `t3-golive back` prints it>'
    return (f'not done: the switch ran on another boot, so t3 {cfg.target_version} may have served work since; W1 '
            f'restores the copy of {at} and loses that work, so it runs only by hand: `t3-golive switch-guard --run '
            f'{run["id"]} --lose-work-since {at}` (or `t3-golive back --way w1 --lose-work-since {at}`); '
            '`t3-golive status` says where T3 is')


def guard(cfg, adapter, run_id, wait, say=print, lose_work_since=None):
    """The switch's guard (`t3-golive switch-guard`). Both the waiter and timer wait for the kit lock before
    recovery (including for a running back), then act only on the switch run `run_id` if it is the last run
    and was killed (no end line; a run that ended put T3 back itself, or said loudly why not): it puts T3 back as
    _put_back says (W1 at most once: never after a W1 stopped T3; on another boot only with lose_work_since), runs
    the post hooks if the run paused the jobs and no W1 holds them, and ends the run "failed". A W1 it may not run
    without consent leaves everything as it is (no end line). A journal it cannot read fails open: T3 is started if
    it is not active, and the post hooks run. Logs to <stateDir>/guard.log; returns what it did."""
    if wait:
        try:
            coldcopy._guard_log(cfg.state_dir, {'run': run_id, 'waiting': True})
        except OSError:
            pass
    did = []
    try:
        ended = journal.ended_run(cfg.state_dir, run_id)
        if ended and not _left_up(ended):
            return _guard_done(cfg, run_id, [f'nothing to do: run {run_id} ended'], say)
        with journal.lock(cfg.state_dir, 'switch-guard', exclusive=True, wait=True):
            try:
                runs, _ = journal.read(cfg.state_dir)
            except (journal.Damaged, OSError) as e:
                runs = None
                did.append(f'journal unreadable, so T3 is started if it is not active: {e}')
                svc = adapter.service()
                if not svc['active'] and not svc['enabled']:  # the switch never disables it; its W1 does, on purpose
                    did.append(f'{osadapter.UNIT} is not enabled: left stopped (a W1 that stopped may hold it)')
                elif not svc['active']:
                    coldcopy.open_gap(cfg.home)  # left to run out: this guard does not wait for T3
                    try:  # the killed run's holder (#530) lets go to the launcher
                        handoff.starting(cfg.home, adapter.start, None, adapter.service)
                    finally:
                        handoff.close(cfg.home)
                    did.append(f'started {osadapter.UNIT}')
                did += [line] if (line := barrier.told(barrier.release(cfg, adapter, run_id))) else []
                did += pause.run_post_hooks(cfg.state_dir, cfg.post_hooks,
                                            lambda p: coldcopy._run_command(p, cfg.home, coldcopy.HOOK_TIMEOUT))
            mine = runs[-1] if runs and runs[-1]['id'] == run_id else None
            if mine is not None:
                cfg = _installed_by(cfg, mine['steps'])
            if runs is not None and (mine is None or mine['end'] is not None or mine['settled']):
                did.append(f'nothing to do: run {run_id} ended, was settled or is not the last run')
                if any(r['id'] == run_id and _left_up(r) for r in runs):
                    did.append(barrier.told(barrier.release(cfg, adapter, run_id)) or 'no update barrier was up')
            elif mine is not None and _needs_consent(cfg, mine, lose_work_since):
                did.append(_needs_consent(cfg, mine, lose_work_since))
            elif mine is not None:
                r = journal.Run(cfg.state_dir, 'switch')
                r.id = run_id
                watch = None
                try:
                    if not final(mine):
                        if not adapter.service()['active']:  # the killed run's marker runs out: a fresh one
                            coldcopy.open_gap(cfg.home)
                        # the killed run's stray watch died with it: one of the guard's own while it puts T3 back
                        with strays.watching(cfg.home, adapter.own_unit()) as watch:
                            did.append(_put_back(r, cfg, adapter, mine['steps'], say, lose_work_since)
                                       or 'T3 was never stopped')
                except HomeHeld as e:
                    did.append(str(e))
                except Exception as e:
                    notes = ''.join(f'; {n}' for n in getattr(e, '__notes__', ()))
                    did.append(f'putting T3 back failed: {type(e).__name__}: {e}{notes}')
                finally:
                    handoff.close(cfg.home)
                try:
                    met = strays.journal_stops(r, watch, say)
                    did += [f'stopped {len(met)} stray server(s) while putting T3 back'] if met else []
                except Exception as e:  # noqa: BLE001
                    did.append(f'the strays stopped could not be journalled: {type(e).__name__}: {e}')
                steps = journal.read(cfg.state_dir)[0][-1]['steps']
                if w1_holds(steps):
                    did.append(f'no post hook ran: {W1_HOLDS}')
                elif barrier.needs_lift(mine):
                    did += [line] if (line := barrier.told(barrier.release(cfg, adapter, run_id))) else []
                if not w1_holds(steps) and not _resumed(mine):
                    did.append(coldcopy._hooks(r, 'post-hooks', cfg.post_hooks, cfg.home) or pause.kept(cfg.state_dir)
                               or 'post hooks ran')
                r._append('end', result='failed', detail=f'stopped half-way; the guard: {"; ".join(did)}'[:500])
    except journal.Busy as e:
        did.append(f'nothing done: {e}')
    return _guard_done(cfg, run_id, did, say)


def _left_up(run):
    """The run raised the update barrier and never lifted it, and no stopped W1 needs it up."""
    return barrier.needs_lift(run) and not w1_holds(run['steps'])


def _guard_done(cfg, run_id, did, say):
    for line in did:
        say(line)
    try:
        coldcopy._guard_log(cfg.state_dir, {'run': run_id, 'did': did})
    except OSError:
        pass
    return did


def _installed_by(cfg, steps):
    """cfg targeting the build this switch run installed: a switch started with --target installs another build than
    golive.targetVersion, and its guard is started without --target."""
    version = next(((s['data'] or {}).get('version') for s in steps
                    if s['step'] in ('install-target', 'update') and s['phase'] == 'started'), None)
    try:
        return cfg if version in (None, cfg.target_version) else cfg.with_target(version)
    except ValueError:
        return cfg


def _resumed(run):
    steps = {(s['step'], s['phase']) for s in run['steps']}
    return ('pre-hooks', 'started') not in steps or ('post-hooks', 'done') in steps


def _said_to(out):
    """say() for a terminal that may go away (SIGHUP): a failed write never stops the run."""
    def say(line):
        try:
            print(line, file=out, flush=True)
        except (OSError, ValueError):
            pass
    return say


UPDATE_ORIGINS = ('manual', 'automatic')
_PID_RE = re.compile(r'\(pid (\d+)\)$')
_UPDATE_COMMANDS = frozenset({'switch', 'copy', 'rehearse', 'prune', 'web-live'})
TAKEOVER_WAIT = 15.0  # seconds manual update-request waits for a superseded quiet-wait run to release its locks
TAKEOVER_LOOK = 1.0  # seconds between looks for a manual takeover while waiting for busy calls to end
TAKEOVER_POLL = 0.05  # seconds between lock polls while waiting for a superseded quiet-wait run


@contextlib.contextmanager
def rollout_lock(state_dir, owner_label='rollout'):
    """Exclusive non-blocking flock on `<stateDir>/rollout.lock` so at most one rollout (stage -> copy -> rehearse ->
    switch) runs at a time, even across phases where `journal.lock` is released between sub-runs."""
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    path = os.path.join(state_dir, ROLLOUT_LOCK)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                with open(path, encoding='utf-8', errors='replace') as f:
                    holder = f.read(200).strip()
            except OSError:
                holder = ''
            detail = f': {holder}' if holder else ''
            raise journal.Busy(f'another golive rollout is active{detail}') from None
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, f'{owner_label} (pid {os.getpid()})\n'.encode('utf-8'))
        yield
    finally:
        os.close(fd)


def _rollout_lock_info(state_dir):
    """If a rollout holds `<stateDir>/rollout.lock`, return `(detail, pid)`; else None. Never creates files."""
    path = os.path.join(state_dir, ROLLOUT_LOCK)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as e:
        return f'cannot check {path}: {e}', None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return None
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return f'cannot check {path}: {e}', None
            try:
                holder = os.read(fd, 200).decode('utf-8', errors='replace').strip()
            except OSError:
                holder = ''
            m = _PID_RE.search(holder)
            pid = int(m.group(1)) if m else None
            return f'another golive rollout is active{": " + holder if holder else ""}', pid
    finally:
        os.close(fd)


def _rollout_busy(state_dir):
    """If a rollout holds `<stateDir>/rollout.lock`, return a short description; else None. Never creates files."""
    info = _rollout_lock_info(state_dir)
    return info[0] if info is not None else None


def _journal_busy(state_dir):
    """If an exclusive run holds `<stateDir>/lock`, return `(detail, pid, command)`; else None. Never creates files."""
    path = os.path.join(state_dir, 'lock')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except PermissionError as e:
        if journal.wrong_owner(state_dir):
            return None  # let journal.lock surface its WrongUser fix message
        return f'cannot check {path}: {e}', None, None
    except OSError as e:
        return f'cannot check {path}: {e}', None, None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return None
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return f'cannot check {path}: {e}', None, None
            detail = journal._holder_text(fd, wanted_exclusive=False)
            pid, cmd = None, None
            try:
                holder = json.loads(os.pread(fd, 4096, 0) or b'null')
            except (OSError, ValueError):
                holder = None
            if isinstance(holder, dict) and isinstance(holder.get('pid'), int) and journal._alive(holder['pid']):
                pid = holder['pid']
                cmd = holder.get('command') if isinstance(holder.get('command'), str) else None
            return detail, pid, cmd
    finally:
        os.close(fd)


def _active_locks(state_dir):
    """Snapshot of active exclusive locks on `state_dir`, or None when neither rollout.lock nor lock is held."""
    r = _rollout_lock_info(state_dir)
    j = _journal_busy(state_dir)
    if r is None and j is None:
        return None
    return {'rollout': r, 'journal': j}


def _active_lock_pids(state_dir):
    """Holder PIDs for currently held rollout.lock / lock (None entry if unreadable), or [] when idle."""
    locks = _active_locks(state_dir)
    if locks is None:
        return []
    pids = []
    if locks['rollout'] is not None:
        pids.append(locks['rollout'][1])
    if locks['journal'] is not None:
        pids.append(locks['journal'][1])
    return pids


def _format_busy_text(detail, manual):
    """For a manual update click refused by an active update past the quiet wait, say plainly that an update is
    already happening while keeping the lock-holder detail."""
    if not manual:
        return detail
    if detail.startswith(('another golive rollout is active', 'a golive run is just starting')):
        return f'an update is already happening ({detail})'
    prefix = 'another golive run is active: '
    if detail.startswith(prefix):
        cmd = detail[len(prefix):].split(' ', 1)[0]
        if cmd in _UPDATE_COMMANDS:
            return f'an update is already happening ({detail})'
    return detail


def _busy_refusal(locks, manual):
    detail = locks['rollout'][0] if locks['rollout'] is not None else locks['journal'][0]
    return _format_busy_text(detail, manual)


def _pre_takeover_problem(cfg, adapter, asked):
    """Fast read-only checks before taking over a waiting automatic run, so an obviously invalid manual request
    (already-live version, downgrade, unstaged in pinned mode, unpublished release) never cancels a valid wait."""
    try:
        svc = adapter.service()
        if svc['active']:
            server = live.live_server(cfg.home, svc['mainPid'])
            order = live.compare_versions(asked, server['version'])
            if order == 0:
                return f't3 {asked} already runs here'
            if order < 0:
                return (f't3 {asked} is older than the live t3 {server["version"]}: '
                        'use `t3-golive back` for a downgrade')
    except (osadapter.AdapterError, live.NotLive):
        pass
    try:
        live.staged_build(cfg.stage_dir, asked)
    except live.NotLive as e:
        if not cfg.release_base_url:
            return str(e)
        why = stage_mod.published(cfg, asked)
        if why is not None:
            return why
    return None


def _takeover_quiet_wait(cfg, adapter, asked):
    """If an active run holds rollout.lock or lock, take over ONLY if that run is still waiting for a quiet point.
    Returns None once locks are free so the manual request can start; otherwise returns a refusal message without
    disturbing a run that is already past the quiet wait."""
    locks = _active_locks(cfg.state_dir)
    if locks is None:
        return None
    if coldcopy.quiet_wait_holder(cfg.state_dir) is None:
        return _busy_refusal(locks, manual=True)
    why = _pre_takeover_problem(cfg, adapter, asked)
    if why is not None:
        return why
    status, _ = coldcopy.claim_quiet_takeover(cfg.state_dir, lambda: _active_lock_pids(cfg.state_dir), target=asked)
    if status == 'free':
        return None
    if status != 'claimed':
        now_locks = _active_locks(cfg.state_dir)
        return None if now_locks is None else _busy_refusal(now_locks, manual=True)
    deadline = time.monotonic() + TAKEOVER_WAIT
    while True:
        now_locks = _active_locks(cfg.state_dir)
        if now_locks is None:
            return None
        if time.monotonic() >= deadline:
            return f'{_busy_refusal(now_locks, manual=True)}; waited {TAKEOVER_WAIT:g} s for the quiet wait to stop'
        time.sleep(min(TAKEOVER_POLL, max(0.0, deadline - time.monotonic())))


def _until_paused(cfg, adapter, automatic, attempt, say):
    """attempt(), a run that stops T3 once every run is paused. When an automatic update's wait runs out, it waits
    until the calls it named end and tries again: T3 says so by its own events, so nobody is paused for a call that
    still runs. A manual request takes over that wait, as a quiet wait's. The caller holds rollout.lock."""
    while True:
        try:
            return attempt()
        except barrier.StillBusy as e:
            if not automatic:
                raise
            say(f'{e}. Trying again when that work ends')
            _wait_ended(cfg, adapter, e)
            say('that work ended')


def _wait_ended(cfg, adapter, still):
    superseded = 'superseded by a manual update request; nothing was changed'
    asked = queue.SimpleQueue()

    def ask():
        try:
            server = live.live_server(cfg.home, adapter.service()['mainPid'])
            while not barrier.ended(cfg, server, still.timed_out):
                pass
            asked.put(None)
        except Exception as e:  # raised below, in the thread that waits
            asked.put(e)
    with coldcopy._QuietWait(cfg.state_dir, cfg.target_version) as waiting:
        threading.Thread(target=ask, daemon=True).start()
        while True:
            try:
                why = asked.get(timeout=TAKEOVER_LOOK)
                break
            except queue.Empty:
                if waiting.is_superseded():
                    raise coldcopy.QuietSuperseded(superseded) from None
        if waiting.commit_or_abort():
            raise coldcopy.QuietSuperseded(superseded)
    if isinstance(why, barrier.Missing):  # a live build older than the question
        raise still
    if why is not None:
        raise journal.Refused(f'{still}; then T3 could not say when that work ends: {why}')


def _find_live_copy(cfg, live_version):
    """Newest matching copy and verified manifest, or None."""
    if not os.path.isdir(cfg.backup_dir):
        return None
    names = sorted((n for n in os.listdir(cfg.backup_dir) if n.startswith(('t3-copy-', 't3-switch-'))), reverse=True)
    for name in names:
        path = os.path.join(cfg.backup_dir, name)
        if os.path.islink(path) or not os.path.isdir(path):
            continue
        try:
            return path, coldcopy.verify_copy(path, cfg.home, live_version)
        except (coldcopy.Incomplete, coldcopy.WrongCopy, OSError):
            continue
    return None


def _rollout_precheck(cfg, adapter, asked, manual):
    """Fast read-only prechecks for `update_request` before spawning a detached rollout: returns (live_version, None)
    when ready to roll out `asked`, or (None, refusal_reason)."""
    try:
        with journal.lock(cfg.state_dir, 'update-request', exclusive=False):
            try:
                runs, _ = journal.read(cfg.state_dir)
            except journal.Damaged as e:
                return None, str(e)
            if runs and journal.needs_settling(runs[-1]):
                return None, f'{journal.describe(runs[-1])}; {journal.SETTLE_HINT}'
            if not os.path.isdir(cfg.home):
                return None, f'{cfg.home} does not exist'
            try:
                svc = adapter.service()
            except osadapter.AdapterError as e:
                return None, f'the service manager did not answer: {e}'
            if not svc['loaded']:
                return None, f'T3 is not run as a boot service here ({osadapter.UNIT} is not installed)'
            if not check_mod._same_dir(svc['home'], cfg.home):
                return None, f'{osadapter.UNIT} serves {svc["home"]!r}, not {cfg.home}'
            if not (svc['active'] and svc['enabled']):
                return None, (f'{osadapter.UNIT} must be enabled and running '
                              f'(active: {svc["active"]}, enabled: {svc["enabled"]})')
            holder = handoff.holder_seen(cfg.home, adapter.unit_active)
            if holder is not None:
                return None, holder
            try:
                server = live.live_server(cfg.home, svc['mainPid'])
            except live.NotLive as e:
                return None, str(e)
            client_why = check_mod.clients_problem(cfg, server, manual, lambda *_: True)
            if client_why is not None:
                return None, client_why
            try:
                active, pending = live.service_state(cfg.home)
            except live.NotLive as e:
                return None, str(e)
            if pending:
                return None, f'an update to {pending.get("targetVersion")} is pending'
            if active != server['version']:
                return None, f'the service state says {active}, the server runs {server["version"]}'
            marks = live.markers(cfg.home)
            if marks:
                return None, f'markers present: {", ".join(marks)}'
            order = live.compare_versions(asked, server['version'])
            if order == 0:
                return None, f't3 {asked} already runs here'
            if order < 0:
                return None, (f't3 {asked} is older than the live t3 {server["version"]}: '
                              'use `t3-golive back` for a downgrade')
    except journal.Busy as e:
        return None, _format_busy_text(str(e), manual)
    try:
        live.staged_build(cfg.stage_dir, asked)
    except live.NotLive:  # the rollout downloads it: refuse now (T3 shows why) what it could not find there
        why = stage_mod.published(cfg, asked) if cfg.release_base_url else None
        if why is not None:
            return None, why
    return server['version'], None


def _rollout_space_check(
    cfg,
    live_version,
    need_rehearsal,
    existing_copy=None,
    has_migrations=False,
    reflink=None,
    rehearsal=None,
    manifest=None,
    extras=0,
    binary=None,
    features=None,
):
    """Check rollout before any pre-copy or T3 stop. Return the reserve for the source writer. Count copy, rehearsal
    (if needed), and switch (copy + runtimes + way back + live migration writes if any), respecting the effective
    floor/disk reserve on each filesystem. A disk needs the larger of the two peaks, never their sum:
    run_rollout removes the rehearsal's folder before the switch's first step, and where that failed, or a killed run
    left one, the switch's own _disk counts the space really free then, before T3 stops. Migration writes: from
    `rehearsal` (the passed one's record), or the starting reserve while one is still to come; _disk asks for its
    figure after it."""
    copy_bytes = coldcopy._plan_total(cfg)
    if reflink is None:
        reflink = coldcopy.supports_reflink(os.path.join(cfg.home, 'userdata'), cfg.backup_dir)
    try:
        keep_bytes = keptruntime.plan_keep(cfg, live_version, coldcopy.floor_bytes(cfg, cfg.state_dir)[0])
    except ValueError as e:
        raise journal.Refused(f'{e}; nothing was changed') from None
    install_bytes = _tree_bytes(os.path.join(cfg.stage_dir, cfg.target_version))
    # Rehearsal clones within backups even when the live home is on another disk.
    if need_rehearsal:
        binary = binary or live.staged_build(cfg.stage_dir, cfg.target_version)[0]
        if existing_copy is not None:
            if manifest is None:
                manifest = coldcopy.verify_copy(existing_copy, cfg.home, live_version)
            source_sizes = rehearse_mod.clone_sizes(manifest)
            source_settings = rehearse_mod.settings_sizes(cfg, existing_copy, binary)
        clone_from = os.path.join(existing_copy, 'userdata') if existing_copy else cfg.backup_dir
        clone_reflink = coldcopy.supports_reflink(clone_from, cfg.backup_dir)

    def peaks(total, source, per_file=False):
        items = _switch_costs(
            cfg,
            total,
            keep_bytes,
            install_bytes,
            reflink,
            extras,
            has_migrations,
            rehearsal,
            before_rehearsal=need_rehearsal,
        )
        if not need_rehearsal:
            return [items]
        if existing_copy is None:
            db = live.database_bytes(cfg.home) or total
            # live.database_bytes includes the WAL. The manifest also counts a rollback journal.
            try:
                db += os.lstat(os.path.join(cfg.home, 'userdata', live.DATABASE + '-journal')).st_size
            except FileNotFoundError:
                pass
            sizes = total, min(total, db)
            # Only individual pre-copy writes use the cheap feature estimate from check. Each full
            # validation asks the target again, even if the settings length and binary path are unchanged.
            settings = rehearse_mod.settings_sizes(cfg, cfg.home, binary, (features or {}) if per_file else None)
        else:
            sizes, settings = source_sizes, source_settings
        scratch, why, *_ = rehearse_mod.estimate(*sizes, clone_reflink, settings)
        # A newly made source stays through both peaks. On reuse it is already charged to free space.
        if source:
            items.append((cfg.backup_dir, source, f'rehearsal copy {source // MB} MB'))
        return [items, [(cfg.backup_dir, source + scratch, f'rehearsal: {why}')]]

    def reserve(total, per_file=False):
        return _check_space(cfg, peaks(total, 0, per_file), ' for rollout')

    reserve.for_file = functools.partial(reserve, per_file=True)

    source = coldcopy.copy_cost(copy_bytes, reflink) if need_rehearsal and existing_copy is None else 0
    _check_space(cfg, peaks(copy_bytes, source), ' for rollout')
    return reserve


def run_rollout(cfg, adapter, owner_says_go=False, say=print, ssh_clients_ok=False, automatic=False):
    """Full safe rollout for `cfg.target_version`: prune old copies -> stage (if not staged) -> done without a restart
    when only web files changed and the running T3 serves them (webfiles.go_live), else -> check -> upfront
    space check -> copy + rehearse (only when built-in migrations differ or migrations are pending) -> switch (with
    verify and automatic W1 rollback). Removes its own rehearsal copy and scratch folder if the rollout fails or
    stops before the switch verifies. Holds `<stateDir>/rollout.lock` across all phases."""
    cfg = cfg.with_automatic(automatic)
    with rollout_lock(cfg.state_dir, owner_label=f'rollout {cfg.target_version}'):
        prune.run_prune(cfg, say=say)
        binary, sha, _ = stage_mod.ensure_staged(cfg, cfg.target_version, say=say)
        if web := webfiles.go_live(cfg, adapter, say):
            return {'webFiles': web}
        code, result = check_mod.run_check(cfg, adapter, ssh_clients_ok=ssh_clients_ok)
        if code == 0 and result.get('nothing') == 'already-on-target':
            return run_switch(cfg, adapter, owner_says_go=owner_says_go, say=say, ssh_clients_ok=ssh_clients_ok)
        if code != 0 or result.get('nothing'):
            failed = [f'{c["name"]}: {c["detail"]}' for c in result['checks'] if not c['ok']]
            raise journal.Refused('; '.join(failed + result['info']) or 'check refused')
        server = result['live']
        live_version = server['version']
        pending = result.get('pendingMigrations')
        need_rehearsal, rehearsal = False, None
        try:
            rehearsal = passed_rehearsal(cfg, live_version, sha)
        except journal.Refused:
            need_rehearsal, mig_reason = live.rehearsal_needed(server['binary'], binary, pending)
            failed = None if need_rehearsal else failed_rehearsal(cfg, sha)
            if failed is not None:
                need_rehearsal = True
                say(f'not skipping the rehearsal: {failed}')
            elif not need_rehearsal:
                say(f'skipping rehearsal: {mig_reason}')
        existing = _find_live_copy(cfg, live_version) if need_rehearsal else None
        copy_dir, manifest = existing or (None, None)
        reserve = _rollout_space_check(
            cfg,
            live_version,
            need_rehearsal,
            existing_copy=copy_dir,
            has_migrations=bool(pending),
            rehearsal=rehearsal,
            manifest=manifest,
            extras=_extra_bytes(cfg, adapter),
            binary=binary,
            features=result.get('features'),
        )
        created_copy = None
        switched = False
        try:
            if need_rehearsal:
                if copy_dir is None:
                    say(f'no copy of t3 {live_version} yet: taking a cold copy first')
                    copied = _until_paused(cfg, adapter, automatic, lambda: coldcopy.run_copy(
                        cfg, adapter, owner_says_go=owner_says_go, say=say, ssh_clients_ok=ssh_clients_ok,
                        rollout_copy=True, reserve=reserve), say)
                    copy_dir = created_copy = copied['copy']
                else:
                    say(f'reusing existing copy of t3 {live_version}: {copy_dir}')
                say(f'rehearsing t3 {live_version} -> {cfg.target_version} on {copy_dir}')
                rehearse_mod.run_rehearse(cfg, copy_dir, None, say=say)
                prune.remove_rehearsal(cfg, say=say)
            say(f'switching t3 {live_version} -> {cfg.target_version}')
            res = _until_paused(cfg, adapter, automatic, lambda: run_switch(
                cfg, adapter, owner_says_go=owner_says_go, say=say, ssh_clients_ok=ssh_clients_ok), say)
            switched = bool(res)
            return res
        finally:
            if not switched:
                prune.remove_rehearsal(cfg, say=say)
                if created_copy is not None:
                    prune.drop_rollout_copy(cfg, created_copy, say=say)


def main_rollout(cfg, adapter, here, owner_says_go, out=sys.stdout, err=sys.stderr, ssh_clients_ok=False, target=None,
                 automatic=False):
    if target is not None:
        try:
            cfg = cfg.with_target(target)
        except ValueError as e:
            print(f't3-golive: --target: {e}', file=err)
            return 1
    if not here:
        unit = f't3-golive-rollout-{coldcopy._stamp().lower()}'
        try:
            adapter.run_detached(unit, [coldcopy.KIT_BIN, 'rollout', '--here', '--target', cfg.target_version]
                                 + (['--owner-says-go'] if owner_says_go else [])
                                 + (['--ssh-clients-ok'] if ssh_clients_ok else [])
                                 + (['--automatic'] if automatic else []),
                                 properties=(f'TimeoutStopSec={stop_grace(cfg)}', 'KillMode=mixed'))
        except osadapter.AdapterError as e:
            print(f't3-golive: {e}', file=err)
            return 1
        print(f'started detached as {unit}. Follow it with: journalctl --user -u {unit} -f', file=out)
        return 0
    if adapter.inside_service():
        print(f't3-golive: this runs inside {osadapter.UNIT}; stopping it would kill the rollout half-way. Run '
              '`t3-golive rollout` without --here (it runs detached).', file=err)
        return 1
    own = adapter.own_unit()
    if own is None or not ROLLOUT_UNIT.match(own):
        print(f't3-golive: `rollout --here` runs only inside its own unit (t3-golive-rollout-<time>.service, which '
              f'`t3-golive rollout` starts; this runs in {own or "an unknown unit"}): there a stop gives the run time '
              'to put T3 back. Run `t3-golive rollout` without --here.', file=err)
        return 1
    try:
        result = run_rollout(cfg, adapter, owner_says_go, say=_said_to(out), ssh_clients_ok=ssh_clients_ok,
                             automatic=automatic)
    except (journal.Refused, journal.Busy, journal.Unfinished, journal.Damaged, rehearse_mod.Failed,
            space.Low) as e:
        print(f't3-golive: {e}', file=err)
        return 1
    except Exception as e:
        notes = ''.join(f'\n{n}' for n in getattr(e, '__notes__', ()))
        print(f't3-golive: the rollout failed: {type(e).__name__}: {e}{notes}\n`t3-golive status` says where T3 is; '
              f'{journal.SETTLE_HINT}', file=err)
        return 1
    return 0 if result else 1


def update_request(cfg, adapter, env, out=sys.stdout, err=sys.stderr):
    """`t3-golive update-request`, which bin/t3-golive-update runs for the fork setting updateCommand (#1656): T3
    hands every in-app update to it (the button, a client's request, automatic updates), so a golive-managed home has
    one install path, the switch. env (what T3 sets): T3CODE_UPDATE_TARGET_VERSION, the build asked for, and
    T3CODE_UPDATE_ORIGIN, 'manual' (a person: goes now, SSH clients included, as --owner-says-go --ssh-clients-ok)
    or 'automatic' (waits for golive.quietCommand's quiet point).

    When golive.releaseBaseUrl is set, any newer exact version T3 asks for is accepted: if already staged and
    rehearsed, it starts `t3-golive switch` detached; otherwise it starts `t3-golive rollout` detached (which stages
    with checksum verification, takes a cold copy if none of the live build exists, rehearses on a clone, and then
    runs the switch with verify and automatic W1 rollback). Without golive.releaseBaseUrl, only a staged and
    rehearsed golive.targetVersion is accepted.

    Exit 0: the switch or rollout started. Else the first line on stdout says why (T3 shows it)."""
    def refuse(why):
        print(f'golive: {why}', file=out)
        return 1

    asked, origin = env.get('T3CODE_UPDATE_TARGET_VERSION', '').strip(), env.get('T3CODE_UPDATE_ORIGIN', '')
    if origin not in UPDATE_ORIGINS:
        return refuse(f'T3CODE_UPDATE_ORIGIN is {origin!r}, not one of {", ".join(UPDATE_ORIGINS)}: T3 runs this')
    if asked != cfg.target_version and not cfg.release_base_url:
        return refuse(f'this machine moves to t3 {cfg.target_version} (golive.targetVersion), not t3 {asked or "?"}: '
                      'set golive.releaseBaseUrl to follow newer releases, or set targetVersion, stage, copy and '
                      'rehearse it first')
    if not EXACT_VERSION.match(asked):
        return refuse(f'T3CODE_UPDATE_TARGET_VERSION is {asked!r}, not an exact version')
    target_cfg = cfg.with_target(asked)
    manual = origin == 'manual'
    with_barrier = _has_barrier(target_cfg, adapter)
    if not manual and target_cfg.quiet_command is None and not with_barrier:
        return refuse('automatic updates wait for a quiet point, and the machine file has no golive.quietCommand')
    # The barrier pauses every run within minutes, so a press needs no going over busy ones; an older T3 has none.
    go = manual and not with_barrier
    locks = _active_locks(target_cfg.state_dir)
    if locks is not None:
        if manual:
            why = _takeover_quiet_wait(target_cfg, adapter, asked)
            if why is not None:
                return refuse(why)
        else:
            return refuse(_busy_refusal(locks, manual=False))
    if not manual:
        try:
            gone_back = _went_back(journal.read(target_cfg.state_dir)[0], asked)
        except journal.Damaged:  # the check below names it
            gone_back = None
        if gone_back is not None:
            return refuse(gone_back)
    try:
        server = live.live_server(cfg.home, adapter.service()['mainPid'])
    except (osadapter.AdapterError, live.NotLive):  # the checks below say why
        server = None
    web = webfiles.already_live(cfg.home, server, asked) if server is not None else None
    if web is not None:
        return refuse(f'the web files of t3 {web} are live here already: web files only, no restart')
    # Fast path: if already staged and either rehearsed or migrations are identical, launch switch directly.
    try:
        binary, sha = live.staged_build(target_cfg.stage_dir, asked)
    except live.NotLive:
        binary, sha = None, None
    if sha is not None and webfiles.fits(target_cfg, adapter, asked) is not None:
        print(f'golive: t3 {asked}: web files only, no restart', file=out)  # the rollout below does it
    elif sha is not None:
        code, result = check_mod.run_check(target_cfg, adapter, ssh_clients_ok=manual)
        if result.get('nothing') == 'already-on-target':
            return refuse(f't3 {asked} already runs here')
        if code != 0:
            failed_checks = [c for c in result['checks'] if not c['ok']]
            if len(failed_checks) == 1 and failed_checks[0]['name'] == 'one run at a time' and not result['info']:
                return refuse(_format_busy_text(failed_checks[0]['detail'], manual))
            failed = [f'{c["name"]}: {c["detail"]}' for c in failed_checks]
            return refuse('; '.join(failed + result['info']) or 'the check refused')
        try:
            passed_rehearsal(target_cfg, result['live']['version'], sha)
            can_switch = True
        except journal.Refused as e:
            need_reh, _ = live.rehearsal_needed(result['live']['binary'], binary, result.get('pendingMigrations'))
            failed = None if need_reh else failed_rehearsal(target_cfg, sha)
            can_switch = not need_reh and failed is None
            if not can_switch and not target_cfg.release_base_url:
                return refuse(failed or str(e))
        if can_switch:
            return main_switch(target_cfg, adapter, False, go, out, err, ssh_clients_ok=manual,
                               target=(asked if asked != cfg.target_version else None), automatic=not manual)
    elif not target_cfg.release_base_url:
        code, result = check_mod.run_check(target_cfg, adapter, ssh_clients_ok=manual)
        if result.get('nothing') == 'already-on-target':
            return refuse(f't3 {asked} already runs here')
        failed = [f'{c["name"]}: {c["detail"]}' for c in result['checks'] if not c['ok']]
        return refuse('; '.join(failed + result['info']) or 'the check refused')
    _, why = _rollout_precheck(target_cfg, adapter, asked, manual)
    if why is not None:
        return refuse(why)
    return main_rollout(target_cfg, adapter, False, go, out, err, ssh_clients_ok=manual, target=asked,
                        automatic=not manual)


def _has_barrier(cfg, adapter):
    """Whether the live T3 has the update barrier; False when that cannot be told (the run then says why)."""
    try:
        return barrier.there(cfg, live.live_server(cfg.home, adapter.service()['mainPid']))
    except (journal.Refused, osadapter.AdapterError, live.NotLive):
        return False


FOLLOW_LATER = 75  # EX_TEMPFAIL: a run is going or was just started; ask again on the next wake


def _went_back(runs, version):
    """Why `version` is not tried again on its own: the switch run that began installing it here did not end ok (it
    went back, or stopped). None: no such run."""
    for run in reversed(runs):
        if run['command'] == 'switch' and (run['end'] or {}).get('result') != 'ok' and any(
                s['step'] in ('install-target', 'update') and (s['data'] or {}).get('version') == version
                for s in run['steps']):
            return (f'a switch to t3 {version} went back here ({journal.describe(run)}): not tried again on its own; '
                    f'the next release is, or `t3-golive rollout --target {version}` by hand')
    return None


RUNTIME_STAMP = webfiles.RUNTIME_STAMP  # written into every release by .github/scripts/fork-contracts-stamp.cjs


def _runs_the_same(cfg, running, version):
    """Whether release `version` runs the same code as what is live: the stamp file in the web folder in use (the
    running build's own, or that of a web-only release, which has the running build's server) is the file the
    release's SHA256SUMS lists. False for no stamp, an unreadable one or any doubt."""
    path = os.path.join(webfiles.client(cfg.home, running), RUNTIME_STAMP)
    try:
        with open(path, 'rb') as f:
            stamp = f.read(1024)
        if not re.fullmatch(rb'[0-9a-f]{64}\n', stamp):
            return False
        sums = stage_mod._download_bytes(stage_mod.asset_url(cfg.release_base_url, version, 'SHA256SUMS'),
                                         stage_mod.MAX_SUMS_BYTES)
        listed = stage_mod._parse_sums(sums.decode('utf-8'))
    except (OSError, ValueError, http.client.HTTPException, journal.Refused):
        return False
    return listed.get(RUNTIME_STAMP) == hashlib.sha256(stamp).hexdigest()


def follow(cfg, adapter, tag, out=sys.stdout, err=sys.stderr):
    """`t3-golive follow --target <tag>`: what a wake on "release published" runs (the caretaker's onRelease) until it
    exits 0. 0: this build or a newer one is live (its web files only, when nothing else changed), or it runs the same
    code as the live one (_runs_the_same: skipped, no restart). 75: a golive run is going, or this call started the
    rollout (as an automatic update: it waits for the quiet point); ask again later. 1: refused (the first line says
    why), e.g. a run needs settling, or a switch to this build went back here before (the next release is followed; by hand:
    `t3-golive rollout --target <version>`)."""
    def say(code, line):
        print(f'golive: {line}', file=out)
        return code

    version = tag[1:] if tag.startswith('v') else tag
    if not EXACT_VERSION.match(version):
        return say(1, f'{tag!r} is not a release tag of an exact version')
    if not cfg.release_base_url:
        return say(1, 'following releases needs golive.releaseBaseUrl in the machine file')
    busy = _rollout_busy(cfg.state_dir)
    if busy is not None:
        return say(FOLLOW_LATER, busy)
    try:
        with journal.lock(cfg.state_dir, 'follow', exclusive=False):
            runs, _ = journal.read(cfg.state_dir)
    except journal.Busy as e:
        return say(FOLLOW_LATER, str(e))
    except journal.Damaged as e:
        return say(1, str(e))
    if runs and journal.needs_settling(runs[-1]):
        return say(1, f'{journal.describe(runs[-1])}; {journal.SETTLE_HINT}')
    try:
        svc = adapter.service()
        running = live.live_server(cfg.home, svc['mainPid']) if svc['active'] else None
    except (osadapter.AdapterError, live.NotLive):
        running = None
    if running is not None and live.compare_versions(running['version'], version) >= 0:
        return say(0, f't3 {running["version"]} runs here: {version} or newer is live')
    web = webfiles.already_live(cfg.home, running, version) if running is not None else None
    if web is not None:
        return say(0, f'the web files of t3 {web} are live beside the server t3 {running["version"]}: web files only, '
                      'no restart')
    gone_back = _went_back(runs, version)
    if gone_back is not None:
        return say(1, gone_back)
    if running is not None and _runs_the_same(cfg, running, version):
        return say(0, f't3 {version} runs the same code as t3 {running["version"]}, which runs here: skipped, no restart')
    asked = {'T3CODE_UPDATE_TARGET_VERSION': version, 'T3CODE_UPDATE_ORIGIN': 'automatic'}
    if update_request(cfg, adapter, asked, out, err) != 0:
        return 1
    return say(FOLLOW_LATER, f'started the move to t3 {version}; ask again later')


def main_switch(cfg, adapter, here, owner_says_go, out=sys.stdout, err=sys.stderr, ssh_clients_ok=False, target=None,
                automatic=False):
    if target is not None:
        try:
            cfg = cfg.with_target(target)
        except ValueError as e:
            print(f't3-golive: --target: {e}', file=err)
            return 1
    if not here:
        unit = f't3-golive-switch-{coldcopy._stamp().lower()}'
        try:  # a stop of the unit: SIGTERM to the run only, and time to put T3 back before the unit is killed
            adapter.run_detached(unit, [coldcopy.KIT_BIN, 'switch', '--here']
                                 + (['--target', target] if target is not None else [])
                                 + (['--owner-says-go'] if owner_says_go else [])
                                 + (['--ssh-clients-ok'] if ssh_clients_ok else [])
                                 + (['--automatic'] if automatic else []),
                                 properties=(f'TimeoutStopSec={stop_grace(cfg)}', 'KillMode=mixed'))
        except osadapter.AdapterError as e:
            print(f't3-golive: {e}', file=err)
            return 1
        print(f'started detached as {unit}. Follow it with: journalctl --user -u {unit} -f', file=out)
        return 0
    if adapter.inside_service():
        print(f't3-golive: this runs inside {osadapter.UNIT}; stopping it would kill the switch half-way. Run '
              '`t3-golive switch` without --here (it runs detached).', file=err)
        return 1
    own = adapter.own_unit()
    if own is None or not SWITCH_UNIT.match(own):
        print(f't3-golive: `switch --here` runs only inside its own unit (t3-golive-switch-<time>.service, which '
              f'`t3-golive switch` starts; this runs in {own or "an unknown unit"}): there a stop gives the run time '
              'to put T3 back. Run `t3-golive switch` without --here.', file=err)
        return 1
    cfg = cfg.with_automatic(automatic)
    try:
        def attempt():
            return run_switch(cfg, adapter, owner_says_go, say=_said_to(out), ssh_clients_ok=ssh_clients_ok)
        if automatic:  # rollout.lock: no other update starts between two tries
            with rollout_lock(cfg.state_dir, owner_label=f'switch {cfg.target_version}'):
                result = _until_paused(cfg, adapter, True, attempt, _said_to(out))
        else:
            result = attempt()
    except (journal.Refused, journal.Busy, journal.Unfinished, journal.Damaged) as e:
        print(f't3-golive: {e}', file=err)
        return 1
    except Exception as e:
        notes = ''.join(f'\n{n}' for n in getattr(e, '__notes__', ()))
        print(f't3-golive: the switch failed: {type(e).__name__}: {e}{notes}\n`t3-golive status` says where T3 is; '
              f'{journal.SETTLE_HINT}', file=err)
        return 1
    return 0 if result else 1
