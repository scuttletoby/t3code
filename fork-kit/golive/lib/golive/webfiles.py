"""A release in which only the web app changed goes live beside the running server, with no restart (#3042).

The server serves the folder the link <home>/runtime/web-live names, runtime/versions/<version>/client, while that
version is newer than its own and both were built from the same contracts (apps/server/src/fork/liveWeb.ts). go_live()
puts the staged version's client/ there and sets the link, when the running build and the staged one carry the same
two stamps in client/ (.github/scripts/fork-contracts-stamp.cjs): server.sha256, one hash of everything the server is
built from, and contracts.sha256. The running build's own stamps are compared, never those of the version linked now.

The folder holds client/ and MARK only. Without a t3 and .install-complete it is no runtime to upstream, whose prune
at each server start passes it by, so the link still holds after a restart; the kit removes such folders itself
(tidy). Every step is throwaway (journal.py): the server ignores a link that does not fit it, and the next run does
each step again, so a run that was killed needs no settling. No step has a `version` fact: in a switch or a back that is
the build it verified (back._facts).
"""
import os, re, shutil, time

from golive import check as check_mod, coldcopy, journal, keptruntime, live, osadapter

LINK = 'web-live'
MARK = '.golive-web-only'
TEMP = '.golive-web-'  # not a version name: upstream's install and prune pass it by
SERVER_STAMP, CONTRACTS_STAMP, RUNTIME_STAMP = 'server.sha256', 'contracts.sha256', 'runtime.sha256'
MAX_PAGE = 16 * 1024 * 1024
TRIES, TRY_AGAIN = 3, 1.0  # a busy server gets a few seconds: not served means a restart


def _versions(home):
    return os.path.join(home, 'runtime', 'versions')


def _link(home):
    return os.path.join(home, 'runtime', LINK)


def _read(path, limit=MAX_PAGE):
    try:
        with open(path, 'rb') as f:
            return f.read(limit)
    except OSError:
        return None


def linked(home):
    """The version whose web folder the link names, there or not; None: no link, or one that names something else."""
    if not os.path.islink(_link(home)):
        return None
    folder, name = os.path.split(os.path.realpath(_link(home)))
    versions, version = os.path.split(folder)
    return version if name == 'client' and versions == os.path.realpath(_versions(home)) else None


def same_server(binary, client):
    """Whether the build that runs (its t3) has the server of the build this web folder comes from. A stamp that is
    missing, unreadable or says "none" is never the same."""
    own = os.path.join(os.path.dirname(binary), 'client')
    for name in (SERVER_STAMP, CONTRACTS_STAMP):
        stamp = _read(os.path.join(own, name))
        if stamp is None or not re.fullmatch(rb'[0-9a-f]{64}\n', stamp) or stamp != _read(os.path.join(client, name)):
            return False
    return True


def live_version(home, server):
    """The version whose web files `server` (live.live_server) may serve through the link, or None."""
    version = linked(home)
    try:
        fits = version is not None and live.compare_versions(version, server['version']) > 0
    except ValueError:  # a link set by hand to a folder that is no version
        return None
    client = os.path.realpath(_link(home))
    return version if fits and os.path.isdir(client) and same_server(server['binary'], client) else None


def verified_client(home, server):
    """Linked version and runtime stamp for follow. Only an absent link lets the server's own stamp stand alone."""
    try:
        os.lstat(_link(home))
    except FileNotFoundError:
        return None, _read(os.path.join(os.path.dirname(server['binary']), 'client', RUNTIME_STAMP), 1024)
    except OSError:
        return None, None
    web = live_version(home, server)
    if web is None:
        return None, None
    stamp, why = _read_back(home, server)
    return (web, stamp) if why is None and linked(home) == web else (None, None)


def _read_back(home, server):
    """The stamp actually served alongside the linked page, or why the read-back failed."""
    folder = os.path.realpath(_link(home))
    for path, name in (('/', 'index.html'), (f'/{RUNTIME_STAMP}', RUNTIME_STAMP)):
        want, (got, why) = _read(os.path.join(folder, name)), live.page(server, path, MAX_PAGE)
        if not want:
            return None, f'{folder} has no {name}'
        if got != want:
            return None, why or f'the server serves another {name}'
    return got, None


def not_served(home, server):
    """None when the live server serves the linked build's page and stamp, else why not."""
    return _read_back(home, server)[1]


def already_live(home, server, version):
    """The live web version when it is `version` or newer and is being served, else None."""
    web = live_version(home, server)
    if web is None or live.compare_versions(web, version) < 0 or not_served(home, server) is not None:
        return None
    return web


def told(home, server):
    """One line for check and status, or None when there is no link."""
    if not os.path.lexists(_link(home)):
        return None
    web = live_version(home, server)
    why = not_served(home, server) if web else 'it does not fit this server'
    if why is None:
        return f'web files of t3 {web} are live beside the server t3 {server["version"]} (web files only, no restart)'
    return f'the link {_link(home)} (t3 {linked(home) or "?"}) is not in use: {why}'


def _set_link(run, home, version):
    run.require_step('link the web files')
    temp = _link(home) + '.new'
    if os.path.lexists(temp):
        os.unlink(temp)
    os.symlink(os.path.join('versions', version, 'client'), temp)
    os.replace(temp, _link(home))  # one step: a page load meets the old link or the new one
    keptruntime._fsync_dir(os.path.dirname(_link(home)))


def _unlink(run, home, why):
    with run.step('web-unlink', web=linked(home), why=why, throwaway=True):
        os.unlink(_link(home))
        keptruntime._fsync_dir(os.path.dirname(_link(home)))


