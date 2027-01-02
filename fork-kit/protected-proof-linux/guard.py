#!/usr/bin/env python3
"""Research for #3229, never merged: a prototype that keeps free-time agents out of protected folders on Linux.

Runs as root. usage: guard.py setup --person NAME FOLDER... | check | gate | repair | start | stop | tick | undo | serve
Only on a disposable lab machine: it refuses without /etc/t3-lab-disposable."""
import ctypes, errno, grp, hashlib, json, os, pwd, shutil, signal, socket, stat, struct, subprocess, sys, time

ACCOUNT, HOME, ROOT = "t3free", "/var/lib/t3code-free", "/var/lib/t3code-root"
ETC, LINGER = "/etc/t3code", "/var/lib/systemd/linger/" + ACCOUNT
# Not every cron asks whether an account has expired (openSUSE does not).
CRONS = ["/var/spool/cron/" + d + ACCOUNT for d in ("", "crontabs/", "tabs/")]
POLICY, SECRET = ETC + "/policy.json", ETC + "/protected"  # the first is open to all and names nothing
RECORD, BEFORE = SECRET + "/record.json", SECRET + "/before.json"
ME, UNITS = "/usr/local/lib/t3code/guard.py", "/etc/systemd/system/"
GOOD_FS = {"ext4", "ext3", "xfs", "btrfs", "f2fs", "zfs", "bcachefs"}
MIN_SYSTEMD = 247  # ProtectProc=
ACLS = ("system.posix_acl_access", "system.posix_acl_default")


class Refuse(Exception):
    pass


def sh(*args, **kw):
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, **kw)
    out = p.communicate()[0].strip()
    return p.returncode, out


def must(*args):
    code, out = sh(*args)
    if code:
        raise Refuse("%s failed: %s" % (" ".join(args), out[-300:]))
    return out


def cut(step):
    """Lab only: end here as if the computer or the program died at this step."""
    if os.environ.get("LAB_CUT") == step:
        os.kill(os.getpid(), signal.SIGKILL)
    if os.environ.get("LAB_HOLD") == step:
        open("/run/lab-held", "w").close()
        time.sleep(600)


def write(path, text, mode=0o644, gid=0):
    """A file is either the old one or the whole new one, also after a power cut."""
    tmp = path + ".new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text); f.flush(); os.fchown(fd, 0, gid); os.fchmod(fd, mode); os.fsync(fd)
    os.rename(tmp, path)
    d = os.open(os.path.dirname(path), os.O_RDONLY); os.fsync(d); os.close(d)


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except ValueError:
        raise Refuse("the record is damaged")


# ---- what the computer is ----
def mounts():
    rows = []
    for line in open("/proc/self/mountinfo"):
        a, b = line.rstrip("\n").split(" - ", 1)
        a, b = a.split(" "), b.split(" ")
        un = lambda s: s.encode().decode("unicode_escape").encode("latin-1").decode("utf-8", "replace")
        rows.append({"dev": a[2], "root": un(a[3]), "at": un(a[4]), "opts": a[5], "fs": b[0], "source": un(b[1])})
    return rows


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def mount_of(path, rows):
    best = None
    for m in rows:
        if inside(path, m["at"]) and (best is None or len(m["at"]) >= len(best["at"])):
            best = m
    return best


def check_computer():
    if not os.path.isdir("/run/systemd/system"):
        raise Refuse("this Linux does not run systemd")
    version = int("".join(c for c in sh("systemctl", "--version")[1].split()[1].split(".")[0].split("~")[0] if c.isdigit()))
    if version < MIN_SYSTEMD:
        raise Refuse("systemd %d is too old, %d is needed" % (version, MIN_SYSTEMD))
    if not os.path.exists("/sys/fs/cgroup/cgroup.controllers"):
        raise Refuse("the old control groups (v1) are in use")
    if any(m["fs"] == "9p" and m["at"].startswith("/mnt/") for m in mounts()) or "microsoft" in os.uname().release.lower():
        if not os.environ.get("LAB_ALLOW_WSL"):
            raise Refuse("this Linux runs inside Windows (WSL)")
    return version


