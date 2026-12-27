"""A boot that does not wait on a full /tmp (fork-kit/update-policy/README.md, The temp folder at boot).

systemd-tmpfiles-setup.service empties /tmp at every boot (`D /tmp` in tmp.conf), one file at a time, and the boot
waits for it: with two million entries on a hard disk that took an hour, with no network and no CI runner until
it was done. `aside` (update-policy-tmp-aside.service, early in the boot, after the local filesystems and before
systemd-tmpfiles-setup) renames the old /tmp in one step into a trash folder on the same filesystem and makes a new,
empty /tmp; tmpfiles then has nothing to wait for. `trash` (update-policy-tmp-trash.service, after the boot, at
idle priority) deletes the trash.

The old /tmp is only taken while no process of this boot can use it: `aside` refuses once systemd-tmpfiles-setup
has run in this boot (from then on services and logins use /tmp). It leaves /tmp in place, and tmpfiles empties it
as before, when /tmp is a mount point or holds one, is a link, is empty, or the rename fails (another filesystem);
so it never makes a boot slower or stops one.
"""
import os, re, shutil, subprocess, time

TRASH = '/var/lib/update-policy/tmp-trash'
TMPFILES_UNIT = 'systemd-tmpfiles-setup.service'


def tmpfiles_done():
    """True when systemd-tmpfiles-setup is not still to come in this boot (or that cannot be told: True, so /tmp
    stays where it is). Before it, while this boot's transaction waits for us, systemd says 'inactive'."""
    try:
        r = subprocess.run(['systemctl', 'is-active', TMPFILES_UNIT], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return r.stdout.strip() != 'inactive'


def _unescape(path):
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), path)


def mount_points(mountinfo='/proc/self/mountinfo'):
    """Every mount point of this mount namespace (field 5 of mountinfo); None when it cannot be read."""
    try:
        with open(mountinfo, encoding='utf-8', errors='surrogateescape') as f:
            return [_unescape(line.split()[4]) for line in f if len(line.split()) > 4]
    except OSError:
        return None


def boot_id():
    try:
        with open('/proc/sys/kernel/random/boot_id', encoding='ascii') as f:
            return f.read().strip().replace('-', '')[:12] or 'unknown'
    except OSError:
        return 'unknown'


def aside(root='/', log=print, done=tmpfiles_done, mounts=None, now=time.time):
    """Moves the old /tmp under ROOT into the trash and makes an empty one. Exit code: 0 moved or left in place
    (tmpfiles then empties it as before), 2 refused (not early in a boot)."""
    if done():
        log(f'tmp-aside: refused: {TMPFILES_UNIT} already ran in this boot, so processes may use /tmp now; it only '
            'runs early in a boot (update-policy-tmp-aside.service)')
        return 2
    tmp = os.path.join(root, 'tmp')
    trash = os.path.join(root, TRASH.lstrip('/'))
    points = mount_points() if mounts is None else mounts
    if points is None:
        log('tmp-aside: /tmp left in place: the mount list cannot be read')
        return 0
    held = [p for p in points if p == '/tmp' or p.startswith('/tmp/')]
    if held:
        log(f'tmp-aside: /tmp left in place: {held[0]} is a mount point')
        return 0
    try:
        st = os.lstat(tmp)
        if not os.path.isdir(tmp) or os.path.islink(tmp):
            log('tmp-aside: /tmp left in place: not a folder')
            return 0
        count = len(os.listdir(tmp))
    except OSError as e:
        log(f'tmp-aside: /tmp left in place: {e}')
        return 0
    if not count:
        log('tmp-aside: /tmp is empty: nothing to move')
        return 0
    start = now()
    try:
        os.makedirs(trash, mode=0o700, exist_ok=True)
        tst = os.lstat(trash)
        if os.path.islink(trash) or not os.path.isdir(trash) or tst.st_uid != os.geteuid():
            log(f'tmp-aside: /tmp left in place: {TRASH} is not a folder of this user')
            return 0
        dest = os.path.join(trash, time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(now())) + '-' + boot_id())
        os.rename(tmp, dest)
    except OSError as e:
        log(f'tmp-aside: /tmp left in place ({e}): systemd-tmpfiles empties it as before')
        return 0
    try:
        os.mkdir(tmp, 0o700)
        if os.geteuid() == 0:
            os.chown(tmp, st.st_uid, st.st_gid)
        os.chmod(tmp, st.st_mode & 0o7777)
    except OSError as e:          # systemd-tmpfiles (D /tmp) makes it right after us
        log(f'tmp-aside: a new /tmp could not be made ({e}): systemd-tmpfiles makes it')
    log(f'tmp-aside: moved the old /tmp ({count} entries at its top) to {dest} in {(now() - start) * 1000:.0f} ms; '
        'update-policy-tmp-trash.service deletes it after the boot')
    return 0


def trash(root='/', log=print, now=time.time):
    """Deletes every folder in the trash. Exit 0 all gone (or nothing there), 1 something stayed."""
    folder = os.path.join(root, TRASH.lstrip('/'))
    if os.path.islink(folder) or not os.path.isdir(folder):
        return 0
    left = 0
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        start, errors = now(), []
        if os.path.islink(path) or not os.path.isdir(path):
            os.unlink(path)
            continue
        # fd-based on Linux (shutil.rmtree.avoids_symlink_attacks): a link a user left in the old /tmp is
        # removed, never followed
        shutil.rmtree(path, onexc=lambda fn, p, e: errors.append(f'{p}: {e}'))
        if errors:
            left += 1
            log(f'tmp-trash: {path}: {len(errors)} could not be deleted, first: {errors[0]}')
        else:
            log(f'tmp-trash: deleted {path} in {now() - start:.0f} s')
    return 1 if left else 0
