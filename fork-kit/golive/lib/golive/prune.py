"""Old copies go after a verified switch (#1628): the newest `golive.keepCopies` known-good copies stay, older ones
are removed, so `backupDir` does not grow by a whole copy of the home with every `copy` and `switch`.

Only `run_switch` calls it, as its last journalled steps, after verify passed and the post hooks ran: a switch that
failed, went back, was stopped or noted a stop signal prunes nothing. Read first, then each removal is its own step
`prune` ({path, bytes, kind} journalled before, `removed` or `error` after):

- A copy is a `t3-copy-*` or `t3-switch-*` folder with a whole manifest of this home (back.copies, in back's order,
  newest first). It is known good when the journal run its manifest names made it and finished its copy steps
  (copy: cold-copy, read-back, manifest and its verify done; switch: cold-copy, read-back and manifest done). Only
  known-good copies are counted. Once `keepCopies` of them are counted, every older copy goes, except the copy the
  live server was last switched from and the copy `t3-golive back` names (W1's: the newest), which always stay. A
  folder without a whole manifest (unfinished, or from a kit whose manifest this kit cannot read) or of another home
  is never counted and never removed here.
- A copy is first renamed to `.removing-<name>` (it is then no copy to `back`, `rehearse` or this count), then
  removed. A removal stopped half-way leaves a `.removing-*` folder that the next prune finishes first.
- `*.tar.zst` archives (hand copies from before the kit) go once `keepCopies` known-good copies are counted, and only
  those older than the oldest of them: every `*.tar.zst` file right in `backupDir`, whatever its name.
- `t3-rehearsal/` (the next rehearsal makes it again) goes only through rehearse's own guard and removal (its mark,
  no mount, no link, no server on it; the mark goes last).

When keepStaged is set, the last steps also prune staged release pairs under the stage lock. Each folder and
archive has its own step, so an interrupted pair remains identifiable until the archive step finishes.

Nothing is removed while a restore stopped half-way (its record names a copy), the journal cannot be read, the mount
list cannot be read, or a folder holds a mount point or is a link. A failure is journalled and said; it never fails
the verified switch (the folder is already `.removing-*`, or still whole).
"""
import functools, os, shutil, stat, sys

from golive import back as back_mod, coldcopy, journal, live, osadapter, rehearse, stage, webfiles
from golive.config import EXACT_VERSION

REMOVING = coldcopy.REMOVING
ROLLOUT_COPY_MARK = coldcopy.ROLLOUT_COPY_MARK
ARCHIVE = '.tar.zst'
MB = coldcopy.MB


def _bytes(path):
    """Bytes of a file or a folder tree (links not followed); what cannot be read counts 0."""
    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            return os.lstat(path).st_size
    except OSError:
        return 0
    size = 0
    for d, _, names in os.walk(path):
        for n in names:
            try:
                size += os.lstat(os.path.join(d, n)).st_size
            except OSError:
                pass
    return size


def _done(run):
    return {s['step'] for s in run['steps'] if s['phase'] == 'done'}


def known_good(folder, manifest, runs):
    """True when the journal run that `manifest` names made this folder and finished its copy steps."""
    rid = manifest.get('runId')
    run = next((r for r in runs if isinstance(rid, str) and r['id'] == rid), None)
    if run is None or run['command'] not in ('copy', 'switch'):
        return False
    dest = next(((s['data'] or {}).get('dest') for s in run['steps']
                 if (s['step'], s['phase']) == ('cold-copy', 'started')), None)
    if not isinstance(dest, str) or os.path.normpath(dest) != os.path.normpath(folder):
        return False
    need = {'cold-copy', 'read-back', 'manifest'} | ({'verify'} if run['command'] == 'copy' else set())
    return need <= _done(run)