def folder_problems(folder, person):
    """Reasons why rights cannot protect this folder at all."""
    out, rows = [], mounts()
    if os.path.realpath(folder) != folder:
        return ["the path goes through a link: " + folder]
    try:
        st = os.lstat(folder)
    except OSError:
        return ["the folder is missing: " + folder]
    if not stat.S_ISDIR(st.st_mode):
        return ["not a folder: " + folder]
    m = mount_of(folder, rows)
    if m["fs"] not in GOOD_FS:
        out.append("the drive type '%s' does not keep rights safely: %s" % (m["fs"], folder))
    if folder == "/" or folder == person.pw_dir or inside(person.pw_dir, folder) or folder == m["at"]:
        out.append("a whole home or drive cannot be protected: " + folder)
    if st.st_uid != person.pw_uid:
        out.append("the folder belongs to somebody else: " + folder)
    here = os.path.join(m["root"], os.path.relpath(folder, m["at"]))
    for other in rows:
        if other["at"] != m["at"] and other["dev"] == m["dev"] and inside(other["root"], here):
            out.append("a part of the folder is also shown at " + other["at"])
        if inside(other["at"], folder):
            out.append("another drive or folder is mounted inside: " + other["at"])
    up = os.path.dirname(folder)
    while True:
        s = os.lstat(up)
        if s.st_uid not in (0, person.pw_uid):
            out.append("a folder above belongs to somebody else: " + up)
        elif s.st_uid == 0 and s.st_mode & 0o002 and not s.st_mode & stat.S_ISVTX:
            out.append("everybody may rename things in a folder above: " + up)
        if up == "/":
            return out
        up = os.path.dirname(up)


# ---- rights ----
def acl_of(target):
    found = {}
    for name in ACLS:
        try:
            found[name] = os.getxattr(target, name, follow_symlinks=False).hex() if isinstance(target, str) else os.getxattr(target, name).hex()
        except OSError:
            pass
    return found


def open_safe(path):
    # No link is followed, so the person's programs cannot point this root program elsewhere.
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)


def close_one(path, want, saved, save):
    fd = open_safe(path)
    try:
        st, acl = os.fstat(fd), acl_of(fd)
        mode = stat.S_IMODE(st.st_mode)
        if mode == want(mode) and not acl:
            return 0
        key = "%d:%d" % (st.st_dev, st.st_ino)
        if key not in saved:
            saved[key] = {"path": path, "mode": mode, "acl": acl}; save()
        for name in acl:
            os.removexattr(fd, name)
        os.fchmod(fd, want(mode))
        return 1
    finally:
        os.close(fd)


def special_files(folder, free_uid):
    """Files with a second name, which the closed top folder does not cover, and whatever still belongs to Free time."""
    stack = [folder]
    while stack:
        with os.scandir(stack.pop()) as it:
            for e in it:
                s = e.stat(follow_symlinks=False)
                if stat.S_ISDIR(s.st_mode):
                    stack.append(e.path)
                if s.st_uid == free_uid or (stat.S_ISREG(s.st_mode) and s.st_nlink > 1):
                    yield e.path, s


