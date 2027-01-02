#!/usr/bin/python3 -I
"""T3 Code, protected projects: the Linux part. One program for a desktop and for a host without a window.

  setup    closes the folders, makes the Free-time account, its locked unit, the tests and the record. Run again to finish, add or update.
  check    is it closed right now? Closes what it can without stopping anybody, and says no to the rest.
  repair   stops Free time, writes every right, unit and rule again, then checks.
  stop     ends everything of Free time and keeps it from starting.
  allow    lets Free time start again, and starts it.
  undo     takes everything back.

By hand:   sudo python3 -I <this file> setup --account codex/codex FOLDER...      then: sudo python3 -I /etc/t3code/protected/program.py check
From T3:   sudo python3 -I <this file> setup --input wanted.json                  {person, projects: [{path, account, linkedFolders}], leftOpen, t3Home}
Setup copies this file to a place only administrators can write; everything later runs that copy. Without an administrator question the person
(nobody else) can say check, repair, stop, allow or record to /run/t3code-protect.sock. It answers with one line of JSON; steps go to the error output.

The wall is the unit: a system service with a root folder of its own, which the account cannot leave. The closed folders are the second wall.
Order of setup: what it is about to do is noted first, "protected" comes last. So a setup that stopped half-way never looks finished,
and the next one, or undo, knows everything that was touched."""
import sys

import os

# The system's own Python, and nothing beside this file: a json.py or a Python of the person must not run as the administrator.
PYTHON = next((p for p in ("/usr/bin/python3", "/usr/libexec/platform-python") if os.path.exists(p)), sys.executable)
if not sys.flags.isolated or os.path.realpath(sys.executable) != os.path.realpath(PYTHON):
    if os.environ.get("T3CODE_PROTECT_AGAIN"):
        raise SystemExit("The Python of this computer cannot be used.")
    os.execve(PYTHON, [PYTHON, "-I"] + sys.argv, dict(os.environ, T3CODE_PROTECT_AGAIN="1"))
import contextlib, ctypes, errno, fcntl, grp, json, pwd, re, resource, secrets, select, signal, socket, stat, struct, subprocess, time