def _last_stop(runs):
    """The stop record of the newest verified switch, naming its old version and rollback copy. A switch
    that found its target already live (switch._adopt) stopped nothing and took no copy: the one before it counts."""
    for r in reversed(runs):
        if r['command'] == 'switch' and any((s['step'], s['phase']) == ('verify', 'done') for s in r['steps']):
            stop = next((s['data'] for s in r['steps'] if (s['step'], s['phase']) == ('stopping', 'started')), None)
            if stop or not any((s['data'] or {}).get('adopted') for s in r['steps']):
                return stop or {}
    return {}


def live_from(runs):
    return _last_stop(runs).get('copy')


def _raise(error):
    raise error


def _unsafe(cfg, path, points, staged=False, archive=False):
    """Why `path` must not be removed (a link, on another disk, the live home in it, a mount point at or
    under it), or None; and its (st_dev, st_ino)."""
    try:
        here = os.lstat(path)
        top = os.stat(cfg.stage_dir if staged else cfg.backup_dir)
    except OSError as e:
        return f'cannot be read ({e.strerror})', None
    ident = (here.st_dev, here.st_ino)
    if archive:
        if not stat.S_ISREG(here.st_mode) or here.st_nlink != 1:
            return 'a link or not a plain archive', ident
    elif not stat.S_ISDIR(here.st_mode):
        return 'a link or not a folder', ident
    if here.st_dev != top.st_dev:
        return 'a mount point', ident
    real, home = os.path.realpath(path), os.path.realpath(cfg.home)
    if os.path.commonpath([real, home]) == real:
        return 'holds the live T3 home', ident
    if any(os.path.commonpath([real, os.path.normpath(m)]) == real for m in points):
        return 'a mount point is in it', ident
    if archive:
        return None, ident
    if staged:
        for folder in (cfg.state_dir, cfg.backup_dir):
            if os.path.commonpath([real, os.path.realpath(folder)]) == real:
                return 'holds kit state or backups', ident
        for d, dirs, files in os.walk(path, onerror=_raise):
            for name in dirs + files:
                entry = os.lstat(os.path.join(d, name))
                plain = stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1
                if entry.st_dev != here.st_dev or not (stat.S_ISDIR(entry.st_mode) or plain):
                    return 'contains a link, special file or mount', ident
        return None, ident
    for d, _, _ in os.walk(path):
        try:
            if os.lstat(d).st_dev != here.st_dev:
                return f'{d} in it is on another disk', ident
        except OSError:
            pass
    return None, ident