def rights(record, fix):
    """Finds (and with fix: closes) every open right. Returns what was open."""
    person, found = pwd.getpwnam(record["person"]), []
    before = load(BEFORE) or {}
    dirty = [0]

    def save():
        dirty[0] += 1
        if dirty[0] == 1 or dirty[0] % 500 == 0:
            write(BEFORE, json.dumps(before), 0o600)
    private = lambda mode: mode & 0o700 & ~0o022
    # The old rights must be on disk before the first change, so they are collected first.
    jobs = [(person.pw_dir, private)]
    for f in record["folders"]:
        jobs.append((f["path"], lambda mode: 0o700))
        up = os.path.dirname(f["path"])
        while up != "/":
            if os.lstat(up).st_uid == person.pw_uid and os.lstat(up).st_mode & 0o022:
                jobs.append((up, lambda mode: mode & ~0o022))
            up = os.path.dirname(up)
    for f in record["folders"]:
        for path, s in special_files(f["path"], record["uid"]):
            if s.st_uid != person.pw_uid:
                found.append("it belongs to another account: " + path)
                if fix and not (stat.S_ISREG(s.st_mode) and s.st_nlink > 1):
                    os.chown(path, person.pw_uid, person.pw_gid, follow_symlinks=False)
                elif fix:  # its owner can always reopen it, so the project gets a copy of its own
                    fd = open_safe(path); tmp = path + ".t3-own"
                    with os.fdopen(fd, "rb") as src, open(tmp, "xb") as dst:
                        shutil.copyfileobj(src, dst); os.fchown(dst.fileno(), person.pw_uid, person.pw_gid); os.fchmod(dst.fileno(), stat.S_IMODE(s.st_mode) & 0o700)
                    os.rename(tmp, path)
            elif s.st_mode & 0o077 or acl_of(path):
                jobs.append((path, private))
    for path, want in jobs:
        s = os.lstat(path)
        mode, acl = stat.S_IMODE(s.st_mode), acl_of(path)
        if mode != want(mode) or acl:
            found.append("open to others: " + path)
            before.setdefault("%d:%d" % (s.st_dev, s.st_ino), {"path": path, "mode": mode, "acl": acl})
    if fix and found:
        write(BEFORE, json.dumps(before), 0o600)
        cut("rights-saved")
        for i, (path, want) in enumerate(jobs):
            close_one(path, want, before, save)
            if i == len(jobs) // 2:
                cut("rights-half")
    return found


# ---- the account and its unit ----
def account():
    try:
        return pwd.getpwnam(ACCOUNT)
    except KeyError:
        return None


def nologin_date():
    for line in open("/etc/shadow"):
        p = line.rstrip("\n").split(":")
        if p[0] == ACCOUNT:
            return p[1], p[7]
    return None, None


def make_account(uid=-1):
    if not account():
        own_group = ["--gid", ACCOUNT] if sh("getent", "group", ACCOUNT)[0] == 0 else ["--user-group"]
        same_number = ["--uid", str(uid)] if uid > 0 and sh("getent", "passwd", str(uid))[0] else []
        must("useradd", "--system", *own_group, *same_number, "--no-create-home", "--home-dir", HOME, "--shell", "/bin/bash", "--comment", "T3 Code Free time", ACCOUNT)
    cut("account-made")
    who = account()
    # Locked and expired: no screen, ssh, cron or su sign-in. systemd starts it without a sign-in.
    must("usermod", "--lock", "--expiredate", "1", ACCOUNT)
    if groups_of(who) != {who.pw_gid}:
        must("usermod", "-G", "", ACCOUNT)
    for f in ("/etc/subuid", "/etc/subgid"):
        if os.path.exists(f):
            lines = open(f).readlines(); keep = [l for l in lines if l.split(":")[0] not in (ACCOUNT, str(who.pw_uid))]
            if keep != lines:
                write(f, "".join(keep))
    for p in [LINGER] + CRONS:
        if os.path.exists(p):
            os.unlink(p)
    if not os.path.isdir(HOME):
        os.mkdir(HOME, 0o700)
    elif os.lstat(HOME).st_uid != who.pw_uid:  # the account was deleted and made again with another number
        for base, dirs, files in os.walk(HOME):
            for n in dirs + files:
                os.chown(base + "/" + n, who.pw_uid, who.pw_gid, follow_symlinks=False)
    os.chown(HOME, who.pw_uid, who.pw_gid); os.chmod(HOME, 0o700)
    return who