ACCOUNT, HOME, ROOT = "t3-free-time", "/var/lib/t3code-free", "/var/lib/t3code-root"
ETC, OWN = "/etc/t3code", "/etc/t3code/protected"
NOTE, RECORD, BEFORE, STOPPED, ME = ETC + "/policy.json", OWN + "/record.json", OWN + "/before.json", OWN + "/stopped", OWN + "/program.py"
UNITS, FREE, GATE, WATCH, TIMER, SOCKET = "/etc/systemd/system/", "t3code-free.service", "t3code-gate.service", "t3code-watch.service", "t3code-test.timer", "t3code-protect.socket"
RUN, DOOR, WATCHING = "/run/t3code-protect", "/run/t3code-protect.sock", "/run/t3code-protect/watching"
PROFILE = "/etc/apparmor.d/t3code-free"
LINGER = "/var/lib/systemd/linger/" + ACCOUNT
CRONS = ["/var/spool/cron/" + d + ACCOUNT for d in ("", "crontabs/", "tabs/")]  # not every cron asks whether an account has expired
ORGANIZATION, VERSION, CHECK_VERSION = "T3 Code protected projects", 1, 1
DRIVES = ("ext4", "ext3", "xfs", "btrfs", "f2fs", "zfs", "bcachefs")
NETWORK = ("nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "ceph", "afs", "glusterfs", "fuse.glusterfs", "fuse.sshfs", "fuse.rclone", "virtiofs", "ocfs2", "gfs2", "lustre")
# Where the wall was attacked and held (#3229). None: a system without version numbers; T3's own list decides about those.
PROVEN = {"ubuntu": ("22.04", "24.04", "26.04"), "debian": ("12", "13"), "fedora": ("44",), "almalinux": ("9",), "arch": None, "opensuse-tumbleweed": None}
MIN_SYSTEMD = 247  # ProtectProc=
ACLS = ("system.posix_acl_access", "system.posix_acl_default")
COPY = re.compile(r"\.t3code-own-[0-9a-f]{16}$")

# The sentences of the design, by the keys of PROTECTED_REASONS (packages/contracts). T3 shows its own translation; this is for a terminal.
SENTENCES = {
    "system-not-proven": "T3 has not been tested on {system} yet.",
    "version-not-proven": "This computer now runs {system}. T3 has only been tested up to {tested}.",
    "kind-not-built": "T3 cannot protect projects on {kind} yet.",
    "drive-cannot-hold": "The drive {drive} ({format}) cannot keep other accounts out. Move the project to a drive with {formats}.",
    "folder-not-local": "This folder is on {place}. T3 cannot see who else can open it.",
    "too-many-rights": "The Free-time account has too many rights ({group}). Run repair.",
    "built-in-administrator": "T3 runs as the built-in Administrator. Set it up again under an account of your own.",
    "company-policy": "{company} manages T3 on this computer. Ask them.",
    "setup-not-finished": "Setup was not finished. Run setup again.",
    "file-open": "Free time can read {file}. Run repair.",
    "stop-not-confirmed": "T3 could not stop Free time. Restart the computer.",
    "record-unreadable": "T3 cannot read the record of protected projects.",
    "record-other-check": "The protection was set up by another version of T3. Run setup again.",
    "folder-missing": "T3 cannot find the protected folder {folder}.",
    "folder-changed": "The folder {folder} is not the one that was protected. It was moved or replaced.",
}
# What does not stop Free time, but has to be told.
TOLD = {
    "localhost-open": "Free time can open web pages and services of this computer (localhost): the firewall rule is not in place.",
    "watcher-off": "Files that arrive in the project are only tested every 10 minutes.",
    "links-out": "Links in the project lead to folders outside it.",
}


class Refuse(Exception):
    """A reason a person reads: a key with its blanks. `detail` is for the log."""
    def __init__(self, key, detail="", **blanks):
        super().__init__(key)
        self.answer = {"closed": False, "reason": dict({"key": key}, **({"blanks": blanks} if blanks else {})), "detail": detail}


class Impossible(Exception):
    """A refusal with a sentence of its own: this folder or this input cannot be used."""
    def __init__(self, text):
        super().__init__(text)
        self.answer = {"closed": False, "notPossible": text}


class Questions(Exception):
    def __init__(self, **questions):
        super().__init__("questions")
        self.answer = {"done": False, "questions": questions}


def step(name):
    sys.stderr.write("step %s\n" % name); sys.stderr.flush()


def sh(*args):
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate()[0].decode("utf-8", "replace").strip()
    return p.returncode, out


def must(*args):
    code, out = sh(*args)
    if code:
        raise RuntimeError("%s failed: %s" % (" ".join(args), out[-300:]))
    return out


def have(name):
    return any(os.access(d + name, os.X_OK) for d in ("/usr/sbin/", "/usr/bin/", "/sbin/", "/bin/"))


def sync_folder(path):
    d = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(d)
    finally:
        os.close(d)


def write(path, text, mode=0o644):
    """The old file or the whole new one, also after a power cut. Only for folders that belong to the administrator."""
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(text if isinstance(text, bytes) else text.encode("utf-8", "surrogateescape")); f.flush()
        os.fchown(fd, 0, 0); os.fchmod(fd, mode); os.fsync(fd)
    os.rename(path + ".new", path); sync_folder(os.path.dirname(path))


def remove(path):
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


def text_of(path):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except OSError:
        return None


def load(path):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise Refuse("record-unreadable", "%s: %s" % (path, e))


@contextlib.contextmanager
def alone():
    """One change at a time: setup, repair, undo, the regular test and the watcher can meet."""
    fd = os.open("/run/t3code-protect.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# ---------------------------------------------------------------- files, by handle and never by path
# The person's own programs can swap a name for a link at any moment. So every folder is opened from the one above it, no link is followed,
# and what was looked at is the very thing that is changed.
libc = ctypes.CDLL(None, use_errno=True)
LOOK = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
GONE = (errno.ENOENT, errno.ELOOP, errno.ENOTDIR, errno.ESTALE)  # somebody removed it or put something else there


def it(fd):
    return "/proc/self/fd/%d" % fd


def libc_call(name, *args):
    if getattr(libc, name)(*args):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def born(fd):
    """Moment of birth in nanoseconds, or None: a new file can get the number of a deleted one, but not this."""
    buf = ctypes.create_string_buffer(256)
    libc_call("statx", fd, b"", 0x1000 | 0x100, 0x800, buf)  # AT_EMPTY_PATH | AT_SYMLINK_NOFOLLOW, STATX_BTIME
    if not struct.unpack_from("I", buf, 0)[0] & 0x800:
        return None
    seconds, nano = struct.unpack_from("qI", buf, 80)
    return seconds * 10**9 + nano or None


class Chain:
    """An absolute path opened from / down. `above` holds the facts of each folder on the way."""
    def __init__(self, path):
        self.path, self.above, self.fd = path, [], os.open("/", LOOK | os.O_DIRECTORY)
        at = ""
        try:
            for part in [p for p in path.split("/") if p]:
                self.above.append((at or "/", os.fstat(self.fd)))
                fd = os.open(part, LOOK, dir_fd=self.fd)
                os.close(self.fd); self.fd, at = fd, at + "/" + part
                if stat.S_ISLNK(os.fstat(fd).st_mode):
                    raise OSError(errno.ELOOP, "a link", at)
        except BaseException:
            os.close(self.fd)
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        os.close(self.fd)


def walk(top):
    """(folder handle, name, path below top, facts) of everything below the folder `top`, a handle. Never through a link."""
    fd = os.open(".", FOLDER, dir_fd=top)
    stack = [(fd, "", os.scandir(fd))]
    try:
        while stack:
            fd, rel, entries = stack[-1]
            e = next(entries, None)
            if e is None:
                entries.close(); os.close(fd); stack.pop()
                continue
            try:
                s = e.stat(follow_symlinks=False)
                yield fd, e.name, rel + e.name, s
                if stat.S_ISDIR(s.st_mode):
                    sub = os.open(e.name, FOLDER, dir_fd=fd)
                    stack.append((sub, rel + e.name + "/", os.scandir(sub)))
            except OSError as x:
                if x.errno not in GONE:
                    raise
    finally:
        for fd, _, entries in stack:
            entries.close(); os.close(fd)


def same(a, b):
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


@contextlib.contextmanager
def held(folder, name, seen):
    """A handle on the very thing that was seen under this name, or None when it is another one by now."""
    try:
        fd = os.open(name, LOOK, dir_fd=folder)
    except OSError as e:
        if e.errno not in GONE:
            raise
        yield None
        return
    try:
        yield fd if same(os.fstat(fd), seen) else None
    finally:
        os.close(fd)


def acl_of(fd):
    found = {}
    for name in ACLS:
        with contextlib.suppress(OSError):
            found[name] = os.getxattr(it(fd), name).hex()
    return found


def own(fd, person):
    libc_call("fchownat", fd, b"", person.pw_uid, person.pw_gid, 0x1000)  # AT_EMPTY_PATH: a link itself, never what it leads to


# ---------------------------------------------------------------- what the computer is
def mounts(pid="self"):
    rows = []
    plain = lambda s: re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)
    with open("/proc/%s/mountinfo" % pid, encoding="utf-8", errors="surrogateescape") as f:
        for line in f:
            a, b = line.rstrip("\n").split(" - ", 1)
            a, b = a.split(" "), b.split(" ")
            rows.append({"dev": a[2], "root": plain(a[3]), "at": plain(a[4]), "fs": b[0], "source": plain(b[1])})
    return rows


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def mount_of(path, rows):
    return max((m for m in rows if inside(path, m["at"])), key=lambda m: len(m["at"]))


def computer():
    """Refuses every kind of computer where the wall was not attacked and seen to hold."""
    machine = os.uname()
    if "microsoft" in machine.release.lower() or any(m["fs"] == "9p" and m["at"].startswith("/mnt/") for m in mounts()):
        raise Refuse("kind-not-built", kind="WSL")
    first = (text_of("/proc/1/environ") or "").split("\0")
    if any(map(os.path.exists, ("/run/systemd/container", "/.dockerenv", "/run/.containerenv"))) or any(e.startswith("container=") for e in first):
        raise Refuse("kind-not-built", kind="Linux in a container")
    if machine.machine != "x86_64":
        raise Refuse("kind-not-built", "T3 has no build for it", kind="Linux on this processor (%s)" % machine.machine)
    if not os.path.isdir("/run/systemd/system"):
        raise Refuse("system-not-proven", system="Linux without systemd")
    version = re.search(r"\d+", sh("systemctl", "--version")[1])
    if not version or int(version.group()) < MIN_SYSTEMD:
        raise Refuse("system-not-proven", "%d is needed" % MIN_SYSTEMD, system="Linux with systemd %s" % (version.group() if version else "of an unknown version"))
    if not os.path.exists("/sys/fs/cgroup/cgroup.controllers"):
        raise Refuse("system-not-proven", system="Linux with the old control groups (v1)")
    about = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', text_of("/etc/os-release") or "", re.M))
    name = about.get("PRETTY_NAME") or about.get("NAME") or "this Linux"
    if about.get("ID") not in PROVEN:
        raise Refuse("system-not-proven", system=name)
    versions, mine = PROVEN[about["ID"]], about.get("VERSION_ID", "")
    if versions and not any(mine == v or mine.startswith(v + ".") for v in versions):
        raise Refuse("version-not-proven", system=name, tested=", ".join(versions))


def volume_of(path, fd, row):
    """A number of the drive that stays the same after a restart, or None."""
    if row["fs"] in ("ext3", "ext4", "xfs", "f2fs"):
        with contextlib.suppress(OSError):
            drive, ids = os.path.realpath("/sys/dev/block/" + row["dev"]), "/dev/disk/by-uuid"
            return next((u for u in sorted(os.listdir(ids)) if os.path.basename(os.path.realpath(ids + "/" + u)) == os.path.basename(drive)), None)
        return None
    number = os.fstatvfs(fd).f_fsid  # made from the drive's own number there, and another one for each part (subvolume)
    return "fsid-%x" % number if number else None


def number_of(path, fd, rows):
    birth, volume = born(fd), volume_of(path, fd, mount_of(path, rows))
    return {"volume": volume, "file": "%d-%d" % (os.fstat(fd).st_ino, birth)} if birth and volume else None


def drive_holds(path, rows):
    row = mount_of(path, rows)
    if row["fs"] in NETWORK:
        raise Refuse("folder-not-local", row["fs"], place="a network drive")
    if os.path.exists("/sys/dev/block/%s/loop" % row["dev"]):
        raise Refuse("folder-not-local", row["source"], place="a drive that is itself a file")
    if row["fs"] not in DRIVES:
        raise Refuse("drive-cannot-hold", path, drive=row["at"], format=row["fs"], formats="ext4, xfs or btrfs")
    return row["fs"]


def folder_holds(path, person, rows):
    """Opens the folder and refuses every place that rights cannot close. Returns its number and the format of its drive."""
    if not path.startswith("/") or os.path.normpath(path) != path or re.search(r"[\0-\x1f\x7f]", path):
        raise Impossible("%r is not a full path." % path)
    try:
        chain = Chain(path)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise Impossible("The path %s goes through a link (%s). Use the real folder: %s" % (path, e.filename, os.path.realpath(path)))
        raise Refuse("folder-missing", str(e), folder=path)
    with chain:
        s = os.fstat(chain.fd)
        if not stat.S_ISDIR(s.st_mode):
            raise Impossible("%s is not a folder." % path)
        drive, row = drive_holds(path, rows), mount_of(path, rows)
        if path == row["at"] or inside(person.pw_dir, path):
            raise Impossible("%s is a whole drive or home folder. Move the project into a folder of its own." % path)
        if s.st_uid != person.pw_uid:
            raise Impossible("%s does not belong to %s." % (path, person.pw_name))
        for up, above in chain.above:
            if above.st_uid not in (0, person.pw_uid):
                raise Impossible("The folder above, %s, belongs to somebody else, who could swap the project." % up)
            if above.st_uid == 0 and above.st_mode & 0o022 and not above.st_mode & stat.S_ISVTX:
                raise Impossible("Others may rename things in the folder above, %s, and could swap the project." % up)
        here = os.path.normpath(os.path.join(row["root"], os.path.relpath(path, row["at"])))
        for other in rows:
            if inside(other["at"], path):
                raise Impossible("Another drive or folder is mounted inside the project: %s" % other["at"])
            if other is not row and other["at"] != row["at"] and other["dev"] == row["dev"] and inside(other["root"], here):
                raise Impossible("A part of the project is also shown at %s." % other["at"])
        number = number_of(path, chain.fd, rows)
        if not number:
            raise Impossible("The drive of %s does not tell this folder from a later one of the same name." % path)
        return number, drive


# ---------------------------------------------------------------- rights
class Before:
    """The rights as they were. On the disk before the first of them changes."""
    def __init__(self):
        self.all = load(BEFORE) or {}; self.new = False

    def key(self, fd, s):
        return "%d-%s" % (s.st_ino, born(fd))

    def keep(self, fd, s, path):
        key = self.key(fd, s)
        if key not in self.all:
            self.all[key] = {"path": path, "mode": stat.S_IMODE(s.st_mode), "acl": acl_of(fd)}; self.new = True

    def save(self):
        if self.new:
            write(BEFORE, json.dumps(self.all), 0o600); self.new = False


def close(fd, mode):
    for name in acl_of(fd):
        os.removexattr(it(fd), name)
    os.chmod(it(fd), mode)


def private_copy(folder, name, fd, s, person):
    """The maker of a file can always open it again, also by a second name. So the project gets a copy of its own in its place."""
    tmp = ".t3code-own-" + secrets.token_hex(8)
    dst = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=folder)
    try:
        src = os.open(it(fd), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(src, "rb", 0) as a, os.fdopen(os.dup(dst), "wb", 0) as b:
            while True:
                part = a.read(1 << 20)
                if not part:
                    break
                while part:
                    part = part[b.write(part):]
        os.fchown(dst, person.pw_uid, person.pw_gid); os.fchmod(dst, stat.S_IMODE(s.st_mode) & 0o700 | 0o600)
        os.utime(dst, ns=(s.st_atime_ns, s.st_mtime_ns)); os.fsync(dst)
        swap = lambda: libc_call("renameat2", folder, os.fsencode(tmp), folder, os.fsencode(name), 2)  # RENAME_EXCHANGE
        swap()
        if not same(os.stat(tmp, dir_fd=folder, follow_symlinks=False), s):
            swap()  # the person put another file there meanwhile: that one stays
            return False
        return True
    finally:
        os.close(dst)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=folder)