def plan(cfg, keep=()):
    """Read only. keep: folders that stay whatever the count (the copy just made). Returns {'keep': [folders kept,
    newest first], 'good': n known good among them, 'remove': [(path, kind)], 'skip': [(path, why)], 'why': None, or
    why nothing is removed at all}."""
    out = {'keep': [], 'good': 0, 'remove': [], 'skip': [], 'why': None}
    if os.path.lexists(os.path.join(cfg.home, 'userdata', coldcopy.RESTORE_MARK)):
        out['why'] = 'a restore stopped half-way (its record names a copy)'
        return out
    try:
        names = sorted(os.listdir(cfg.backup_dir))
    except FileNotFoundError:
        return out
    try:
        runs = journal.read(cfg.state_dir)[0]
    except (journal.Damaged, OSError) as e:
        out['why'] = f'the journal cannot be read ({e})'
        return out
    try:
        points = osadapter.mount_points()
    except osadapter.Unsupported as e:
        out['why'] = f'the mount list cannot be read ({e})'
        return out
    out['points'] = points
    out['remove'] += [(f, 'unfinished removal') for f in coldcopy.leftovers(cfg.backup_dir)]  # always finished
    found = back_mod.copies(cfg)
    live_copy = live_from(runs)
    live_norm = os.path.normpath(live_copy) if live_copy else None
    found_norms = {os.path.normpath(f) for f, _ in found}
    keep_norms = {os.path.normpath(p) for p in keep if p}
    # Always protect the rollback copy of the current live version (live_from(runs)) and any caller-named copies.
    # Only fall back to protecting found[0] when no live switch backup is present on disk yet.
    if live_norm and live_norm in found_norms:
        protect = {live_norm} | keep_norms
    else:
        protect = ({os.path.normpath(found[0][0])} if found else set()) | keep_norms

    # Also find any incomplete/abandoned rollout scratch copies (marked with ROLLOUT_COPY_MARK) not in `found`.
    for n in names:
        if not n.startswith(('t3-copy-', 't3-switch-')):
            continue
        folder = os.path.join(cfg.backup_dir, n)
        norm = os.path.normpath(folder)
        if norm in found_norms or norm in protect:
            continue
        if not os.path.islink(folder) and os.path.isdir(folder) and os.path.lexists(
                os.path.join(folder, ROLLOUT_COPY_MARK)):
            out['remove'].append((folder, 'rollout copy'))

    # Count protected copies first so the live rollback copy satisfies keepCopies before older/scratch copies.
    kept_set = set()
    oldest = None
    for folder, m in found:
        if os.path.normpath(folder) in protect:
            kept_set.add(folder)
            if known_good(folder, m, runs):
                out['good'] += 1
                try:
                    mt = os.lstat(os.path.join(folder, coldcopy.MANIFEST)).st_mtime
                    oldest = mt if oldest is None else min(oldest, mt)
                except OSError:
                    pass
    for folder, m in found:
        if folder in kept_set:
            continue
        is_rollout_scratch = os.path.lexists(os.path.join(folder, ROLLOUT_COPY_MARK))
        if is_rollout_scratch:
            out['remove'].append((folder, 'rollout copy'))
            continue
        if out['good'] >= cfg.keep_copies:
            out['remove'].append((folder, 'copy'))
            continue
        kept_set.add(folder)
        if known_good(folder, m, runs):
            out['good'] += 1
            try:
                mt = os.lstat(os.path.join(folder, coldcopy.MANIFEST)).st_mtime
                oldest = mt if oldest is None else min(oldest, mt)
            except OSError:
                pass
    out['keep'] = [folder for folder, _ in found if folder in kept_set]
    if out['good'] >= cfg.keep_copies and oldest is not None:
        for n in names:
            path = os.path.join(cfg.backup_dir, n)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if n.endswith(ARCHIVE) and stat.S_ISREG(st.st_mode) and st.st_mtime < oldest:
                out['remove'].append((path, 'archive'))
    vetted = []
    for path, kind in out['remove']:  # checked again in its step
        why = None if kind == 'archive' else _unsafe(cfg, path, points)[0]
        if why:
            out['skip'].append((path, why))
        else:
            vetted.append((path, kind))
    out['remove'] = vetted
    root = os.path.join(cfg.backup_dir, rehearse.REHEARSAL)
    if os.path.lexists(root):
        if sys.version_info < rehearse.MIN_PYTHON:
            out['skip'].append((root, f'needs Python {".".join(map(str, rehearse.MIN_PYTHON))} or newer'))
        else:
            try:
                rehearse._guard_old(cfg, root)
                out['remove'].append((root, 'rehearsal'))
            except Exception as e:  # refused, or it cannot tell: left as it is
                out['skip'].append((root, f'{e}' if isinstance(e, journal.Refused) else f'{type(e).__name__}: {e}'))
    return out


