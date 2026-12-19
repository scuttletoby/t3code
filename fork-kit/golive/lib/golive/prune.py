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
  those older than the oldest of them.
- `t3-rehearsal/` (the next rehearsal makes it again) goes only through rehearse's own guard and removal (its mark,
  no mount, no link, no server on it; the mark goes last).

Nothing is removed while a restore stopped half-way (its record names a copy), the journal cannot be read, the mount
list cannot be read, or a folder holds a mount point or is a link. A failure is journalled and said; it never fails
the verified switch (the folder is already `.removing-*`, or still whole).
"""
import os, shutil, stat, sys

from golive import back as back_mod, coldcopy, journal, osadapter, rehearse

REMOVING = coldcopy.REMOVING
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


def live_from(runs):
    """The copy of the newest switch whose verify passed: the copy the live server was last switched from. A switch
    that found its target already live (switch._adopt) stopped nothing and took no copy: the one before it counts."""
    for r in reversed(runs):
        if r['command'] == 'switch' and any((s['step'], s['phase']) == ('verify', 'done') for s in r['steps']):
            copy = next(((s['data'] or {}).get('copy') for s in r['steps']
                         if (s['step'], s['phase']) == ('stopping', 'started')), None)
            if copy is not None or not any((s['data'] or {}).get('adopted') for s in r['steps']):
                return copy
    return None


def _unsafe(cfg, path, points):
    """Why `path` must not be removed (a link, not on backupDir's disk, the live home in it, a mount point at or
    under it), or None; and its (st_dev, st_ino)."""
    try:
        here = os.lstat(path)
        top = os.stat(cfg.backup_dir)
    except OSError as e:
        return f'cannot be read ({e.strerror})', None
    ident = (here.st_dev, here.st_ino)
    if not stat.S_ISDIR(here.st_mode):
        return 'a link or not a folder', ident
    if here.st_dev != top.st_dev:
        return 'a mount point', ident
    real, home = os.path.realpath(path), os.path.realpath(cfg.home)
    if os.path.commonpath([real, home]) == real:
        return 'holds the live T3 home', ident
    if any(os.path.commonpath([real, os.path.normpath(m)]) == real for m in points):
        return 'a mount point is in it', ident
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
    protect = {os.path.normpath(p) for p in (live_from(runs), found[0][0] if found else None, *keep) if p}
    oldest = None
    for folder, m in found:
        if out['good'] >= cfg.keep_copies and folder not in protect:
            out['remove'].append((folder, 'copy'))
            continue
        out['keep'].append(folder)
        if known_good(folder, m, runs):
            out['good'] += 1
            try:
                oldest = os.lstat(os.path.join(folder, coldcopy.MANIFEST)).st_mtime
            except OSError:
                pass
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


def _remove_folder(cfg, path, kind, points):
    """Inside a step: a copy is renamed to .removing-<name> first (no copy any more), then removed; an unfinished
    removal is removed. Returns the folder removed."""
    why, ident = _unsafe(cfg, path, points)
    if why:
        raise RuntimeError(f'{path}: {why}; not removed')
    if kind == 'copy':
        aside = os.path.join(cfg.backup_dir, REMOVING + os.path.basename(path))
        if os.path.lexists(aside):
            raise RuntimeError(f'{aside} is there already; {path} not removed')
        os.rename(path, aside)
        coldcopy._fsync_dir(cfg.backup_dir)
        path = aside
    st = os.lstat(path)
    if (st.st_dev, st.st_ino) != ident or not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f'{path} changed during the removal; what is there now was left as it is')
    shutil.rmtree(path)  # never follows a link
    coldcopy._fsync_dir(cfg.backup_dir)
    return path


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
    for path, kind in p['remove']:
        if stopped():
            say('old copies: a stop was asked: the rest is left for the next verified switch')
            break
        size = _bytes(path)
        with run.step('prune', path=path, bytes=size, kind=kind) as facts:
            try:
                if kind == 'archive':
                    os.unlink(path)
                    coldcopy._fsync_dir(cfg.backup_dir)
                elif kind == 'rehearsal':
                    rehearse._remove(path, rehearse._guard_old(cfg, path))
                else:
                    facts['aside'] = _remove_folder(cfg, path, kind, p['points'])
                facts['removed'] = True
                removed.append(path)
                say(f'removed {kind} {path} ({size / MB:.1f} MB)')
            except Exception as e:
                facts['error'] = f'{type(e).__name__}: {e}'[:500]
                say(f'could not remove {kind} {path}: {facts["error"]}')
    for path, why in p['skip']:
        say(f'left {path}: {why}')
    say(f'old copies: {p["good"]} known-good of {len(p["keep"])} kept (keepCopies {cfg.keep_copies}): '
        + (', '.join(p['keep']) or 'none'))
    return removed