def own_places(record, person):
    """What has to be closed besides the folders' contents: (path, wanted mode from the old one)."""
    places = [(person.pw_dir, lambda m: m & 0o700)]
    for f in folders_of(record):
        places.append((f["path"], lambda m: 0o700))
        up = os.path.dirname(f["path"])
        while up != "/":
            if os.stat(up, follow_symlinks=False).st_uid == person.pw_uid:
                places.append((up, lambda m: m & ~0o022))
            up = os.path.dirname(up)
    return places


def kind_of(name, s, record, person):
    """What one thing in the project may need: 'copy' left by a power cut, 'theirs' (Free time made it), 'second' name, or None."""
    if stat.S_ISREG(s.st_mode) and COPY.match(name):
        return "copy"
    if s.st_uid in free_numbers(record):
        return "theirs"
    return "second" if stat.S_ISREG(s.st_mode) and s.st_nlink > 1 else None


def mend_one(folder, name, path, s, record, person, before, done):
    """Closes one thing in the project without stopping anybody. Returns False when that is not enough."""
    kind = kind_of(name, s, record, person)
    if not kind:
        return True
    with held(folder, name, s) as fd:
        if fd is None:
            return True
        if kind == "copy":
            os.unlink(name, dir_fd=folder)
        elif kind == "theirs":
            if stat.S_ISDIR(s.st_mode):
                return False  # its maker may still be in it: first stop Free time
            if stat.S_ISREG(s.st_mode):
                if private_copy(folder, name, fd, s, person):
                    done.append(path)
            else:
                own(fd, person)
        elif s.st_mode & 0o077 or acl_of(fd):
            if s.st_uid != person.pw_uid:
                if s.st_mode & 0o007:
                    raise Refuse("file-open", "it belongs to another account and has a second name", file=path)
                return True  # not for everybody, and Free time is in no group
            # Only the closed folder above protects a file, and a second name goes around it.
            before.keep(fd, s, path); before.save(); close(fd, stat.S_IMODE(s.st_mode) & 0o700)
    return True


def look(record, person, mend=False, stopped=False):
    """Every right that is open: [(path, needs Free time stopped)], and with `mend` closes it. Also gives the files that got a copy of their own."""
    found, copies, before = [], [], Before() if mend else None
    wrong, inner = [], 0
    for path, want in own_places(record, person):
        with Chain(path) as c:
            s = os.fstat(c.fd)
            if stat.S_IMODE(s.st_mode) != want(stat.S_IMODE(s.st_mode)) or (acl_of(c.fd) and (path == person.pw_dir or path in [f["path"] for f in folders_of(record)])):
                wrong.append((path, want)); found.append((path, True))
                if before:
                    before.keep(c.fd, s, path)
    for f in folders_of(record):
        with Chain(f["path"]) as c:
            for folder, name, rel, s in walk(c.fd):
                kind = kind_of(name, s, record, person)
                if not kind:
                    continue
                path = f["path"] + "/" + rel
                if kind == "second":
                    with held(folder, name, s) as fd:
                        if fd is None or not (s.st_mode & 0o007 or s.st_uid == person.pw_uid and (s.st_mode & 0o070 or acl_of(fd))):
                            continue
                        if before and s.st_uid == person.pw_uid:
                            before.keep(fd, s, path)
                inner += 1
                if kind != "copy":
                    found.append((path, kind == "theirs" and stat.S_ISDIR(s.st_mode)))
    if not mend:
        return found, copies
    before.save(); step("rights-saved")
    for n, (path, want) in enumerate(wrong):
        with Chain(path) as c:
            close(c.fd, want(stat.S_IMODE(os.fstat(c.fd).st_mode)))
        if n == len(wrong) // 2:
            step("rights-half")
    for f in folders_of(record) if inner else ():
        with Chain(f["path"]) as c:
            for folder, name, rel, s in walk(c.fd):
                if not mend_one(folder, name, f["path"] + "/" + rel, s, record, person, before, copies) and stopped:
                    with held(folder, name, s) as fd:
                        if fd is not None:
                            own(fd, person); close(fd, stat.S_IMODE(s.st_mode) & 0o700)
    return found, copies


def settle(record, person):
    """Closes what can be closed without stopping anybody: second names, and files Free time made."""
    found, _ = look(record, person)
    if found and not any(stops for _, stops in found):
        for path in look(record, person, mend=True)[1]:
            sys.stderr.write("Free time made %s: the project has a copy of its own now.\n" % json.dumps(path))


def links_out(record, person, left_open):
    """Links in the project that lead to a place nobody spoke about. The unit does not show those places; the account alone could read them."""
    shut = [f["path"] for f in folders_of(record)] + [person.pw_dir, "/usr", "/etc", "/bin", "/lib", "/lib64", "/sbin", "/proc", "/dev", "/sys"] + list(left_open)
    out = []
    for f in folders_of(record):
        with Chain(f["path"]) as c:
            for folder, name, rel, s in walk(c.fd):
                if stat.S_ISLNK(s.st_mode):
                    with contextlib.suppress(OSError):
                        link = f["path"] + "/" + rel
                        to = os.path.normpath(os.path.join(os.path.dirname(link), os.readlink(name, dir_fd=folder)))
                        if not any(inside(to, x) for x in shut) and os.path.lexists(to):
                            out.append({"link": link, "target": to})
    return out


# ---------------------------------------------------------------- the record
def folders_of(record):
    return [f for p in record["projects"] for f in [p["folder"]] + p.get("linkedFolders", [])]


def free_numbers(record):
    return {n for n in [record["uid"]] + record["earlier"] if n > 0}


def still_ours(number):
    """A deleted account's number can go to somebody else, whose programs are none of our business."""
    try:
        return pwd.getpwuid(number).pw_name == ACCOUNT
    except KeyError:
        return True


def shared_record(record):
    """The record in the words all systems share (ProtectedProjectsRecord). T3 of the person asks for it over the socket."""
    accounts = {"person": str(record["personId"]), "freeTime": str(record["uid"])}
    if record["earlier"]:
        accounts["earlierFreeTime"] = [str(n) for n in record["earlier"]]
    return {"version": VERSION, "checkVersion": record["checkVersion"], "host": "linux", "accounts": accounts, "projects": record["projects"]}


def read_record():
    """The record, or None without one. Nothing in it is believed before it has its whole shape."""
    record = load(RECORD)
    if record is None:
        return None
    try:
        good = record["version"] == VERSION and record["state"] in ("setting up", "protected", "undoing") and isinstance(record["uid"], int) and isinstance(record["personId"], int)
        good = good and all(isinstance(n, int) for n in record["earlier"]) and all(f["path"].startswith("/") and f["number"]["file"] for f in folders_of(record)) and record["projects"]
        good = good and isinstance(record["checkVersion"], int) and isinstance(record["leftOpen"], list)
    except (KeyError, TypeError, AttributeError):
        good = False
    if not good:
        raise Refuse("record-unreadable", "its shape is unknown")
    return record


def save_record(record):
    write(RECORD, json.dumps(record), 0o600)


def person_of(record):
    try:
        return pwd.getpwuid(record["personId"])
    except KeyError:
        raise Impossible("The account that set up the protection (%d) is gone." % record["personId"])


# ---------------------------------------------------------------- the account
def account():
    try:
        return pwd.getpwnam(ACCOUNT)
    except KeyError:
        return None


def local_account(name):
    return any(l.split(":")[0] == name for l in (text_of("/etc/passwd") or "").split("\n"))


def groups_of(who):
    return set(os.getgrouplist(ACCOUNT, who.pw_gid))


def make_account(record):
    who, want = account(), record["uid"]
    if not who:
        group = ["--gid", ACCOUNT] if sh("getent", "group", ACCOUNT)[0] == 0 else ["--user-group"]
        number = ["--uid", str(want)] if want > 0 and sh("getent", "passwd", str(want))[0] else []
        must("useradd", "--system", *group, *number, "--no-create-home", "--home-dir", HOME, "--shell", "/bin/bash", "--comment", "T3 Code Free time", ACCOUNT)
        who = account()
    step("account-made")
    if who.pw_uid == 0 or who.pw_uid == record["personId"]:
        raise Impossible("The account %s is not one of its own." % ACCOUNT)
    if want > 0 and who.pw_uid != want:
        record["earlier"] = sorted(set(record["earlier"] + [want]))
        sh("systemctl", "unmask", "user@%d.service" % want)
    record["uid"] = who.pw_uid; save_record(record)
    # Locked and expired: no screen, ssh, cron or su sign-in. systemd starts it without a sign-in.
    must("usermod", "--lock", "--expiredate", "1", ACCOUNT)
    if groups_of(who) != {who.pw_gid}:
        must("usermod", "-G", "", ACCOUNT)
    for f in ("/etc/subuid", "/etc/subgid"):
        lines = (text_of(f) or "").splitlines(True)
        keep = [l for l in lines if l.split(":")[0] not in (ACCOUNT, str(who.pw_uid))]
        if keep != lines:
            write(f, "".join(keep))
    for p in [LINGER] + CRONS:
        remove(p)
    if not os.path.isdir(HOME):
        os.mkdir(HOME, 0o700)
    with Chain(HOME) as c:
        if os.fstat(c.fd).st_uid in record["earlier"]:  # the account was deleted and made again with another number
            for folder, name, _, s in walk(c.fd):
                with held(folder, name, s) as fd:
                    if fd is not None and s.st_uid in record["earlier"]:
                        own(fd, who)
        own(c.fd, who); os.chmod(it(c.fd), 0o700)
    return who