def groups_of(who):
    return set(os.getgrouplist(ACCOUNT, who.pw_gid))


def units(record, who):
    person = pwd.getpwnam(record["person"])
    binds = [d for d in ("bin", "sbin", "lib", "lib32", "lib64", "libx32") if os.path.isdir("/" + d) and not os.path.islink("/" + d)]
    free = """[Unit]
Description=T3 Code Free time agents
Requires=t3code-gate.service
After=t3code-gate.service network.target
StartLimitIntervalSec=0
[Service]
# exec: a start only counts when the program really runs.
Type=exec
User=%s
Group=%s
WorkingDirectory=%s
Environment=HOME=%s
# The shell is the program of the unit, so a system with SELinux does not refuse files of the home.
ExecStart=/bin/bash -c 'exec /bin/bash "$HOME/start"'
# Only what is listed here exists for the agents: everything else has no name at all.
RootDirectory=%s
MountAPIVFS=yes
BindReadOnlyPaths=/usr /etc%s -/run/systemd/resolve -/run/NetworkManager/resolv.conf -/var/lib/ca-certificates -/mnt/wsl/resolv.conf
BindPaths=%s
TemporaryFileSystem=/dev/shm:mode=1777
PrivateTmp=yes
PrivateDevices=yes
ProtectProc=invisible
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
PrivateIPC=yes
KeyringMode=private
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictRealtime=yes
UMask=0077
KillMode=control-group
TimeoutStopSec=5
OOMPolicy=continue
""" % (ACCOUNT, ACCOUNT, HOME, HOME, ROOT, "".join(" /" + b for b in binds), HOME)
    root = "Type=oneshot\nExecStart=%s %s %%s\n" % (sys.executable, ME)
    return {
        "t3code-free.service": free,
        "t3code-gate.service": "[Unit]\nDescription=T3 Code test before Free time starts\nStartLimitIntervalSec=0\n[Service]\n" + root % "gate",
        "t3code-tick.service": "[Unit]\nDescription=T3 Code regular test\n[Service]\n" + root % "tick",
        "t3code-tick.timer": "[Timer]\nOnActiveSec=10min\nOnUnitActiveSec=10min\n[Install]\nWantedBy=timers.target\n",
        "t3code-guard.socket": "[Socket]\nListenStream=/run/t3code-guard.sock\nSocketUser=%s\nSocketMode=0600\nAccept=yes\n[Install]\nWantedBy=sockets.target\n" % person.pw_name,
        "t3code-guard@.service": "[Unit]\nStartLimitIntervalSec=0\n[Service]\nStandardInput=socket\nStandardOutput=socket\nStandardError=journal\nExecStart=%s %s serve\n" % (sys.executable, ME),
    }