def _stage_plan(cfg, keep):
    """Under the stage lock. Re-read the copies that actually survived, including failed backup removals."""
    out = {'remove': [], 'skip': [], 'archives': {}}
    root = cfg.stage_dir
    if os.path.islink(root):
        raise journal.Refused(f'{root} is a link')
    try:
        names = set(os.listdir(root))
    except FileNotFoundError:
        return out
    if not names:
        return out
    if os.path.lexists(os.path.join(cfg.home, 'userdata', coldcopy.RESTORE_MARK)):
        raise journal.Refused('a restore stopped half-way')
    runs, note = journal.read(cfg.state_dir)
    if note:
        raise journal.Refused(note)
    active, pending = live.service_state(cfg.home)
    if pending:
        raise journal.Refused('a service update is pending')
    pins = {active, cfg.target_version, cfg.pinned_version, _last_stop(runs).get('version'), webfiles.linked(cfg.home)}
    for folder, manifest in back_mod.copies(cfg):
        version = manifest.get('liveVersion')
        if not isinstance(version, str) or not EXACT_VERSION.fullmatch(version):
            raise journal.Refused(f'cannot tell which release {folder} needs')
        pins.add(version)
    pins |= {back_mod.base_of(v) for v in pins if v}  # W2, including after a W1 restore

    # Only a staged pair starts a removal. A prior folder step also identifies its orphan archive if the
    # process stopped between steps. Never take a path from the journal as a deletion target.
    started = set()
    for run in runs:
        for step in run['steps']:
            data = step['data'] or {}
            if step['step'] == 'prune':
                if step['phase'] == 'started' and data.get('kind') == 'staged release':
                    started.add(data['path'])
                elif step['phase'] == 'done' and data.get('finishedStage'):
                    started.discard(data['finishedStage'])
    versions = names | {os.path.basename(path) for path in started}
    points = out['points'] = osadapter.mount_points()
    releases, unfinished = [], []
    for version in sorted(versions):
        if version in pins or not EXACT_VERSION.fullmatch(version) or '-' not in version.split('+')[0]:
            continue  # all upstream stables stay for W3
        archive = stage._archive_name(version)
        folder = os.path.join(root, version)
        paths = []
        if REMOVING + version in names and folder in started:
            paths.append((REMOVING + version, 'staged release'))
        if REMOVING + archive in names and folder in started:
            paths.append((REMOVING + archive, 'staged archive'))
        if version not in names and folder in started and archive in names:
            paths.append((archive, 'staged archive'))
        partial = bool(paths)
        if not partial:
            if version not in names or archive not in names:
                continue
            if REMOVING + version in names or REMOVING + archive in names:
                out['skip'].append((folder, 'an unrecognized removal is already there'))
                continue
            paths = [(version, 'staged release'), (archive, 'staged archive')]
        pair = []
        for name, kind in paths:
            path = os.path.join(root, name)
            why, _ = _unsafe(cfg, path, points, staged=True, archive=kind == 'staged archive')
            if why:
                out['skip'].append((path, why))
                break
            pair.append((path, kind))
            if kind == 'staged archive':
                out['archives'][path] = folder
        else:
            if partial:
                unfinished.extend(pair)
            elif os.path.isfile(os.path.join(folder, 't3')):
                releases.append((version, pair))
    releases.sort(key=functools.cmp_to_key(lambda a, b: live.compare_versions(a[0], b[0])), reverse=True)
    out['remove'] = unfinished + [item for _, pair in releases[keep:] for item in pair]
    return out


def preview_stage(cfg, keep, say):
    """Use exactly the switch planner without creating either lock file, a journal or any kit folder."""
    if keep is None:
        keep = cfg.keep_staged
    if keep is None:
        say('staged release cleanup is off (0 bytes); preview with --keep N')
        return
    if keep < 0:
        raise journal.Refused('--keep must be >= 0')
    with journal.lock(cfg.state_dir, 'stage-plan', exclusive=False, create=False), \
            stage._stage_lock(cfg.state_dir, create=False):
        plan = _stage_plan(cfg, keep)
        total = 0
        for path, kind in plan['remove']:
            size = _bytes(path)
            total += size
            say(f'would remove {kind} {path} ({size} bytes)')
        for path, why in plan['skip']:
            say(f'left {path}: {why}')
        say(f'would remove {len(plan["remove"])} paths ({total} bytes)')


def _remove_path(cfg, path, kind, points):
    """Rename a copy or staged path before deleting it. An interrupted removal is already aside."""
    staged, archive = kind in ('staged release', 'staged archive'), kind == 'staged archive'
    parent = cfg.stage_dir if staged else cfg.backup_dir
    why, ident = _unsafe(cfg, path, points, staged, archive)
    if why:
        raise RuntimeError(f'{path}: {why}; not removed')
    if kind in ('copy', 'rollout copy') or (staged and not os.path.basename(path).startswith(REMOVING)):
        aside = os.path.join(parent, REMOVING + os.path.basename(path))
        if os.path.lexists(aside):
            raise RuntimeError(f'{aside} is there already; {path} not removed')
        os.rename(path, aside)
        coldcopy._fsync_dir(parent)
        path = aside
    st = os.lstat(path)
    if (st.st_dev, st.st_ino) != ident or not (stat.S_ISREG if archive else stat.S_ISDIR)(st.st_mode):
        raise RuntimeError(f'{path} changed during the removal; what is there now was left as it is')
    if archive:
        os.unlink(path)
    else:
        shutil.rmtree(path)  # never follows a link
    coldcopy._fsync_dir(parent)
    return path