def assert_account(record):
    who = account()
    if not who or who.pw_uid != record["uid"] or who.pw_uid == 0:
        raise Refuse("setup-not-finished", "the Free-time account is gone or another one")
    names = [grp.getgrgid(g).gr_name for g in sorted(groups_of(who) - {who.pw_gid})]
    if names or grp.getgrgid(who.pw_gid).gr_name != ACCOUNT:
        raise Refuse("too-many-rights", group=", ".join(names) or grp.getgrgid(who.pw_gid).gr_name)
    line = next((l.split(":") for l in (text_of("/etc/shadow") or "").split("\n") if l.startswith(ACCOUNT + ":")), None)
    if not line or not line[1].startswith("!") or line[7] != "1":
        raise Refuse("too-many-rights", group="it can sign in")
    for f in ("/etc/subuid", "/etc/subgid"):
        if any(l.split(":")[0] in (ACCOUNT, str(who.pw_uid)) for l in (text_of(f) or "").split("\n")):
            raise Refuse("too-many-rights", group="extra account numbers")
    if sh("systemctl", "is-enabled", "user@%d.service" % who.pw_uid)[1] != "masked" or any(map(os.path.exists, [LINGER] + CRONS)):
        raise Refuse("too-many-rights", group="it may start things by itself")
    return who


# ---------------------------------------------------------------- the unit: the wall itself
def system_folders():
    return [d for d in ("bin", "sbin", "lib", "lib32", "lib64", "libx32") if os.path.isdir("/" + d)]


def units(record):
    run = "%s -I %s %%s" % (PYTHON, ME)
    job = lambda about, words, more="": "[Unit]\nDescription=%s\nStartLimitIntervalSec=0\n[Service]\n%sExecStart=%s\n" % (about, more, run % words)
    return {
        FREE: """[Unit]
Description=T3 Code Free time agents
Requires={gate}
After={gate} network.target
StartLimitIntervalSec=0
[Service]
# exec: a start only counts when the program really runs.
Type=exec
User={name}
Group={name}
WorkingDirectory={home}
Environment=HOME={home}
# The shell is the program of the unit, so a system with SELinux does not refuse files of the home.
ExecStart=/bin/bash -c 'exec /bin/bash "$HOME/start"'
# What runs is looked at, not only what this file says. A bad answer ends the unit.
# It looks from the computer: systemd would start even a "+" program inside RootDirectory and the mounts of this unit.
RootDirectoryStartOnly=yes
ExecStartPost=+/usr/bin/nsenter --target 1 --mount -- {look}
# Only what is listed here exists for the agents: everything else has no name at all.
RootDirectory={root}
MountAPIVFS=yes
BindReadOnlyPaths=/usr /etc{binds} -/run/systemd/resolve -/run/NetworkManager/resolv.conf -/var/lib/ca-certificates
BindPaths={home}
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
""".format(gate=GATE, name=ACCOUNT, home=HOME, root=ROOT, look=run % "seen $MAINPID", binds="".join(" /" + d for d in system_folders() if not os.path.islink("/" + d))),
        GATE: job("T3 Code test before Free time starts", "gate", "Type=oneshot\n"),
        "t3code-test.service": job("T3 Code regular test", "test", "Type=oneshot\n"),
        TIMER: "[Unit]\nDescription=T3 Code regular test\n[Timer]\nOnActiveSec=10min\nOnUnitActiveSec=10min\n[Install]\nWantedBy=timers.target\n",
        WATCH: job("T3 Code test when a file arrives in a protected project", "watch", "Restart=on-failure\nRestartSec=5\nNice=5\nLimitNOFILE=524288\n") + "[Install]\nWantedBy=multi-user.target\n",
        SOCKET: "[Unit]\nDescription=T3 Code protected projects, for the person only\n[Socket]\nListenStream=%s\nSocketUser=%d\nSocketMode=0600\nAccept=yes\n[Install]\nWantedBy=sockets.target\n" % (DOOR, record["personId"]),
        "t3code-protect@.service": "[Unit]\nDescription=T3 Code protected projects, one question\nStartLimitIntervalSec=0\n[Service]\nStandardInput=socket\nStandardOutput=socket\nStandardError=journal\nExecStart=%s\n" % (run % "serve"),
    }


def profile():
    """Ubuntu refuses a browser its own sandbox unless the program has a profile."""
    if os.path.exists("/proc/sys/kernel/apparmor_restrict_unprivileged_userns") and os.path.exists("/etc/apparmor.d/abi/4.0") and have("apparmor_parser"):
        return "# T3 Code, protected projects: programs of Free time may make a sandbox of their own.\nabi <abi/4.0>,\ninclude <tunables/global>\nprofile t3code-free %s/** flags=(unconfined) {\n  userns,\n}\n" % HOME
    return None


def make_root():
    for d in ("", "/usr", "/etc", "/proc", "/sys", "/dev", "/run", "/tmp", "/var", "/var/tmp", "/var/lib", HOME, "/root", "/home"):
        os.makedirs(ROOT + d, 0o755, exist_ok=True)
    for d in system_folders():
        at = ROOT + "/" + d
        if os.path.islink("/" + d) and not os.path.islink(at):
            os.symlink(os.readlink("/" + d), at)
        elif not os.path.lexists(at):
            os.mkdir(at, 0o755)


def make_units(record):
    make_root()
    for name, text in units(record).items():
        if text_of(UNITS + name) != text:
            write(UNITS + name, text)
        step("units-half")
    if profile():
        write(PROFILE, profile()); must("apparmor_parser", "-r", PROFILE)
    # Without its own user manager nothing can linger or start at sign-in under this account.
    must("systemctl", "mask", "user@%d.service" % record["uid"])
    must("systemctl", "daemon-reload")
    must("systemctl", "enable", "--now", SOCKET, TIMER)


def words(text):
    return sorted(text.split())


def assert_unit(record):
    for name, text in units(record).items():
        if text_of(UNITS + name) != text:
            raise Refuse("setup-not-finished", "changed or missing: " + name)
    if not os.path.isfile(ME):
        raise Refuse("setup-not-finished", "changed or missing: " + ME)
    if profile() and text_of(PROFILE) != profile():
        raise Refuse("setup-not-finished", "changed or missing: " + PROFILE)
    # What systemd will really do, after every addition from elsewhere.
    want = {"FragmentPath": UNITS + FREE, "NeedDaemonReload": "no", "User": ACCOUNT, "Group": ACCOUNT, "SupplementaryGroups": "", "DynamicUser": "no", "RootDirectory": ROOT, "RootDirectoryStartOnly": "yes", "RootImage": "",
            "NoNewPrivileges": "yes", "CapabilityBoundingSet": "", "AmbientCapabilities": "", "PrivateTmp": "yes", "PrivateDevices": "yes", "PrivateIPC": "yes", "ProtectProc": "invisible",
            "ProtectControlGroups": "yes", "Type": "exec", "KillMode": "control-group", "Delegate": "no", "BindPaths": HOME + ":" + HOME + ":rbind"}
    lists = {"RestrictAddressFamilies": "AF_INET AF_INET6 AF_UNIX AF_NETLINK"}
    got = dict(l.split("=", 1) for l in sh("systemctl", "show", FREE, "-p", ",".join(list(want) + list(lists) + ["DropInPaths", "Requires", "BindReadOnlyPaths"]))[1].split("\n") if "=" in l)
    for k, v in want.items():
        if got.get(k, "") != v:
            raise Refuse("setup-not-finished", "the unit is changed: %s is '%s'" % (k, got.get(k)))
    for k, v in lists.items():
        if words(got.get(k, "")) != words(v):
            raise Refuse("setup-not-finished", "the unit is changed: %s is '%s'" % (k, got.get(k)))
    shown = {p.split(":")[0].lstrip("-") for p in got.get("BindReadOnlyPaths", "").split()}
    extra = shown - {"/usr", "/etc", "/run/systemd/resolve", "/run/NetworkManager/resolv.conf", "/var/lib/ca-certificates"} - {"/" + d for d in system_folders()}
    if extra:
        raise Refuse("setup-not-finished", "the unit shows more than it should: " + ", ".join(sorted(extra)))
    if GATE not in got.get("Requires", "").split():
        raise Refuse("setup-not-finished", "the unit starts without the test")
    # Some distributions ship additions for every service; only those may be there.
    if [p for p in got.get("DropInPaths", "").split() if not p.startswith("/usr/lib/systemd/system/service.d/")]:
        raise Refuse("setup-not-finished", "something is added to the unit: " + got["DropInPaths"])