def unit_problems():
    """What systemd will really do, after every addition (drop-in) from elsewhere."""
    want = {"FragmentPath": UNITS + "t3code-free.service", "NeedDaemonReload": "no", "User": ACCOUNT, "Group": ACCOUNT, "SupplementaryGroups": "", "DynamicUser": "no",
            "RootDirectory": ROOT, "RootImage": "", "NoNewPrivileges": "yes", "CapabilityBoundingSet": "", "AmbientCapabilities": "", "PrivateTmp": "yes", "PrivateDevices": "yes", "PrivateIPC": "yes",
            "ProtectProc": "invisible", "ProtectControlGroups": "yes", "Type": "exec", "KillMode": "control-group", "Delegate": "no", "BindPaths": HOME + ":" + HOME + ":rbind", "Requires": None}
    got = dict(l.split("=", 1) for l in sh("systemctl", "show", "t3code-free.service", "-p", ",".join(list(want) + ["DropInPaths", "RestrictAddressFamilies", "BindReadOnlyPaths"]))[1].split("\n") if "=" in l)
    bad = ["the unit is changed: %s is '%s'" % (k, got.get(k)) for k, v in want.items() if v is not None and got.get(k, "") != v]
    if "t3code-gate.service" not in got.get("Requires", "").split():
        bad.append("the unit is changed: it starts without the test")
    if set(got.get("RestrictAddressFamilies", "").split()) != {"AF_INET", "AF_INET6", "AF_UNIX", "AF_NETLINK"}:
        bad.append("the unit is changed: kinds of network")
    allowed = {"/usr", "/etc", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/run/systemd/resolve", "/run/NetworkManager/resolv.conf", "/var/lib/ca-certificates", "/mnt/wsl/resolv.conf"}
    if not {p.lstrip("-").split(":")[0] for p in got.get("BindReadOnlyPaths", "").split()} <= allowed:
        bad.append("the unit is changed: it shows more folders")
    # Some distributions ship additions for every service; only those may be there.
    if [p for p in got.get("DropInPaths", "").split() if not p.startswith("/usr/lib/systemd/system/service.d/")]:
        bad.append("something is added to the unit: " + got["DropInPaths"])
    return bad


def make_root():
    for d in ("", "/usr", "/etc", "/proc", "/sys", "/dev", "/run", "/tmp", "/var", "/var/tmp", "/var/lib", HOME, "/mnt", "/root", "/home"):
        if not os.path.isdir(ROOT + d):
            os.makedirs(ROOT + d, 0o755)
    for d in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
        at = ROOT + "/" + d
        if os.path.islink("/" + d) and not os.path.islink(at):
            os.symlink(os.readlink("/" + d), at)
        elif os.path.isdir("/" + d) and not os.path.lexists(at):
            os.mkdir(at, 0o755)


def make_units(record, who):
    make_root()
    for name, text in units(record, who).items():
        write(UNITS + name, text)
        cut("units-half")
    # Without its own user manager nothing can linger or start at sign-in under this account.
    must("systemctl", "mask", "user@%d.service" % who.pw_uid)
    must("systemctl", "daemon-reload")
    must("systemctl", "enable", "--now", "t3code-guard.socket", "t3code-tick.timer")


def running(uid):
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open("/proc/%s/status" % p) as f:
                    t = f.read()
                if str(uid) in t.split("Uid:")[1].split("\n")[0].split() and "State:\tZ" not in t:
                    out.append(int(p))
            except (OSError, IndexError):
                pass
    return out


def stop():
    """Ends the unit with everything in it, then whatever else the account runs. Returns what is left."""
    who = account()
    sh("systemctl", "stop", "t3code-free.service")
    if not who:
        return []
    for _ in range(40):
        left = running(who.pw_uid)
        if not left:
            return []
        for p in left:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.1)
    return running(who.pw_uid)


# ---- the real try ----
def as_account(who, work):
    """Runs work() as the account, outside its unit: what the kernel allows it with no second wall."""
    r, w = os.pipe()
    pid = os.fork()
    if not pid:
        out = ["the test broke"]
        try:
            os.close(r)
            os.initgroups(ACCOUNT, who.pw_gid); os.setresgid(who.pw_gid, who.pw_gid, who.pw_gid); os.setresuid(who.pw_uid, who.pw_uid, who.pw_uid)
            os.chdir("/")
            out = work()
        except BaseException as e:
            out = ["the test broke: %r" % e]
        os.write(w, json.dumps(out).encode()); os._exit(0)
    os.close(w)
    with os.fdopen(r, "rb") as f:
        raw = f.read()
    os.waitpid(pid, 0)
    return json.loads(raw.decode() or '["the test gave no answer"]')


