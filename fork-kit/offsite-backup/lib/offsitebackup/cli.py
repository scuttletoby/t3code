"""offsitebackup.cli: init, run, verify and login-check (fork-kit/offsite-backup/README.md).

run    one backup: the newest snapshot of each configured mount, bound read-only over that mount in a private mount
       namespace, then `restic backup` of the configured paths with an upload limit. Refuses a snapshot older than
       its maxAgeHours, a missing mustExist file and a missing repository (it never creates one). Writes the stamp
       file only when restic saved a complete snapshot. It never prunes the repository.
verify restore the verifyPaths of the newest backup to a temporary folder, compare sha256 with the snapshot it was
       made from, open each restored SQLite database (quick_check) and read each .sql.gz dump to its end.
init   create the repository (once, by hand).
login-check  read one small item of the repository with the backup's login; tell the alert channel once when that fails
       and once when it works again (login.py). Never a backup: no stamp.
Plain Python 3 standard library; runs as root.
"""
import contextlib, datetime, fcntl, gzip, hashlib, json, os, re, shutil, sqlite3, stat, struct, subprocess, sys, tempfile, time

from . import config, login

RESTIC = 'restic'          # tests point these at fakes
UNSHARE = 'unshare'
MOUNT = 'mount'
TAG = 'offsite-backup'
NOW = time.time            # tests only
VERIFY_TMP = '/var/tmp'    # tests only


def say(msg):
    print(f'offsite-backup: {msg}', flush=True)


def restic_env(cfg):
    env = {'PATH': os.environ.get('PATH', '/usr/sbin:/usr/bin:/sbin:/bin'), 'HOME': '/root',
           'RESTIC_REPOSITORY': cfg['repository'], 'RESTIC_PASSWORD_FILE': cfg['passwordFile'],
           'RESTIC_CACHE_DIR': cfg['cacheDir'], 'RESTIC_PACK_SIZE': str(cfg['packSizeMiB'])}
    if cfg['rcloneConfig']:
        env['RCLONE_CONFIG'] = cfg['rcloneConfig']
    return env


def newest_snapshot(snap, now):
    """(name, path) of the newest snapshot of one mount; refuses none, or one older than maxAgeHours."""
    pat = re.compile('^' + re.escape(snap['prefix']) + r'(\d{8}T\d{4}(?:\d{2})?)(?:_\d+)?$')
    found = []
    try:
        names = os.listdir(snap['dir'])
    except OSError as e:
        raise SystemExit(f'offsite-backup: snapshots of {snap["mount"]}: cannot read {snap["dir"]}: {e.strerror}')
    for name in names:
        m = pat.match(name)
        if m and os.path.isdir(os.path.join(snap['dir'], name)):
            stamp = m.group(1)
            t = datetime.datetime.strptime(stamp, '%Y%m%dT%H%M%S' if len(stamp) == 15 else '%Y%m%dT%H%M')
            found.append((t.timestamp(), name))
    if not found:
        raise SystemExit(f'offsite-backup: no snapshot {snap["prefix"]}* of {snap["mount"]} in {snap["dir"]}')
    t, name = max(found)
    age_h = (now - t) / 3600
    if age_h > snap['maxAgeHours']:
        raise SystemExit(f'offsite-backup: newest snapshot of {snap["mount"]} ({name}) is {age_h:.1f} h old, '
                         f'more than maxAgeHours {snap["maxAgeHours"]}: the snapshot job is not running')
    return name, os.path.join(snap['dir'], name)


BIND_SCRIPT = ('set -e; m="$1"; shift; while [ "$1" != "--" ]; do '
               '[ "$(readlink -e -- "$2")" = "$2" ] || { echo "unsafe or missing mount: $2" >&2; exit 2; }; '
               '"$m" --bind "$1" "$2"; '
               '"$m" -o remount,bind,ro "$2"; shift 2; done; shift; exec "$@"')