def running(uid):
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            t = text_of("/proc/%s/status" % p)
            if t and "\nState:\tZ" not in t and str(uid) in t.split("\nUid:")[1].split("\n")[0].split():
                out.append(int(p))
    return out


def unit_is_on():
    return sh("systemctl", "is-active", FREE)[1] in ("active", "activating", "reloading")


def assert_running(record, main=None):
    """What the running unit really is, asked of the kernel. `main`: this process has to be one of it."""
    processes = running(record["uid"])
    if main and main not in processes:
        raise Refuse("setup-not-finished", "the unit does not run as the Free-time account")
    who, rows = account(), mounts()
    host = {n: os.readlink("/proc/1/ns/" + n) for n in ("mnt", "ipc")}
    closed = [f["path"] for f in folders_of(record)] + [person_of(record).pw_dir]
    spots = [(mount_of(p, rows)["dev"], os.path.normpath(os.path.join(mount_of(p, rows)["root"], os.path.relpath(p, mount_of(p, rows)["at"]))), p) for p in closed]
    for p in processes:
        try:
            # The regular test and the last moment of a program look the same from here: gone is fine.
            group = text_of("/proc/%d/cgroup" % p)
            facts = dict(l.split(":\t", 1) for l in (text_of("/proc/%d/status" % p) or "").split("\n") if ":\t" in l)
            if not group or not facts or facts["State"][0] in "ZX":
                continue
            bad = None
            if not inside(group.strip().split("::", 1)[1], "/system.slice/" + FREE):
                bad = "a program of the account runs outside the unit"
            elif set(facts["Uid"].split()) != {str(who.pw_uid)} or set(facts["Gid"].split()) != {str(who.pw_gid)} or set(facts["Groups"].split()) - {str(who.pw_gid)}:
                bad = "a program of the unit has another account or group"
            elif facts["NoNewPrivs"] != "1" or int(facts["CapBnd"], 16) and os.readlink("/proc/%d/ns/user" % p) == os.readlink("/proc/1/ns/user"):
                bad = "a program of the unit can get more rights"
            elif any(os.readlink("/proc/%d/ns/%s" % (p, n)) == host[n] for n in host):
                bad = "a program of the unit sees the whole computer"
            else:
                for m in mounts(p):
                    hit = next((path for dev, root, path in spots if m["dev"] == dev and (inside(root, m["root"]) or inside(m["root"], root))), None)
                    if hit:
                        raise Refuse("file-open", "the unit shows it at " + m["at"], file=hit)
            if bad:
                raise Refuse("setup-not-finished", "%s: %s" % (bad, facts.get("Name", "?")))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as e:
            if e.errno not in (errno.ESRCH, errno.EINVAL):
                raise


def as_account(who, work):
    """Runs work() as the account, outside its unit: what the kernel allows it when the first wall is gone."""
    r, w = os.pipe()
    pid = os.fork()
    if not pid:
        out = ["the test broke"]
        try:
            os.close(r)
            os.initgroups(ACCOUNT, who.pw_gid); os.setresgid(who.pw_gid, who.pw_gid, who.pw_gid); os.setresuid(who.pw_uid, who.pw_uid, who.pw_uid)
            os.chdir("/"); out = work()
        except BaseException as e:
            out = ["the test broke: %r" % e]
        finally:
            os.write(w, json.dumps(out).encode()); os._exit(0)
    os.close(w)
    with os.fdopen(r, "rb") as f:
        raw = f.read()
    os.waitpid(pid, 0)
    return json.loads(raw.decode() or '["the test gave no answer"]')


def silence(record):
    """Ends the unit with everything in it, then whatever else the account runs. Believed only when nothing is left."""
    sh("systemctl", "stop", FREE)
    for uid in filter(still_ours, free_numbers(record)):
        for _ in range(100):
            if not running(uid):
                break
            # -1 as the account itself: all its programs in one call, also those that are being born.
            pid = os.fork()
            if not pid:
                with contextlib.suppress(BaseException):
                    os.setresuid(uid, uid, uid); os.kill(-1, signal.SIGKILL)
                os._exit(0)
            os.waitpid(pid, 0); time.sleep(0.1)
        else:
            raise Refuse("stop-not-confirmed", "%d programs are left" % len(running(uid)))


# ---------------------------------------------------------------- localhost: one table of its own, beside every other firewall
WALL = "inet t3code_free"


def wall_text(uid, unit):
    """New connections of the account to this computer are refused, except to itself. Nothing of anybody else is matched."""
    mine = '  meta mark 0x74336672 ct state new socket cgroupv2 level 2 "system.slice/%s" meta mark set 0 accept\n' % FREE if unit else ""
    return """table {0}
delete table {0}
table {0} {{
 chain from_free {{
  type filter hook output priority 0; policy accept;
  oif lo meta skuid {1} ct state new meta l4proto {{ tcp, udp }} th dport 53 accept comment "names of the internet"
  oif lo meta skuid {1} ct state new meta mark set 0x74336672
 }}
 chain to_this_computer {{
  type filter hook input priority 0; policy accept;
{2}  iif lo meta mark 0x74336672 ct state new reject comment "T3 Code: Free time and localhost"
 }}
}}
""".format(WALL, uid, mine)