def ours(folder):
    """A folder this module made: web files only, no runtime."""
    return (not os.path.islink(folder) and os.path.lexists(os.path.join(folder, MARK))
            and not os.path.lexists(os.path.join(folder, keptruntime.SENTINEL)))


def aside(run, home, version):
    """Move a web-only folder out of a version's place, to a name tidy() deletes whoever left it. Returns its path."""
    run.require_step('move a web-only folder aside')
    to = os.path.join(_versions(home), f'{TEMP}old-{version}-{os.urandom(3).hex()}')
    os.rename(keptruntime.runtime_dir(home, version), to)
    return to


def _install(run, cfg, version):
    """The staged version's client/ in runtime/versions/<version>/, checked byte for byte while it is copied."""
    run.require_step('install the web files')
    target = keptruntime.runtime_dir(cfg.home, version)
    if os.path.lexists(target) and not ours(target):  # a whole runtime, say: upstream's prune may take it any time
        raise RuntimeError(f'{target} is there already and is not a web-only folder')
    source, temp = os.path.join(cfg.stage_dir, version, 'client'), os.path.join(_versions(cfg.home), TEMP + version)
    if os.path.lexists(temp):  # left by a run that was killed
        shutil.rmtree(temp)
    entries = keptruntime._entries(source)
    need = coldcopy.floor_bytes(cfg, cfg.home)[0] + sum(e.get('size', 0) for e in entries)
    if (have := coldcopy._free_bytes(cfg.home)) < need:
        raise RuntimeError(f'{have // coldcopy.MB} MB free for the web files, needs {need // coldcopy.MB} MB')
    os.mkdir(temp, 0o755)
    with open(os.path.join(temp, MARK), 'w', encoding='utf-8') as f:
        f.write(f'{version}\n')
    keptruntime._copy_tree(source, os.path.join(temp, 'client'), entries, verify=True)
    os.chmod(os.path.join(temp, 'client'), 0o755)
    if os.path.lexists(target):
        aside(run, cfg.home, version)
    os.rename(temp, target)
    keptruntime._fsync_dir(_versions(cfg.home))
    return {'folder': target}


def tidy(run, home, keep=()):
    """Delete the web-only folders nothing uses: all but the linked one and `keep` (open pages still load its parts)."""
    kept = {linked(home), *keep}
    for name in sorted(os.listdir(_versions(home))):
        folder = os.path.join(_versions(home), name)
        if name in kept or not (name.startswith(TEMP) or ours(folder)):
            continue
        with run.step('web-tidy', folder=folder, throwaway=True):
            shutil.rmtree(folder if name.startswith(TEMP) else aside(run, home, name))


def after_move(run, cfg, adapter, say):
    """After a switch or a way back: remove a link that does not fit the server that runs now. Never raises: T3 is
    verified, and the server ignores such a link."""
    try:
        if os.path.lexists(_link(cfg.home)):
            server = live.live_server(cfg.home, adapter.service()['mainPid'])
            if live_version(cfg.home, server) is None:
                _unlink(run, cfg.home, f't3 {server["version"]} runs now')
        tidy(run, cfg.home)
    except (OSError, live.NotLive, osadapter.AdapterError) as e:
        say(f'the web files link was not tidied up: {type(e).__name__}: {e}')


def fits(cfg, adapter, version):
    """The live server when only web files changed between it and the staged `version`, else None."""
    try:
        server = live.live_server(cfg.home, adapter.service()['mainPid'])
        newer = live.compare_versions(version, server['version']) > 0
    except (live.NotLive, osadapter.AdapterError, ValueError):  # the normal way's checks say what is wrong
        return None
    staged = os.path.join(cfg.stage_dir, version, 'client')
    return server if newer and same_server(server['binary'], staged) else None


def go_live(cfg, adapter, say):
    """Put the staged cfg.target_version live as web files only. Returns the version live now, or None: the normal
    switch has to do it (more than web files changed, or they are not served: then the link is removed again)."""
    from golive import prune  # it uses this module
    home, version = cfg.home, cfg.target_version
    server = fits(cfg, adapter, version)
    if server is None or check_mod.server_changed(cfg, adapter, server) is not None:
        return None
    if web := already_live(home, server, version):
        say(f'web files of t3 {web} are live already: web files only, no restart')
        return web
    before = live_version(home, server)
    with journal.run(cfg.state_dir, 'web-live') as run:
        try:
            with run.step('web-install', web=version, throwaway=True) as facts:
                facts.update(_install(run, cfg, version))
            with run.step('web-link', web=version, before=before, throwaway=True):
                _set_link(run, home, version)
            with run.step('web-read-back', web=version, throwaway=True) as facts:
                for n in range(TRIES):
                    time.sleep(TRY_AGAIN if n else 0)
                    why = facts['problem'] = not_served(home, server)
                    if why is None:
                        break
        except (OSError, RuntimeError, ValueError) as e:
            why = f'{type(e).__name__}: {e}'
        if why is not None:
            if linked(home) == version:  # an older link stays when this one was never set
                _unlink(run, home, why)
            say(f'only web files changed in t3 {version}, but they are not live: {why}. '
                'Going on with the normal switch')
            return None
        say(f'web files of t3 {version} are live beside the server t3 {server["version"]}: web files only, no restart')
        try:
            tidy(run, home, keep=(before,))
        except OSError as e:
            say(f'old web files were not removed: {e}')
        if cfg.keep_staged is not None:
            prune.staged_releases(run, cfg, say, throwaway=True)
    return version