def source_path(path, snapshots, picked):
    """Where path is read from: inside the picked snapshot of its mount, or live."""
    entry = config.mount_of(path, snapshots)
    if entry and entry['mount'] in picked:
        return os.path.join(picked[entry['mount']], os.path.relpath(path, entry['mount']))
    return path


def cmd_run(cfg):
    os.makedirs(os.path.dirname(cfg['lockFile']), exist_ok=True)
    with open(cfg['lockFile'], 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say('another run holds the lock: this one stops')
            return 75
        return run_locked(cfg)


def subvolume_info(fd):
    # linux/btrfs.h: GET_SUBVOL_INFO returns on-disk root flags, UUID and parent UUID.
    info = bytearray(504)
    fcntl.ioctl(fd, 0x81f8943c, info)
    return struct.unpack_from('=Q16s16s', info, 288)


def destroy_snapshot(parent, name):
    # SNAP_DESTROY, vol_args (unused fd, name). Never resolve a path supplied by the data owner.
    args = bytearray(4096)
    struct.pack_into('=8x64s', args, 0, name.encode())
    fcntl.ioctl(parent, 0x5000940f, args)


def recover_snapshots(parent, src, folder):
    """Under the run lock, validate the entire private directory before removing any leftovers."""
    names = os.listdir(parent)
    if not names:
        return
    _, source_uuid, _ = subvolume_info(src)
    for name in names:
        if not re.fullmatch(r'offsite-[0-9a-f]{32}', name):
            raise SystemExit(f'offsite-backup: unexpected entry in {folder}, refusing cleanup')
        fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
        try:
            flags, _, origin = subvolume_info(fd)
            # BTRFS_ROOT_SUBVOL_RDONLY (1), distinct from the create ioctl's SUBVOL_RDONLY (2).
            if os.fstat(fd).st_ino != 256 or not flags & 1 or origin != source_uuid or not any(source_uuid):
                raise SystemExit(f'offsite-backup: {folder}/{name} is not a read-only snapshot of this source')
        finally:
            os.close(fd)
    for name in names:
        say(f'removing interrupted backup snapshot {folder}/{name}')
        destroy_snapshot(parent, name)


@contextlib.contextmanager
def temporary_snapshot(snap):
    """Pin the source by fd. Recover prior runs before taking a fresh snapshot."""
    mount, folder = snap['mount'], snap['dir']
    name = 'offsite-' + os.urandom(16).hex()
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    parent = os.open(folder, flags)
    try:
        st = os.fstat(parent)
        if st.st_uid != 0 or st.st_mode & 0o077 or os.path.realpath(folder) != folder:
            raise SystemExit(f'offsite-backup: {folder} must be a private root-owned directory')
        src = os.open(mount, flags)
        try:
            if os.readlink(f'/proc/self/fd/{src}') != mount or os.fstat(src).st_ino != 256:
                raise SystemExit(f'offsite-backup: {mount} must be a btrfs subvolume root without links')
            recover_snapshots(parent, src, folder)
            # linux/btrfs.h: SNAP_CREATE_V2, vol_args_v2 (fd, transid, SUBVOL_RDONLY, unused, name)
            args = bytearray(4096)
            struct.pack_into('=qQQ32x64s', args, 0, src, 0, 2, name.encode())
            fcntl.ioctl(parent, 0x50009417, args)
        finally:
            os.close(src)
        try:
            yield name, os.path.join(folder, name)
        finally:
            destroy_snapshot(parent, name)
    finally:
        os.close(parent)


def run_locked(cfg):
    try:
        with contextlib.ExitStack() as stack:
            code = save(cfg, stack)
    except OSError as e:
        say(f'backup or snapshot cleanup failed: {e}')
        return 2
    if code != 0:
        say(f'backup failed (exit {code}); stamp not written')
        return code
    os.makedirs(os.path.dirname(cfg['stampFile']), exist_ok=True)
    tmp = cfg['stampFile'] + '.tmp'
    with open(tmp, 'w') as f:
        f.write(datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ') + '\n')
    os.replace(tmp, cfg['stampFile'])
    say('done; stamp written')
    return 0


def save(cfg, stack):
    picked, tags, binds = {}, [], []
    # A parent snapshot has an empty stub for each nested subvolume. Bind parent first.
    for snap in sorted(cfg['snapshots'], key=lambda x: x['mount'].count('/')):
        if snap.get('onDemand'):
            name, path = stack.enter_context(temporary_snapshot(snap))
        else:
            name, path = newest_snapshot(snap, NOW())
        picked[snap['mount']] = path
        tags.append(f'source:{snap["mount"]}={name}')
        binds += [path, snap['mount']]
        say(f'{snap["mount"]} from snapshot {name}')
    for m in cfg['mustExist']:
        src = source_path(m['path'], cfg['snapshots'], picked)
        try:
            st = os.lstat(src)
            entry = config.mount_of(m['path'], cfg['snapshots'])
            if not stat.S_ISREG(st.st_mode) or (entry and entry.get('onDemand') and os.path.realpath(src) != src):
                say(f'{m["path"]} must be a regular file without links')
                return 2
            size = st.st_size
        except OSError:
            say(f'{m["path"]} is missing: refusing to save a backup without it')
            return 2
        if size < m['minBytes']:
            say(f'{m["path"]} is {size} bytes, less than {m["minBytes"]}: refusing (empty or replaced?)')
            return 2
    argv = [RESTIC, 'backup', '--json', '--one-file-system', '--exclude-caches',
            '--limit-upload', str(cfg['limitUploadKiB']), '--tag', TAG]
    for t in tags:
        argv += ['--tag', t]
    if cfg['host']:
        argv += ['--host', cfg['host']]
    for x in cfg['exclude']:
        argv += ['--exclude', x]
    argv += ['--'] + cfg['paths']
    if binds:   # every file of a mount from one instant, recorded under its real path
        argv = [UNSHARE, '--mount', '--propagation', 'private', '--', '/bin/sh', '-c', BIND_SCRIPT, 'sh', MOUNT] \
            + binds + ['--'] + argv
    return backup(argv, restic_env(cfg))


def backup(argv, env):
    p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, text=True)
    summary = None
    for line in p.stdout:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get('message_type') == 'summary':
            summary = msg
        elif msg.get('message_type') == 'error':
            say(f'restic: {msg.get("item", "")}: {msg.get("error", {}).get("message", msg.get("error"))}')
    code = p.wait()
    if summary:
        say('snapshot {} files {} new {} changed {} data added {:.1f} MiB, {:.0f} s'.format(
            str(summary.get('snapshot_id', '?'))[:8], summary.get('total_files_processed'),
            summary.get('files_new'), summary.get('files_changed'), (summary.get('data_added') or 0) / 1048576,
            summary.get('total_duration') or 0))
    if code == 3:
        say('restic saved an incomplete snapshot (some files could not be read): counted as failed')
    if code == 0 and not summary:
        say('restic ended without a summary: counted as failed')
        return 1
    return code


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def check_content(path):
    """A restored database must open and pass quick_check; a dump must read to its end."""
    if path.endswith(('.sqlite', '.db', '.sqlite3')):
        con = sqlite3.connect(path)
        try:
            ok = con.execute('PRAGMA quick_check').fetchone()[0]
            tables = con.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        finally:
            con.close()
        return ok == 'ok', f'sqlite quick_check {ok}, {tables} tables'
    if path.endswith('.sql.gz'):
        n, head = 0, b''
        with gzip.open(path, 'rb') as f:
            for block in iter(lambda: f.read(1 << 20), b''):
                head = head or block[:4096]
                n += len(block)
        good = b'CREATE TABLE' in head or b'dump' in head[:200].lower()
        return good, f'gzip dump reads to the end, {n} bytes'
    return True, ''


def cmd_verify(cfg, paths):
    paths = paths or cfg['verifyPaths']
    if not paths:
        say('no verifyPaths in the machine file and none given')
        return 2
    env = restic_env(cfg)
    out = subprocess.check_output([RESTIC, 'snapshots', '--json', '--tag', TAG], env=env, text=True)
    snaps = sorted(json.loads(out) or [], key=lambda s: s['time'])
    if not snaps:
        say('the repository has no backup yet')
        return 2
    snap = snaps[-1]
    sources = dict(t[len('source:'):].split('=', 1) for t in snap.get('tags') or [] if t.startswith('source:'))
    dirs = {x['mount']: x['dir'] for x in cfg['snapshots']}
    picked = {m: os.path.join(dirs[m], n) for m, n in sources.items() if m in dirs}
    # Before a subvolume split, the old parent snapshot still held these files.
    recorded = [x for x in cfg['snapshots'] if x['mount'] in picked]
    say(f'newest backup {snap["short_id"]} of {snap["time"][:19]}Z, {len(snaps)} backups in the repository')
    target = tempfile.mkdtemp(prefix='offsite-verify-', dir=VERIFY_TMP)
    try:
        for p in paths:   # one call per path: restic 0.16 skipped an empty file among several --include
            subprocess.check_call([RESTIC, 'restore', snap['id'], '--target', target, '--include', p], env=env,
                                  stdout=subprocess.DEVNULL)
        bad, results = 0, []
        for p in paths:   # first every sha256: opening a restored database lets SQLite remove its -wal file
            src = source_path(p, recorded, picked)
            restored = target + p
            files = [restored] if os.path.isfile(restored) else \
                [os.path.join(d, f) for d, _, fs in os.walk(restored) for f in fs]
            below = p.rstrip('/') + '/'
            lost = [m['path'] for m in cfg['mustExist'] if (m['path'] == p or m['path'].startswith(below))
                    and not os.path.isfile(target + m['path'])]
            for m in lost:
                say(f'MISSING {m}: required but absent from the restored backup')
            bad += len(lost)
            if not files and not lost:
                entry = config.mount_of(p, recorded)
                if not entry or not os.path.isdir(picked[entry['mount']]):
                    say(f'MISSING {p}: absent from the restored backup, and there is no source snapshot to look in')
                    bad += 1
                elif os.path.lexists(src):
                    say(f'MISSING {p}: in the source but absent from the restored backup')
                    bad += 1
                else:
                    say(f'OK {p}: not in the source snapshot either (nothing to restore)')
            for r in sorted(files):
                rel = r[len(target):]
                s = src + rel[len(p):]
                rh = sha256(r)
                if os.path.isfile(s):
                    same = rh == sha256(s)
                    note = 'sha256 same as the source' if same else 'sha256 DIFFERS from the source'
                else:
                    same, note = True, 'source gone (snapshot aged out): sha256 not compared'
                results.append((r, rel, os.path.getsize(r), same, note))
        for r, rel, size, same, note in results:
            good, what = check_content(r)
            say(f'{"OK" if same and good else "BAD"} {rel} {size} bytes, {note}{", " + what if what else ""}')
            bad += 0 if same and good else 1
        say('verify passed' if not bad else f'verify FAILED: {bad} bad')
        return 0 if not bad else 1
    finally:
        shutil.rmtree(target)


def main(argv):
    if not argv or argv[0] not in ('init', 'run', 'verify', 'login-check'):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        cfg = config.load()
    except config.MachineFileError as e:
        print(f'offsite-backup: {e}', file=sys.stderr)
        return 2
    if argv[0] == 'run':
        return cmd_run(cfg)
    if argv[0] == 'verify':
        return cmd_verify(cfg, argv[1:])
    if argv[0] == 'login-check':
        return login.check(cfg, [RESTIC], restic_env(cfg), say)
    return subprocess.call([RESTIC, 'init'], env=restic_env(cfg))