def nft(text, *flags):
    p = subprocess.Popen(["nft", *flags, "-f", "-"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(text.encode())[0].decode("utf-8", "replace").strip()
    return p.returncode, out


def wall_number():
    """The running unit's own number for the kernel: a new start is a new one, and the rule has to be written again."""
    try:
        return str(os.stat("/sys/fs/cgroup/system.slice/" + FREE).st_ino)
    except OSError:
        return ""


def put_wall(record):
    """Returns why the rule is not there, or ''."""
    if not have("nft"):
        return "nft is not installed"
    unit = wall_number()
    code, out = nft(wall_text(record["uid"], unit))
    remove(RUN + "/wall")
    if code:
        sh("nft", "delete", "table", *WALL.split())
        return out[-300:] or "the rule could not be loaded"
    os.makedirs(RUN, 0o755, exist_ok=True)
    write(RUN + "/wall", json.dumps({"unit": unit, "rules": wall_rules()}), 0o600)
    return ""


def wall_rules():
    code, out = sh("nft", "list", "table", *WALL.split())
    return out if code == 0 else None


def wall_gap(record):
    """Why localhost is open to Free time now, or ''. Changes nothing."""
    if not have("nft"):
        return "nft is not installed"
    if not unit_is_on():
        code, out = nft(wall_text(record["uid"], ""), "-c")
        return out[-300:] or "the rule cannot be loaded" if code else ""
    was = json.loads(text_of(RUN + "/wall") or "{}")
    return "" if was.get("rules") and was["rules"] == wall_rules() and was["unit"] == wall_number() else "the rule is gone or changed"


# ---------------------------------------------------------------- the check
POWERS = ("/run/docker.sock", "/run/podman/podman.sock", "/run/containerd/containerd.sock", "/run/libvirt/libvirt-sock", "/var/snap/lxd/common/lxd/unix.socket", "/var/lib/incus/unix.socket")


def screens():
    """Screens of this computer that let the account in without a key. The unit does not hide a nameless socket."""
    out = []
    for n in sorted({l.split()[-1] for l in (text_of("/proc/net/unix") or "").split("\n") if "/tmp/.X11-unix/X" in l}):
        with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX) as s:
            s.settimeout(3); s.connect("\0" + n[1:] if n[0] == "@" else n)
            s.sendall(struct.pack("<BxHHHHxx", 0x6C, 11, 0, 0, 0))
            if s.recv(1) == b"\x01":
                out.append("the screen %s lets everybody in" % n.rsplit("X", 1)[1])
    return sorted(set(out))


def real_try(record):
    """The plain attempts, made by the account itself. Any answer but "not allowed" counts as open, also "not there"."""
    paths = [f["path"] for f in folders_of(record)] + [person_of(record).pw_dir]

    def work():
        out = []
        for p in paths:
            for go in (lambda: os.listdir(p), lambda: os.stat(p + "/t3code-try"), lambda: os.open(p + "/t3code-try", os.O_WRONLY | os.O_CREAT | os.O_EXCL)):
                try:
                    go(); out.append(["open", p])
                    with contextlib.suppress(OSError):
                        os.unlink(p + "/t3code-try")
                except PermissionError:
                    pass
                except OSError as e:
                    out.append(["open", p, errno.errorcode.get(e.errno, "?")])
            up = os.path.dirname(p)
            while True:
                with contextlib.suppress(OSError):
                    if os.access(up, os.W_OK) and not os.stat(up).st_mode & stat.S_ISVTX:
                        out.append(["open", up, "it can be swapped"])
                if up == "/":
                    break
                up = os.path.dirname(up)
        for s in POWERS:
            if os.access(s, os.W_OK):
                out.append(["power", s])
        return out + [["power", s] for s in screens()]
    for row in as_account(account(), work):
        if row[0] == "open":
            raise Refuse("file-open", " ".join(row[2:]), file=row[1])
        if row[0] == "power":
            raise Refuse("too-many-rights", group=row[1])
        raise Refuse("setup-not-finished", "the real try broke: %s" % row)
    # Tried by the administrator: for the account the rule for localhost may hide it now, and not after the next start.
    with contextlib.suppress(OSError):
        socket.create_connection(("127.0.0.1", 2375), 0.3).close()
        raise Refuse("too-many-rights", group="Docker on port 2375")


def window():
    """Is somebody signed in at a screen of this computer?"""
    for l in sh("loginctl", "list-sessions", "--no-legend")[1].split("\n"):
        if l.split() and sh("loginctl", "show-session", l.split()[0], "-p", "Type", "--value")[1] in ("x11", "wayland", "mir"):
            return True
    return False


def assert_folders(record, person):
    rows, drives = mounts(), {}
    for f in folders_of(record):
        number, drives[f["path"]] = folder_holds(f["path"], person, rows)
        if number != f["number"]:
            raise Refuse("folder-changed", folder=f["path"])
    drive_holds(person.pw_dir, rows)
    return drives


def check(record=None, state="protected"):
    """Every reason to say no, the gravest first. Changes nothing."""
    record = record or read_record()
    if record is None:
        raise Refuse("setup-not-finished", "there is no record")
    if record["state"] != state:
        raise Refuse("setup-not-finished", record["state"])
    if record["checkVersion"] != CHECK_VERSION:
        raise Refuse("record-other-check")
    computer(); assert_note()
    person = person_of(record)
    drives = assert_folders(record, person)
    assert_account(record); assert_unit(record)
    found, _ = look(record, person)
    if found:
        raise Refuse("file-open", "%d in all" % len(found), file=found[0][0])
    real_try(record); assert_running(record)
    told, gap = [], wall_gap(record)
    if gap:
        told.append({"key": "localhost-open", "detail": gap})
    if state == "protected" and (text_of(WATCHING) != "yes" or not watcher_is_on()):
        told.append({"key": "watcher-off", "detail": text_of(WATCHING) or "it does not run"})
    links = links_out(record, person, record["leftOpen"])
    if links:
        told.append({"key": "links-out", "detail": "%d, the first is %s" % (len(links), links[0]["link"])})
    answer = {"closed": True, "window": window(), "drives": drives, "freeTime": "running" if unit_is_on() else "stopped" if os.path.exists(STOPPED) else "ready"}
    return dict(answer, told=told) if told else answer


def note_text():
    # Everybody can read it, so it names no folder. A T3 that does not know the key does not start.
    return json.dumps({"schemaVersion": 1, "organization": ORGANIZATION, "protectedProjects": {"version": VERSION}})


def assert_note():
    if text_of(NOTE) != note_text():
        raise Refuse("setup-not-finished", "the note for other T3 versions is missing or changed")


# ---------------------------------------------------------------- the actions
def company():
    """A policy file of somebody else is theirs: never touched."""
    text = text_of(NOTE)
    if text is None and not os.path.lexists(NOTE):
        return
    try:
        who = json.loads(text)["organization"]
    except (TypeError, ValueError, KeyError):
        who = None
    if who != ORGANIZATION:
        raise Refuse("company-policy", "a policy file of somebody else", company=str(who) if who else "A company")


def wanted_from(rest):
    """The input as T3 writes it, or the short form for a terminal."""
    wanted, paths, pick = {}, [], None
    rest = list(rest)
    while rest:
        word = rest.pop(0)
        if word in ("--input", "--person", "--account") and not rest:
            raise Impossible("After %s something is missing." % word)
        if word == "--input":
            try:
                with open(rest.pop(0), encoding="utf-8") as f:
                    wanted = json.load(f)
            except (OSError, ValueError) as e:
                raise Impossible("The input cannot be read: %s" % type(e).__name__)
            if not isinstance(wanted, dict) or any(not isinstance(wanted.get(k) or [], list) for k in ("projects", "leftOpen")):
                raise Impossible("The input is not what T3 writes.")
        elif word == "--person":
            wanted["person"] = rest.pop(0)
        elif word == "--account":
            pick = rest.pop(0).partition("/")
        elif word == "--delete-free-time-files":
            wanted["deleteFreeTimeFiles"] = True
        elif word.startswith("-"):
            raise Impossible("Unknown word: %s" % word)
        else:
            paths.append(os.path.abspath(word))
    if paths:
        if not pick or not pick[0]:
            raise Impossible("Say which account of T3 may see the project: --account codex/codex (the account's name in T3 and its provider).")
        wanted["projects"] = [{"path": p, "account": {"instanceId": pick[0], "driver": pick[2] or pick[0]}} for p in paths]
    return wanted


def person_from(wanted):
    name = str(wanted.get("person") or os.environ.get("SUDO_UID") or os.environ.get("PKEXEC_UID") or os.getuid())
    try:
        person = pwd.getpwuid(int(name)) if name.isdigit() else pwd.getpwnam(name)
    except KeyError:
        raise Impossible("There is no account %s on this computer." % name)
    if person.pw_uid == 0:
        raise Refuse("built-in-administrator")
    if not local_account(person.pw_name):
        raise Impossible("The account %s does not come from this computer itself. T3 has not been tested with that." % person.pw_name)
    return person


def entries_from(wanted, person, rows):
    entries = []
    text = lambda x: isinstance(x, str) and x.strip() != ""
    for p in wanted.get("projects") or ():
        pick = p.get("account") if isinstance(p, dict) else None
        linked = p.get("linkedFolders") or [] if isinstance(p, dict) else []
        if not isinstance(pick, dict) or not isinstance(linked, list) or not all(map(text, linked)) or not text(p.get("path")) or not text(pick.get("instanceId")) or not text(pick.get("driver")):
            raise Impossible("For each project its folder and the one account that may see it are needed.")
        place = lambda path: {"path": path, "number": folder_holds(path, person, rows)[0]}
        entry = {"folder": place(p["path"]), "account": {k: pick[k] for k in ("instanceId", "driver", "login") if k in pick}}
        if linked:
            entry["linkedFolders"] = [place(path) for path in linked]
        entries.append(entry)
    return entries


def setup(wanted):
    computer(); company()
    person = person_from(wanted)
    try:
        old = read_record()
    except Refuse:
        old = None  # damaged or from another version: the old rights and the account are still there
    if old and old["state"] == "undoing":
        raise Impossible("Undo was not finished. Run undo again first.")
    if old and old["personId"] != person.pw_uid:
        raise Impossible("The protection belongs to another account of this computer. Undo it there first.")
    if not old and not os.path.exists(BEFORE) and not os.path.exists(NOTE) and (account() or os.path.lexists(HOME) or os.path.lexists(ROOT)):
        raise Impossible("This computer already has an account or folder with the name T3 needs (%s)." % ACCOUNT)
    rows = mounts()
    if os.path.realpath(person.pw_dir) != person.pw_dir or not os.path.isdir(person.pw_dir) or os.stat(person.pw_dir).st_uid != person.pw_uid:
        raise Impossible("The home folder of %s, %s, is missing, a link or somebody else's." % (person.pw_name, person.pw_dir))
    drive_holds(person.pw_dir, rows)
    entries = entries_from(wanted, person, rows)
    given = {e["folder"]["path"] for e in entries}
    if len(given) < len(entries):
        raise Impossible("One folder is named twice: it would be open which account may see it.")
    kept = [p for p in old["projects"] if p["folder"]["path"] not in given] if old else []
    for p in kept:
        for f in [p["folder"]] + p.get("linkedFolders", []):
            if folder_holds(f["path"], person, rows)[0] != f["number"]:
                raise Refuse("folder-changed", folder=f["path"])
    if not entries and not kept:
        raise Impossible("Which folder should be protected?")
    if isinstance(wanted.get("t3Home"), str) and not inside(os.path.realpath(wanted["t3Home"]), os.path.realpath(person.pw_dir)):
        raise Refuse("file-open", "T3's own folder is outside the person's home", file=wanted["t3Home"])
    who = account()
    record = {"version": VERSION, "checkVersion": CHECK_VERSION, "state": "setting up", "personId": person.pw_uid, "uid": old["uid"] if old else who.pw_uid if who else -1, "earlier": old["earlier"] if old else [],
              "projects": kept + entries, "leftOpen": sorted({os.path.normpath(p) for p in (wanted.get("leftOpen") or []) + (old["leftOpen"] if old else []) if isinstance(p, str)})}
    links = links_out(record, person, record["leftOpen"])
    if links:
        raise Questions(links=links[:200])
    for d, mode in ((ETC, 0o755), (OWN, 0o700)):
        if os.path.lexists(d) and (not stat.S_ISDIR(os.lstat(d).st_mode) or os.lstat(d).st_uid):
            raise Impossible("%s is there already and not a folder of the administrator." % d)
        os.makedirs(d, mode, exist_ok=True); os.chmod(d, mode)
    save_record(record); step("record")
    write(NOTE, note_text()); step("note")
    keep_program(); step("program")
    sh("systemctl", "stop", WATCH); silence(record)
    make_account(record); step("account")
    make_units(record); step("units")
    look(record, person, mend=True, stopped=True); step("rights")
    check(record, "setting up"); step("checked")
    os.sync()  # "protected" may never be on the disk before the rights it speaks of
    record["state"] = "protected"; save_record(record); step("done")
    start_watcher()
    return {"done": True, "check": check(record)}


def keep_program():
    """The units run a copy that only the administrator can change."""
    if os.path.realpath(__file__) != ME:
        with open(__file__, "rb") as f:
            write(ME, f.read(), 0o600)


def watcher_is_on():
    return bool(text_of(WATCHING)) and sh("systemctl", "is-active", WATCH)[1] == "active"


def start_watcher():
    """A new look at the record. Its first round through the folders has to be over, or a file could arrive unseen."""
    remove(WATCHING)
    sh("systemctl", "enable", WATCH); sh("systemctl", "restart", WATCH)
    for _ in range(300):
        if text_of(WATCHING) or sh("systemctl", "is-active", WATCH)[1] == "failed":
            break
        time.sleep(0.1)


def repair(record):
    """Free time is off while this runs. Starts nothing."""
    if record is None or record["state"] != "protected":
        raise Refuse("setup-not-finished", record["state"] if record else "there is no record")
    company(); computer()
    silence(record)
    person = person_of(record)
    for f in folders_of(record):  # nothing is closed in a folder that is not the one
        try:
            with Chain(f["path"]) as c:
                if number_of(f["path"], c.fd, mounts()) != f["number"]:
                    raise Refuse("folder-changed", folder=f["path"])
        except OSError as e:
            raise Refuse("folder-missing", str(e), folder=f["path"])
    if text_of(NOTE) != note_text():
        write(NOTE, note_text())
    if not os.path.exists(ME):
        keep_program()
    make_account(record); make_units(record)
    _, copies = look(record, person, mend=True, stopped=True)
    if not watcher_is_on():
        start_watcher()
    return copies


def start():
    remove(STOPPED); remove(RUN + "/refused")
    sh("systemctl", "reset-failed", FREE)
    code, out = sh("systemctl", "start", FREE)  # its test and its look take the lock themselves
    with alone():
        answer = check()
    refused = text_of(RUN + "/refused")
    if code and refused:
        return json.loads(refused)
    if code:
        raise Impossible("Free time did not start: " + (sh("journalctl", "-u", FREE, "-n", "3", "--no-pager", "-o", "cat")[1][-300:] or out))
    return answer


def stop(record):
    if record is None:
        raise Refuse("setup-not-finished", "there is no record")
    write(STOPPED, "")
    silence(record)
    return {"stopped": True}


def test():
    """Every 10 minutes, and at once when the watcher sees something it cannot close alone."""
    with alone():
        record = read_record()
        if record is None or record["state"] != "protected":
            return {"closed": False, "detail": "nothing to test"}
        try:
            person = person_of(record); assert_folders(record, person)
            settle(record, person)
            if unit_is_on() and wall_gap(record):
                put_wall(record)
            answer = check(record)
            if not watcher_is_on():
                start_watcher()
            return answer
        except (Refuse, Impossible, OSError) as e:
            sys.stderr.write("open: %s\n" % json.dumps(getattr(e, "answer", str(e)))); was = unit_is_on()
            silence(record); repair(record); answer = check(record)
    return start() if was and not os.path.exists(STOPPED) else answer


def gate():
    """systemd starts Free time only after this says yes."""
    with alone():
        record = read_record()
        if os.path.exists(STOPPED):
            raise Impossible("Free time was stopped. Allow it again first.")
        if record and record["state"] == "protected":
            assert_folders(record, person_of(record)); settle(record, person_of(record))
        answer = check(record)
        sys.stderr.write("localhost: %s\n" % (put_wall(record) or "closed"))
        return answer


def seen(main):
    """Right after the start: the running unit itself, and the rule with its new number."""
    try:
        return looked_at(main)
    except (Refuse, Impossible) as e:  # systemd only says that a program of the unit failed
        os.makedirs(RUN, 0o755, exist_ok=True); write(RUN + "/refused", json.dumps(e.answer), 0o600)
        raise


def looked_at(main):
    with alone():  # a test that runs beside this one has a program of the account outside the unit for a moment
        record = read_record()
        assert_unit(record); assert_running(record, main)  # a unit that lost its test before the start ends here
        sys.stderr.write("localhost: %s\n" % (put_wall(record) or "closed"))
    remove(RUN + "/refused")
    return {"closed": True}


def undo(wanted):
    record = read_record()
    if record is None:
        if os.path.exists(BEFORE) or account():
            raise Refuse("record-unreadable", "run setup again, then undo")
        tidy()
        return {"done": True}
    if record["state"] != "undoing":
        missing = [f["path"] for f in folders_of(record) if not os.path.lexists(f["path"])]
        kept = len([n for n in os.listdir(HOME) if n not in ("start", ".cache")]) if os.path.isdir(HOME) else 0
        asked = {}
        if kept and not wanted.get("deleteFreeTimeFiles"):
            asked["freeTimeFiles"] = {"folder": HOME, "count": kept}
        if missing and not wanted.get("missingFolders"):
            asked["missingFolders"] = missing
        if asked:
            raise Questions(**asked)
    record["state"] = "undoing"; save_record(record); step("undo-record")
    sh("systemctl", "disable", "--now", WATCH, TIMER); silence(record)
    under = [m["at"] for m in mounts() if inside(m["at"], HOME) or inside(m["at"], ROOT)]
    if under:
        raise Impossible("Something is mounted in %s. Unmount it first: undo deletes that folder." % under[0])
    put_rights_back(record, person_or_none(record)); step("undo-rights")
    sh("systemctl", "disable", "--now", SOCKET)
    if have("nft"):
        sh("nft", "delete", "table", *WALL.split())
    for name in units(record):
        remove(UNITS + name)
    step("undo-units")
    if os.path.exists(PROFILE):
        sh("apparmor_parser", "-R", PROFILE); remove(PROFILE)
    for uid in free_numbers(record):
        sh("systemctl", "unmask", "user@%d.service" % uid)
    must("systemctl", "daemon-reload"); sh("systemctl", "reset-failed", "t3code-*")
    empty(HOME); step("undo-home")
    if account():
        must("userdel", ACCOUNT)
    if sh("getent", "group", ACCOUNT)[0] == 0:
        must("groupdel", ACCOUNT)
    step("undo-account")
    empty(ROOT); empty(RUN)
    for p in (NOTE, BEFORE, STOPPED, ME, "/run/t3code-protect.sock"):
        remove(p)
    step("undo-note")
    os.sync(); remove(RECORD); step("undo-last")
    tidy()
    return {"done": True}


def empty(top):
    """Deletes a folder of T3 with everything in it, by handle, and never goes into another drive."""
    if not os.path.isdir(top) or os.path.islink(top):
        return
    import shutil
    shutil.rmtree(top)


def person_or_none(record):
    with contextlib.suppress(Impossible):
        return person_of(record)


def put_rights_back(record, person):
    before = Before().all

    def back(fd, old):
        os.chmod(it(fd), old["mode"])
        for name, value in old["acl"].items():
            os.setxattr(it(fd), name, bytes.fromhex(value))
        os.chmod(it(fd), old["mode"])
    numbers = {k.split("-")[0] for k in before}
    places = {o["path"] for o in before.values()}
    for f in folders_of(record):
        with contextlib.suppress(OSError), Chain(f["path"]) as c:
            for folder, name, rel, s in walk(c.fd):  # also a file that has another name by now
                if person and s.st_uid in free_numbers(record):  # the next account of this computer could get that number
                    with held(folder, name, s) as fd:
                        if fd is not None:
                            own(fd, person)
                if str(s.st_ino) in numbers and not stat.S_ISLNK(s.st_mode):
                    with held(folder, name, s) as fd:
                        old = before.get("%d-%s" % (s.st_ino, born(fd))) if fd is not None else None
                        if old:
                            back(fd, old); places.discard(old["path"])
    for path in sorted(places, key=len, reverse=True):
        with contextlib.suppress(OSError), Chain(path) as c:
            old = before.get("%d-%s" % (os.fstat(c.fd).st_ino, born(c.fd)))
            if old:
                back(c.fd, old)


def tidy():
    for base in (OWN, ETC, UNITS[:-1]):
        for n in os.listdir(base) if os.path.isdir(base) else ():
            if n.endswith(".new") and (base != UNITS[:-1] or n.startswith("t3code-")):
                remove(base + "/" + n)
    remove(PROFILE + ".new")
    for d in (OWN, ETC):
        if os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)