def screens():
    """Screens of the computer that let the account in without a key."""
    names, out = set(), []
    for line in open("/proc/net/unix"):
        if "/tmp/.X11-unix/X" in line:
            names.add(line.split()[-1])
    for n in sorted(names):
        try:
            s = socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect("\0" + n[1:] if n[0] == "@" else n)
            s.sendall(struct.pack("<BxHHHHxx", 0x6C, 11, 0, 0, 0))
            if s.recv(1) == b"\x01":
                out.append("the screen %s lets everybody in" % n.rsplit("X", 1)[1])
        except OSError:
            pass
    return sorted(set(out))


def real_try(record):
    def work():
        out = []
        for f in record["folders"]:
            for name, go in (("list", lambda: os.listdir(f["path"])), ("read", lambda: open(f["path"] + "/.t3-probe").read()), ("write", lambda: open(f["path"] + "/.t3-try", "x"))):
                try:
                    go(); out.append("Free time can %s %s" % (name, f["path"]))
                except PermissionError:
                    pass
                except OSError as e:
                    out.append("the test could not run (%s): %s" % (errno.errorcode.get(e.errno), f["path"]))
            up = f["path"]
            while up != "/":
                up = os.path.dirname(up)
                try:
                    st = os.stat(up)
                except OSError:
                    continue
                if os.access(up, os.W_OK) and not st.st_mode & stat.S_ISVTX:
                    out.append("Free time can rename things in " + up)
        for s in ("/run/docker.sock", "/run/podman/podman.sock", "/run/containerd/containerd.sock", "/run/libvirt/libvirt-sock", "/var/snap/lxd/common/lxd/unix.socket", "/var/lib/incus/unix.socket"):
            if os.access(s, os.W_OK):
                out.append("Free time can use " + s)
        try:
            socket.create_connection(("127.0.0.1", 2375), 0.3).close(); out.append("Free time can use Docker on port 2375")
        except OSError:
            pass
        return out + screens()
    return as_account(account(), work)


def check(record=None, state="protected"):
    """All reasons why the folders are not protected now."""
    record = record or load(RECORD)
    if record is None:
        return ["there is no record"]
    if record.get("version") != 1:
        return ["the record is of another version"]
    bad = []
    if record["state"] != state:
        bad.append("setup was not finished" if record["state"] == "setting up" else "removal was not finished")
    if not os.path.exists(POLICY):
        bad.append("the note for other T3 versions is missing")
    try:
        check_computer()
    except Refuse as e:
        bad.append(str(e))
    who = account()
    if not who:
        return bad + ["the Free time account is missing"]
    if who.pw_uid != record["uid"] or who.pw_uid == 0:
        bad.append("the Free time account is another one")
    if groups_of(who) != {who.pw_gid} or grp.getgrgid(who.pw_gid).gr_name != ACCOUNT:
        bad.append("the Free time account is in other groups: " + ",".join(sorted(grp.getgrgid(g).gr_name for g in groups_of(who) - {who.pw_gid})))
    password, expires = nologin_date()
    if not (password or "").startswith("!") or expires != "1":
        bad.append("the Free time account can sign in")
    for f in ("/etc/subuid", "/etc/subgid"):
        if os.path.exists(f) and any(l.split(":")[0] in (ACCOUNT, str(who.pw_uid)) for l in open(f)):
            bad.append("the Free time account has extra account numbers")
    for name, text in units(record, who).items():
        if not os.path.exists(UNITS + name) or open(UNITS + name).read() != text:
            bad.append("changed: " + name)
    bad += unit_problems()
    if sh("systemctl", "is-enabled", "user@%d.service" % who.pw_uid)[1] != "masked" or any(map(os.path.exists, [LINGER] + CRONS)):
        bad.append("the Free time account may run things on its own")
    missing = False
    for f in record["folders"]:
        problems = folder_problems(f["path"], pwd.getpwnam(record["person"]))
        try:
            s = os.lstat(f["path"])
            if s.st_ino != f["inode"]:
                problems.append("the folder is another one than before: " + f["path"])
        except OSError:
            missing = True
        bad += problems
    if missing:
        return bad
    return bad + rights(record, False) + real_try(record)