def _execute(run, cfg, p, say, stopped=lambda: False, throwaway=False, quiet_empty=False, removed=None):
    removed = [] if removed is None else removed
    for path, kind in p['remove']:
        if stopped():
            say('prune: a stop was asked: the rest is left for the next prune')
            break
        size = _bytes(path)
        extra = {'throwaway': True} if throwaway else {}
        with run.step('prune', path=path, bytes=size, kind=kind, **extra) as facts:
            try:
                if kind == 'archive':
                    os.unlink(path)
                    coldcopy._fsync_dir(cfg.backup_dir)
                elif kind == 'rehearsal':
                    rehearse._remove(path, rehearse._guard_old(cfg, path))
                else:
                    facts['aside'] = _remove_path(cfg, path, kind, p['points'])
                if kind == 'staged archive':
                    facts['finishedStage'] = p['archives'][path]
                facts['removed'] = True
                removed.append(path)
                say(f'removed {kind} {path} ({size / MB:.1f} MB)')
            except Exception as e:
                facts['error'] = f'{type(e).__name__}: {e}'[:500]
                say(f'could not remove {kind} {path}: {facts["error"]}')
                if kind == 'staged release':
                    break  # leave its archive intact until the folder removal succeeds
    for path, why in p['skip']:
        say(f'left {path}: {why}')
    if 'good' in p and (not quiet_empty or removed or p['skip']):
        say(f'old copies: {p["good"]} known-good of {len(p["keep"])} kept (keepCopies {cfg.keep_copies}): '
            + (', '.join(p['keep']) or 'none'))
    return removed


def after_switch(run, cfg, dest, say, stopped=lambda: False):
    """The last steps of a verified switch (dest: its copy): prune as planned; stopped() true (a stop signal noted)
    ends it before the next removal. Returns [removed paths]; never raises an Exception."""
    try:
        p = plan(cfg, keep=(dest,))
    except Exception as e:
        say(f'old copies: not pruned ({type(e).__name__}: {e}); nothing was removed')
        return []
    if p['why']:
        say(f'old copies: not pruned: {p["why"]}; nothing was removed')
        return []
    removed = []
    try:
        _execute(run, cfg, p, say, stopped=stopped, throwaway=False, quiet_empty=False, removed=removed)
    except Exception as e:  # the journal cannot be written (a full disk on the state folder): nothing is lost
        say(f'old copies: pruning stopped ({type(e).__name__}: {e}); the switch is verified, and what is left goes at '
            'the next verified switch')
        return removed
    if cfg.keep_staged is not None and not stopped():
        staged_releases(run, cfg, say, stopped=stopped, removed=removed)
    return removed


def staged_releases(run, cfg, say, **how):
    """The staged releases keepStaged does not keep, after a verified switch or a web-only release. Never raises an
    Exception."""
    try:
        with stage._stage_lock(cfg.state_dir):
            _execute(run, cfg, _stage_plan(cfg, cfg.keep_staged), say, **how)
    except Exception as e:
        say(f'old staged releases: pruning stopped ({type(e).__name__}: {e}); what is live is verified')