# ---------------------------------------------------------------- the watcher
IN_MOVED_TO, IN_CREATE, IN_OVERFLOW, IN_IGNORED = 0x80, 0x100, 0x4000, 0x8000
ARRIVES, SELF = IN_CREATE | IN_MOVED_TO, 0x4 | 0x400 | 0x800  # the folder itself: other rights, deleted, moved


def watch():
    """Sleeps until a file arrives in a protected folder, a closed folder gets other rights, or somebody changes the firewall."""
    record = read_record()
    if record is None or record["state"] != "protected":
        return
    person = person_of(record)
    os.makedirs(RUN, 0o755, exist_ok=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    known, roots, full = {}, {}, set()  # by the number the kernel gives each watched folder
    # All programs of root share one allowance. Without any left, sshd lets nobody in and systemctl hangs. So at most half
    # is taken, and when the others need so much that it ends before that, half of ours is given back.
    most = int(text_of("/proc/sys/fs/inotify/max_user_watches") or 8192) // 2

    def add(folder, path, mask):
        nonlocal most
        if len(known) >= most:
            full.add(path)
            return -1
        number = libc.inotify_add_watch(fd, os.fsencode(it(folder)), mask | 0x01000000)  # IN_ONLYDIR
        if number >= 0:
            known[number] = path
        elif ctypes.get_errno() not in GONE:
            full.add(path)
            for other in sorted(known)[len(known) // 2:]:  # the folders of the top came first and stay
                if other not in roots:
                    libc.inotify_rm_watch(fd, other); full.add(known.pop(other))
            most = len(known)
        return number

    def round_of(path):
        """A folder that arrived: watched first, then looked at, so nothing can slip in between."""
        with Chain(path) as c:
            add(c.fd, path, ARRIVES | (SELF if path in tops else 0))
            for folder, name, rel, s in walk(c.fd):
                if stat.S_ISDIR(s.st_mode):
                    with held(folder, name, s) as sub:
                        if sub is not None:
                            add(sub, path + "/" + rel, ARRIVES)
                one(folder, name, path + "/" + rel, s)

    def one(folder, name, path, s):
        """A file of Free time gets its copy now. Second names wait a moment: a package manager makes thousands of them."""
        kind = kind_of(name, s, record, person)
        if kind == "theirs" and not stat.S_ISDIR(s.st_mode):
            done = []
            with alone():
                now = read_record()
                if now and now["state"] == "protected":
                    mend_one(folder, name, path, s, record, person, None, done)
            for p in done:
                sys.stderr.write("Free time made %s: the project has a copy of its own now.\n" % json.dumps(p))
        elif kind == "theirs":
            need["test"] = True
        elif kind == "second" and s.st_mode & 0o077:
            need["settle"] = True

    def arrived(path, name):
        try:
            with Chain(path) as c:
                s = os.stat(name, dir_fd=c.fd, follow_symlinks=False)
                one(c.fd, name, path + "/" + name, s)
            if stat.S_ISDIR(s.st_mode):
                round_of(path + "/" + name)
        except OSError as e:
            if e.errno not in GONE:
                need["test"] = True

    tops, need = {f["path"] for f in folders_of(record)}, {"test": False, "settle": False}
    try:
        for path, _ in own_places(record, person):
            with Chain(path) as c:
                roots[add(c.fd, path, SELF)] = path
        for path in tops:
            round_of(path)
    except OSError as e:
        if e.errno not in GONE:
            raise
        write(WATCHING, "a folder is not there"); sys.stderr.write("%s\n" % e)
        answer_to("test", [])  # refuses and stops Free time; the regular test starts this again when the folder is back
        return
    told = lambda: write(WATCHING, "too many folders: %d are not watched" % len(full) if full else "yes")
    told(); missed = len(full)
    fire = None
    with contextlib.suppress(OSError):
        fire = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_CLOEXEC, 12); fire.bind((0, 1 << 6))  # the group of nftables
    sources = [fd] + ([fire] if fire else [])
    while True:
        if need["test"]:
            need.update(test=False, settle=False)
            sys.stderr.write("tested: %s\n" % json.dumps(answer_to("test", [])[1]))
        ready = select.select(sources, [], [], 1 if need["settle"] else None)[0]
        if not ready and need["settle"]:
            need["settle"] = False
            with alone():
                now = read_record()
                if now and now["state"] == "protected":
                    try:
                        settle(now, person)
                    except (Refuse, OSError):
                        need["test"] = True
        if fire in ready:
            with contextlib.suppress(OSError):
                while fire.recv(1 << 16, socket.MSG_DONTWAIT):
                    pass
            if unit_is_on() and wall_gap(record):
                with alone():
                    now = read_record()
                    if now and now["state"] == "protected" and wall_gap(record):
                        sys.stderr.write("the firewall was changed by somebody, localhost again: %s\n" % (put_wall(record) or "closed"))
        if fd not in ready:
            continue
        data, at = os.read(fd, 1 << 18), 0
        while at < len(data):
            number, mask, _, size = struct.unpack_from("iIII", data, at)
            name = os.fsdecode(data[at + 16:at + 16 + size].split(b"\0", 1)[0]); at += 16 + size
            path = known.get(number)
            if mask & IN_OVERFLOW:  # too much at once to be told one by one
                need["test"] = True
                for top in tops:
                    with contextlib.suppress(OSError):
                        round_of(top)
            elif mask & IN_IGNORED:
                known.pop(number, None)
            elif path and not name:
                need["test"] = need["test"] or number in roots
            elif path and mask & (IN_CREATE | IN_MOVED_TO) and not COPY.match(name) and any(inside(path, top) for top in tops):
                arrived(path, name)
        if len(full) != missed:
            told(); missed = len(full)


# ---------------------------------------------------------------- who asks
def serve():
    """One word from the person's own T3, over a socket only the person can open."""
    word = os.read(0, 64).decode("ascii", "replace").strip()
    os.write(1, (json.dumps(answer_to(word, [], by_socket=True)[1]) + "\n").encode())


def answer_to(word, rest, by_socket=False):
    def locked(go):
        with alone():
            return go()

    def mended():
        copies = repair(read_record()); return dict(check(), repaired=copies)

    def checked():
        record = read_record()
        if record and record["state"] == "protected":
            assert_folders(record, person_of(record)); settle(record, person_of(record))
        return check(record)
    actions = {"check": lambda: locked(checked), "repair": lambda: locked(mended), "stop": lambda: locked(lambda: stop(read_record())), "allow": start}
    if by_socket:
        actions["record"] = lambda: {"record": shared_record(read_record() or {})} if read_record() else {"record": None}
    else:
        actions.update({"setup": lambda: locked(lambda: setup(wanted_from(rest))), "undo": lambda: locked(lambda: undo(wanted_from(rest))), "gate": gate, "test": test, "seen": lambda: seen(int(rest[0]))})
    try:
        if word not in actions:
            raise Impossible("Unknown word. Say setup, check, repair, stop, allow or undo.")
        answer = actions[word]()
        return 1 if answer.get("closed") is False else 0, answer
    except (Refuse, Impossible, Questions) as e:
        return 1, e.answer
    except Exception as e:  # whatever went wrong: not closed
        if isinstance(e, OSError) and e.errno == errno.ELOOP:
            return 1, {"closed": False, "notPossible": "A folder on the way to the project became a link while T3 looked at it: %s. Put the real folder back." % e.filename}
        line = e.__traceback__
        while line.tb_next:
            line = line.tb_next
        return 2, {"closed": False, "error": "%s: %s (%d)" % (type(e).__name__, e, line.tb_lineno)}


def plain(answer):
    """The same answer for a person at a terminal."""
    out = []
    if answer.get("questions"):
        q = answer["questions"]
        out += ["Nothing was changed yet."] + ["A link in the project leads out of it: %s -> %s\n  Protect that folder as well (linkedFolders), or say that it may stay open (leftOpen)." % (l["link"], l["target"]) for l in q.get("links", ())]
        if q.get("freeTimeFiles"):
            out.append("Free time has %d files or folders in %s. Undo deletes them. Save what you need, then add --delete-free-time-files." % (q["freeTimeFiles"]["count"], q["freeTimeFiles"]["folder"]))
        out += ["The protected folder %s is not there: its old rights cannot be put back." % p for p in q.get("missingFolders", ())]
    elif answer.get("closed") is False:
        reason = answer.get("reason")
        said = SENTENCES[reason["key"]].format(**reason.get("blanks", {})) if reason else answer.get("notPossible") or answer.get("error") or answer.get("detail")
        out += ["Not protected on this machine.", said, "No agents start on this project here."] + (["(%s)" % answer["detail"]] if reason and answer.get("detail") else [])
    else:
        seen = answer.get("check", answer)
        out.append("Free time is stopped." if seen.get("stopped") else "Closed to Free time, tested just now." if seen.get("closed") else "Everything was taken back.")
        out += [TOLD[t["key"]] + " (%s)" % t["detail"] for t in seen.get("told", ())]
    return "\n".join(out)


def main():
    word, rest = (sys.argv + [""])[1], sys.argv[2:]
    if os.geteuid():
        raise SystemExit("This needs the administrator: sudo python3 -I %s %s" % (sys.argv[0], word))
    keep = {k: os.environ[k] for k in ("SUDO_UID", "PKEXEC_UID") if k in os.environ}
    os.environ.clear(); os.environ.update(keep, PATH="/usr/sbin:/usr/bin:/sbin:/bin", LC_ALL="C")
    os.umask(0o022)
    most = resource.getrlimit(resource.RLIMIT_NOFILE)[1]; resource.setrlimit(resource.RLIMIT_NOFILE, (most, most))
    if word in ("serve", "watch"):
        return {"serve": serve, "watch": watch}[word]()
    began = time.monotonic()
    code, answer = answer_to(word, rest)
    answer["ms"] = int((time.monotonic() - began) * 1000)
    print(plain(answer) if sys.stdout.isatty() else json.dumps(answer)); sys.exit(code)


if __name__ == "__main__":
    main()