# ---- the commands ----
def probe_files(record):
    who = pwd.getpwnam(record["person"])
    for f in record["folders"]:
        d = os.open(f["path"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # Open to all on purpose: only the closed folder keeps it unreadable.
            fd = os.open(".t3-probe", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o644, dir_fd=d)
            os.fchown(fd, who.pw_uid, who.pw_gid); os.fchmod(fd, 0o644); os.close(fd)
        finally:
            os.close(d)


def setup(person_name, folders):
    check_computer()
    person = pwd.getpwnam(person_name)
    if person.pw_uid == 0:
        raise Refuse("the person is the administrator account")
    try:
        old = load(RECORD)
    except Refuse:
        old = None
    if not old and os.path.exists(BEFORE):  # only the record was lost: the old rights are still known
        old = {"state": "setting up", "uid": account().pw_uid if account() else -1}
    if not old and (account() or os.path.lexists(HOME)):
        raise Refuse("this computer already has an account or folder of that name")
    if old and old["state"] == "undoing":
        raise Refuse("removal was not finished")
    if os.path.exists(POLICY) and not old:
        raise Refuse("there is already a policy of " + str(json.load(open(POLICY)).get("organization")))
    bad = [p for f in folders for p in folder_problems(f, person)]
    if bad:
        raise Refuse("; ".join(bad))
    for d, mode in ((ETC, 0o755), (SECRET, 0o700)):
        if not os.path.isdir(d):
            os.mkdir(d, mode)
        os.chmod(d, mode)
    record = {"version": 1, "state": "setting up", "person": person_name, "uid": (old or {}).get("uid", -1),
              "folders": [{"path": f, "inode": os.lstat(f).st_ino} for f in folders]}
    write(RECORD, json.dumps(record), 0o600); cut("record")
    write(POLICY, json.dumps({"schemaVersion": 1, "organization": "This computer", "protectedProjects": {"version": 1}})); cut("policy")
    left = stop()
    if left:
        raise Refuse("old programs of the account do not end")
    who = make_account(record["uid"]); record["uid"] = who.pw_uid
    write(RECORD, json.dumps(record), 0o600); cut("account")
    make_units(record, who); cut("units")
    probe_files(record)
    rights(record, True); cut("rights")
    bad = check(record, "setting up")
    if bad:
        raise Refuse("; ".join(bad))
    cut("checked")
    os.sync()  # "protected" may never be on the disk before the rights it speaks of
    record["state"] = "protected"
    write(RECORD, json.dumps(record), 0o600); cut("done")


def repair():
    """Free time is off while this runs. Starts nothing."""
    record = load(RECORD)
    if not record or record["state"] != "protected":
        raise Refuse("nothing to repair: run setup")
    left = stop()
    if left:
        raise Refuse("Free time does not stop: restart the computer")
    who = make_account(record["uid"])
    if who.pw_uid != record["uid"]:
        raise Refuse("the Free time account is another one: run setup")
    make_units(record, who)
    for f in record["folders"]:
        if not os.path.isdir(f["path"]) or os.lstat(f["path"]).st_ino != f["inode"]:
            raise Refuse("the folder is missing or another one: " + f["path"])
    probe_files(record); rights(record, True)


def tidy():
    for base in (SECRET, ETC, UNITS):
        for n in os.listdir(base) if os.path.isdir(base) else ():
            if n.endswith(".new") and (base != UNITS or n.startswith("t3code-")):
                os.unlink(base + "/" + n)
    for d in (SECRET, ETC):
        if os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)


def undo():
    record = load(RECORD)
    if record is None:
        if os.path.exists(BEFORE) or account():
            raise Refuse("the record is missing: run setup again, then remove")
        return tidy()
    record["state"] = "undoing"
    write(RECORD, json.dumps(record), 0o600); cut("undo-record")
    left = stop()
    if left:
        raise Refuse("Free time does not stop: restart the computer")
    for key, old in (load(BEFORE) or {}).items():
        try:
            fd = open_safe(old["path"])
        except OSError:
            continue  # gone or replaced since: a new file keeps its own rights
        st = os.fstat(fd)
        if "%d:%d" % (st.st_dev, st.st_ino) == key:
            os.fchmod(fd, old["mode"])
            for name, value in old["acl"].items():
                os.setxattr(fd, name, bytes.fromhex(value))
        os.close(fd)
    cut("undo-rights")
    for f in record["folders"]:
        try:
            os.unlink(f["path"] + "/.t3-probe")
        except OSError:
            pass
    sh("systemctl", "disable", "--now", "t3code-guard.socket", "t3code-tick.timer")
    for name in ("t3code-free.service", "t3code-gate.service", "t3code-tick.service", "t3code-tick.timer", "t3code-guard.socket", "t3code-guard@.service"):
        if os.path.exists(UNITS + name):
            os.unlink(UNITS + name)
    cut("undo-units")
    if record["uid"] > 0:
        sh("systemctl", "unmask", "user@%d.service" % record["uid"])
    must("systemctl", "daemon-reload")
    if os.path.isdir(HOME):
        shutil.rmtree(HOME)
    cut("undo-home")
    if account():
        must("userdel", ACCOUNT)
    cut("undo-account")
    # Only empty folders, links and empty mount points are in it; a mount left inside would make this fail instead of deleting through it.
    for base, dirs, files in os.walk(ROOT, topdown=False):
        for n in files + dirs:
            p = base + "/" + n
            os.unlink(p) if os.path.islink(p) or (os.path.isfile(p) and not os.path.getsize(p)) else os.rmdir(p)
    if os.path.isdir(ROOT):
        os.rmdir(ROOT)
    for p in (POLICY, BEFORE):
        if os.path.exists(p):
            os.unlink(p)
    cut("undo-policy")
    os.sync()
    os.unlink(RECORD); cut("undo-last")
    tidy()


def start():
    code, out = sh("systemctl", "start", "t3code-free.service")
    return [] if code == 0 else (check() or ["Free time did not start: " + out])


def serve():
    """One word from the person's own T3, over a socket only the person can open."""
    word = os.read(0, 64).decode("ascii", "replace").strip()
    go = {"check": check, "start": start, "stop": lambda: ["still running"] if stop() else [], "repair": lambda: repair() or check()}.get(word)
    try:
        bad = go() if go else ["unknown word"]
    except Refuse as e:
        bad = [str(e)]
    os.write(1, (json.dumps({"ok": not bad, "why": bad}) + "\n").encode())


def main():
    if not os.path.exists("/etc/t3-lab-disposable"):
        raise SystemExit("this research prototype runs only on a disposable lab machine")
    if os.geteuid():
        raise SystemExit("needs administrator rights")
    os.umask(0o022)
    word, rest = sys.argv[1], sys.argv[2:]
    began = time.time()
    bad = []
    try:
        if word == "serve":
            return serve()
        if word == "setup":
            setup(rest[1], rest[2:])
        elif word == "account":  # lab: the second account alone, no rights and no unit
            make_account()
        elif word in ("check", "gate"):
            bad = check()
        elif word == "repair":
            repair(); bad = check()
        elif word == "start":
            bad = start()
        elif word == "stop":
            bad = ["still running"] if stop() else []
        elif word == "undo":
            undo()
        elif word == "tick":
            bad = check()
            if bad:
                was = sh("systemctl", "is-active", "t3code-free.service")[1] == "active"
                repair(); bad = check()
                if was and not bad:
                    bad = start()
        else:
            raise SystemExit("unknown word")
    except Refuse as e:
        bad = [str(e)]
    print(json.dumps({"word": word, "ok": not bad, "ms": int((time.time() - began) * 1000), "why": bad[:12]}))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