def before_copy(run, cfg, say=print, keep=()):
    """Prune old copies beyond keepCopies (plus leftover .removing-* and abandoned rollout copies) inside an open
    copy or switch run BEFORE the space check and pre-copy. Never deletes the rollback copy of the live version
    (live_from(runs)) and skips when an earlier run needs settling or a restore stopped half-way. Every step is
    throwaway=True so a subsequent refusal needs no settling."""
    try:
        runs = [r for r in journal.read(cfg.state_dir)[0] if r['id'] != run.id]
    except (journal.Damaged, OSError):
        return []
    if runs and journal.needs_settling(runs[-1]):
        return []
    try:
        p = plan(cfg, keep=keep)
    except Exception as e:
        say(f'old copies: not pruned before copy ({type(e).__name__}: {e})')
        return []
    if p['why'] or not p['remove']:
        return []
    return _execute(run, cfg, p, say, throwaway=True, quiet_empty=True)


def run_prune(cfg, say=print, keep=()):
    """Standalone/pre-rollout prune in a scratch journal run (needs no settling if interrupted): drops abandoned
    pre-copies, finishes half-removed folders, removes stale rehearsal and old copies beyond keepCopies while
    always keeping the rollback copy of the current live version. Returns [removed paths]; never raises."""
    try:
        with journal.run(cfg.state_dir, 'prune', scratch=True) as run:
            runs = [r for r in journal.read(cfg.state_dir)[0] if r['id'] != run.id]
            if runs and journal.needs_settling(runs[-1]):
                return []
            coldcopy.drop_left_pre_copies(run, cfg.backup_dir, cfg.state_dir)
            p = plan(cfg, keep=keep)
            if p['why']:
                return []
            return _execute(run, cfg, p, say, throwaway=True, quiet_empty=True)
    except (journal.Busy, journal.Unfinished, journal.Damaged, OSError) as e:
        say(f'old copies: not pruned ({e})')
        return []
    except Exception as e:
        say(f'old copies: not pruned ({type(e).__name__}: {e})')
        return []


def remove_rehearsal(cfg, say=print):
    """Safely remove `<backupDir>/t3-rehearsal` under rehearse's own guard if present. Never raises."""
    root = os.path.join(cfg.backup_dir, rehearse.REHEARSAL)
    if not os.path.lexists(root):
        return False
    if sys.version_info < rehearse.MIN_PYTHON:
        return False
    try:
        checked = rehearse._guard_old(cfg, root)
        if checked is not None:
            size = _bytes(root)
            rehearse._remove(root, checked)
            say(f'removed rehearsal {root} ({size / MB:.1f} MB)')
            return True
    except Exception as e:
        say(f'could not remove rehearsal {root}: {e}')
    return False


def drop_rollout_copy(cfg, copy_dir, say=print):
    """Remove a copy created by a rollout that failed or stopped before the switch verified: never removes the live
    rollback copy (live_from(runs)) or anything while a restore stopped half-way. Uses rename-to-.removing-* then
    rmtree inside a scratch journal step. Never raises."""
    if not copy_dir or not os.path.lexists(copy_dir):
        return False
    if os.path.lexists(os.path.join(cfg.home, 'userdata', coldcopy.RESTORE_MARK)):
        say(f'left rollout copy {copy_dir}: a restore stopped half-way')
        return False
    try:
        with journal.run(cfg.state_dir, 'prune', scratch=True) as run:
            runs = journal.read(cfg.state_dir)[0]
            live_copy = live_from(runs)
            if live_copy and os.path.normpath(live_copy) == os.path.normpath(copy_dir):
                say(f'left {copy_dir}: it is the rollback copy of the live server')
                return False
            points = osadapter.mount_points()
            size = _bytes(copy_dir)
            with run.step('prune', path=copy_dir, bytes=size, kind='rollout copy', throwaway=True) as facts:
                try:
                    facts['aside'] = _remove_path(cfg, copy_dir, 'rollout copy', points)
                    facts['removed'] = True
                    say(f'removed rollout copy {copy_dir} ({size / MB:.1f} MB)')
                    return True
                except Exception as e:
                    facts['error'] = f'{type(e).__name__}: {e}'[:500]
                    say(f'could not remove rollout copy {copy_dir}: {facts["error"]}')
                    return False
    except Exception as e:
        say(f'could not remove rollout copy {copy_dir}: {e}')
        return False
