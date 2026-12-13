#!/usr/bin/env python3
"""Fork only: warm caches ("seeds") for a desk pool's jobs (.github/fork-fleet.md, "Seeds").

A project lists the caches its desk pool's jobs may start from in the pool's `seeds` (fork-fleet.json): a name, how
often a desktop takes a new one (every_hours), the age at which it is dropped (max_age_hours, from when it was made)
and its largest size (max_mb). On the always-on host something of the project's own (a timer, a job) makes each one:
a tar of a folder's contents at FILES/POOL/NAME.tar (a folder per pool: pools never share a file), written to a temp
file and renamed. Nothing here makes one. The desktop pulls them with the desk link's key, in an ssh session of its
own beside the agent's:

  ssh ... seeds      the forced command (fork-fleet-desk.py serve POOL, the desk-link user) sees it in
                     SSH_ORIGINAL_COMMAND and prints the pool's list (one JSON object; `bytes` and `made` of each
                     seed the host offers now, `why` for one it does not)
  ssh ... seed NAME  streams FILES/POOL/NAME.tar: only a name of that list, never a path the desktop names. The last
                     stderr line is the trailer `seed NAME BYTES SHA256 MADE` (MADE: the file's mtime, epoch seconds)
  python3 -I fork-fleet-desk-seed.py [--config FILE] run
                     the desktop, as root, hourly (t3code-fleet-seed.timer), with the agent's settings (FILE, default
                     its CONF). Only names its own installed fleet config lists for its POOL, held to its own
                     every_hours and max_age_hours and the smaller of its own and the host's max_mb. Each new seed is
                     unpacked with tarfile's data filter into a folder of its own (what it would make on disk held
                     to max_mb, ENTRY bytes counted for each member and folder; no member over DEPTH folders deep or
                     a name over NAME_MOST bytes; memory held too: see Info and unpack), checked against the
                     trailer (bytes and MADE the list's too), walked (a link out of it is refused; all made
                     readable), flushed, and swapped in by rename: SEEDS/NAME is a link to
                     .v/NAME.STAMP/data, root's (folders 0755, files no one else may write), unpacked in .new
                     (one folder: a rename never crosses a mount of the unit's sandbox). Jobs see SEEDS read-only
                     (the launcher's ALLOW_PATHS): a job uses /var/lib/fork-fleet/seeds/NAME when it is there and runs
                     cold when it is not.

Each run (one at a time: a lock) meets this state:
  the same seed on the host (bytes and MADE)   nothing is fetched
  a new one under every_hours after the last   nothing yet
  a torn copy (the stream cut or past FETCH_WAIT, a trailer that does not match it or the list, more than max_mb,
  a tar member that would leave its folder, is a device, too deep or too long, has a size below 0 (or one that is
  not a file has a size), a link whose path is already there or that cannot be made, a bad header anywhere (only a
  block of zeros ends the tar) or anything but zeros after the tar's end, a credential file (SECRET_*: refused
  before it is written), or any other error)
                                               the copy is removed, the old seed stays, the other seeds go on, old
                                               versions are still pruned; tried again after about 1, 2, 4, 8, 16, then
                                               24 hours (TornLog; the hourly timer's RandomizedDelaySec and a 5 min
                                               margin make each wait up to an hour longer); another copy on the host
                                               skips the wait once per back-off step (the try still counts, so a
                                               host that remakes it hourly still backs off: the next wait doubles,
                                               but runs from the last try that waited, not from the early try, so
                                               it ends at most one step later, never past 24 h after that try), so a
                                               fix made right after another new copy waits for that doubled wait
                                               (up to 24 h);
                                               torn on every try for over TORN_DAY: exit 1
  .torn.json cannot be written (a full disk)   the run goes on, counts its tries in memory, and exits 1
  a fetch that kills the run (MemoryMax, TimeoutStartSec)
                                               counted as torn before it began; the next run prunes first
  the run's RUN_WAIT used                      the seeds left are tried next hour
  no seed (never fetched, the host down)       jobs run cold
  no list (the host down, an older kit that answers with a session or not JSON, exit 1 of a half-done install)
                                               nothing fetched, exit 0; each seed stays until its age drops it; the
                                               torn record (.torn.json) is left as it is (a host down for good shows
                                               in check only as seeds that age out)
  its own fleet config broken or without POOL  nothing fetched, exit 2; a seed older than its label's maxAgeHours
                                               (its own max_age_hours when it was fetched) is still dropped
  older than max_age_hours, made over SKEW in the future (the clocks disagree), or no longer in the pool's list
                                               the link is removed: jobs run cold
  a label that is missing or unreadable        the link is removed and the seed fetched again in the same run
  a run that stopped half-way                  SEEDS/.new is emptied by the next run (folder by folder, a tree of
                                               any depth); a link is the old one or the new
  a replaced version                           kept KEEP_OLD after it was replaced, for a job still reading it (a job
                                               runs at most the launcher's MAX_SECONDS, 130 min by default), then removed
                                               by the next hourly prune: it lives up to about 25 h

The forced command sends every command that starts with `seed` here. The host side exits 2 for any other command,
3 while another stream for the pool runs, 4 when the file may not be sent (missing, a link, in a folder or a file
others may write, above max_mb, older than max_age_hours or dated in the future, or changed while it was sent: made
in place, not by rename; a file replaced by rename while it is sent is fine, the old one is sent whole), 1 when the
desktop takes less than WRITE bytes in STALL seconds or the whole file not by its deadline (GRACE seconds plus
MIN_RATE bytes a second), or the file cannot be read again after it was sent: the pool's lock is then let go.
Standard library only.
"""
import argparse, fcntl, hashlib, importlib.util, io, json, math, os, re, signal, stat, subprocess, sys
import tarfile, threading, time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FILES = '/var/lib/fork-fleet/seed-files'   # the always-on host's: POOL/NAME.tar, made by the project
SEEDS = '/var/lib/fork-fleet/seeds'        # the desktop's: what jobs see
CONFIG = os.path.join(HERE, 'fork-fleet.json')
NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,39}')
LINK = re.compile(r'\.v/((?P<name>[a-z0-9][a-z0-9_-]{0,39})\.[0-9]{1,20})/data')
LIST_WAIT, FETCH_WAIT = 30, 30 * 60   # seconds for the list, and for one seed's whole stream
RUN_WAIT = 2 * 3600   # seconds a run may spend fetching, all seeds together (the unit's TimeoutStartSec is 3 h)
TORN_DAY = 24 * 3600  # a seed torn on every try for this long makes the run exit 1 (the unit's result: `check` FAIL)
LIST_MOST, ERR_KEEP, MEMBERS = 1 << 20, 4096, 200_000   # the list's bytes, ssh's stderr kept, a seed's tar members
KEEP_OLD, SKEW = 24 * 3600, 3600       # SKEW: how far the host's clock may be ahead of the desktop's
PIECE, WRITE, STALL, AHEAD = 1 << 20, 64 << 10, 120, 300   # AHEAD: seconds a file's date may be ahead of now
GRACE, MIN_RATE = 600, 256 << 10   # a stream's deadline: GRACE seconds plus one second per MIN_RATE bytes
DEPTH, NAME_MOST, ENTRY = 64, 1024, 4096   # a member's most folders deep and name bytes; the disk an entry costs
HEADER_MOST, FOLDER_NAMES = 1 << 20, 16 << 20   # extended header bytes (see Info); folder name bytes kept
ITEM = {'everyHours': 'every_hours', 'maxAgeHours': 'max_age_hours', 'maxMb': 'max_mb'}
# Credential files a seed never holds (every job of the pool reads it, and settle makes a 0600 file readable by all):
# these names anywhere, anything in these folders anywhere, these paths at any depth, and these names at the top
# only (where a cache home such as ~/.gradle or ~/.m2 keeps them; deeper, a package's own copy holds no secret).
SECRET_NAMES = frozenset({'.netrc', '_netrc', '.git-credentials', '.pgpass', '.pypirc', 'settings-security.xml',
                          'id_rsa', 'id_dsa', 'id_ecdsa', 'id_ed25519', 'id_ecdsa_sk', 'id_ed25519_sk'})
SECRET_FOLDERS = frozenset({'.ssh', '.gnupg'})
SECRET_PATHS = tuple(tuple(x.split('/')) for x in (
    '.aws/credentials', '.docker/config.json', '.cargo/credentials', '.cargo/credentials.toml', '.kube/config',
    'gh/hosts.yml'))
SECRET_TOP = frozenset({'gradle.properties', '.npmrc', '.yarnrc.yml', 'settings.xml'})


class Refused(Exception):
    def __init__(self, msg, code):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- the always-on host (serve's forced command)

def pool_seeds(pool, config):
    try:
        cfg = module('fork_fleet', 'fork-fleet.py').load(config)
    except (OSError, ValueError) as e:
        raise Refused(f'the fleet config: {e}', 2) from None
    for p in cfg['pools']:
        if p['name'] == pool:
            return {s['name']: s for s in p.get('seeds', [])}
    raise Refused(f'pool {pool} is not in {config}', 2)


def offered(seed, folder, now):
    """An open fd and the stat of FOLDER/NAME.tar (FOLDER: FILES/POOL); Refused (4) when it may not be sent."""
    path = os.path.join(folder, seed['name'] + '.tar')
    try:
        for d in (os.path.dirname(folder), folder):
            st = os.lstat(d)
            if not stat.S_ISDIR(st.st_mode) or st.st_mode & 0o022:
                raise Refused(f'{d} must be a folder (not a link) that only its owner may write', 4)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as e:
        raise Refused(f'{path}: {"not made yet" if isinstance(e, FileNotFoundError) else e.strerror}', 4) from None
    st = os.fstat(fd)
    hours = seed['max_age_hours']
    why = ('not a plain file' if not stat.S_ISREG(st.st_mode) else 'others may write it' if st.st_mode & 0o022
           else f'above max_mb ({seed["max_mb"]})' if st.st_size > seed['max_mb'] << 20
           else f'older than max_age_hours ({hours})' if now - st.st_mtime > hours * 3600
           else 'dated in the future' if st.st_mtime > now + AHEAD else None)
    if why:
        os.close(fd)
        raise Refused(f'{path}: {why}', 4)
    return fd, st


def offer(pool, command, lock_dir, out=1, err=sys.stderr, config=CONFIG, files=FILES, now=time.time):
    try:
        if os.geteuid() == 0:
            raise Refused('serve never runs as root', 2)
        word, _, name = command.partition(' ')
        seeds, folder = pool_seeds(pool, config), os.path.join(files, pool)
        if command == 'seeds':
            got = []
            for s in seeds.values():
                item = {'name': s['name'], **{k: s[v] for k, v in ITEM.items()}}
                try:
                    fd, st = offered(s, folder, now())
                    os.close(fd)
                    item.update(bytes=st.st_size, made=int(st.st_mtime))
                except Refused as e:
                    item['why'] = str(e)
                got.append(item)
            os.write(out, (json.dumps({'v': 1, 'seeds': got}) + '\n').encode())
            return 0
        if word != 'seed' or name not in seeds:
            raise Refused(f'refused: {command[:60]!r} (only `seeds`, or `seed NAME` of pool {pool}\'s seeds)', 2)
        lock_path = os.path.join(lock_dir, f'{pool}.seed.lock')
        try:
            lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as e:
            raise Refused(f'{lock_path}: {e.strerror} (a leftover of another user? remove it)', 1) from None
        try:
            if os.fstat(lock).st_uid != os.geteuid():
                raise Refused(f'{lock_path} belongs to uid {os.fstat(lock).st_uid}, not this user: remove it', 1)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Refused(f'another seed stream for pool {pool} runs', 3) from None
            fd, st = offered(seeds[name], folder, now())
            try:
                sha, sent = send(fd, out, st.st_size)
                after = os.fstat(fd)
                # Timestamps tick coarsely: a same-size rewrite in the tick of the last change (its mtime put back)
                # moves none of them, so the bytes are read again. A rename over NAME.tar leaves them as they were.
                try:
                    same = (sent == st.st_size and (after.st_size, after.st_mtime_ns) == (st.st_size, st.st_mtime_ns)
                            and summed(fd, sent) == sha)
                except OSError as e:   # a disk error, say: no trailer, so the desktop counts the stream as torn
                    raise Refused(f'{name}: it could not be read again after it was sent ({e.strerror})', 1) from None
            finally:
                os.close(fd)
        finally:
            os.close(lock)
        if not same:
            raise Refused(f'{name}: it changed while it was sent (made in place, not by rename?)', 4)
        print(f'seed {name} {sent} {sha} {int(st.st_mtime)}', file=err, flush=True)
        return 0
    except Refused as e:
        print(f'fork-fleet-desk seed: {e}', file=err, flush=True)
        return e.code


def summed(fd, size):
    """The sha256 of FD's first SIZE bytes as they are now."""
    sha, at = hashlib.sha256(), 0
    while at < size and (data := os.pread(fd, min(PIECE, size - at), at)):
        sha.update(data)
        at += len(data)
    return sha.hexdigest()


class Stalled(Exception):
    pass


def stalled(*_):
    raise Stalled


def send(fd, out, size, stall=None):
    """Sends at most SIZE bytes of FD (the size that was checked: a file that grows is cut there, and then fails the
    changed-file check) to OUT; Refused (1) when OUT takes less than WRITE bytes in STALL seconds, or not all of it
    within GRACE seconds plus SIZE / MIN_RATE."""
    stall = STALL if stall is None else stall
    sha, sent = hashlib.sha256(), 0
    deadline = time.monotonic() + GRACE + size / MIN_RATE
    wrote = 0
    old = signal.signal(signal.SIGALRM, stalled)
    try:
        try:
            while sent < size and (data := os.read(fd, min(PIECE, size - sent))):
                sha.update(data)
                sent += len(data)
                view = memoryview(data)
                while view:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise Stalled
                    signal.alarm(max(1, min(stall, math.ceil(left))))   # each piece that moves starts the wait again
                    n = os.write(out, view[:WRITE])
                    wrote += n
                    view = view[n:]
        finally:
            signal.alarm(0)   # an alarm already on its way still arrives here, inside the `except Stalled` below
    except Stalled:
        if wrote == sent and not (sent < size and os.fstat(fd).st_size > sent):
            pass   # the last alarm came after the last write: everything read was sent
        elif time.monotonic() >= deadline:
            raise Refused(f'the desktop did not take {size} bytes within {GRACE + size / MIN_RATE:.0f} seconds '
                          f'(at least {MIN_RATE >> 10} KiB a second): stopped', 1) from None
        else:
            raise Refused(f'the desktop took less than {WRITE >> 10} KiB in {stall} seconds: stopped', 1) from None
    finally:
        signal.signal(signal.SIGALRM, old)
    return sha.hexdigest(), sent


# ---------------------------------------------------------------- the desktop

class Torn(Exception):
    pass


class Summed:
    """The ssh stream as tarfile reads it: counted, hashed, cut past `most` bytes."""

    def __init__(self, raw, most):
        self.raw, self.most, self.size, self.sha = raw, most, 0, hashlib.sha256()

    def read(self, n=PIECE):
        data = self.raw.read(n if n is not None and n >= 0 else PIECE)
        self.size += len(data)
        if self.size > self.most:
            raise Torn(f'more than {self.most >> 20} MB (max_mb)')
        self.sha.update(data)
        return data


def ssh(agent, conf, *words):
    return agent.ssh_argv(conf)[:-2] + list(words)   # the agent's ssh, another command than `serve POOL`


class Tail(threading.Thread):
    """Reads a pipe to its end and keeps only its last ERR_KEEP bytes (ssh's stderr: the host may write without
    end; the trailer is its last line)."""

    def __init__(self, f):
        super().__init__(daemon=True)
        self.f, self.data = f, b''
        self.start()

    def run(self):
        while chunk := os.read(self.f.fileno(), 65536):
            self.data = (self.data + chunk)[-ERR_KEEP:]

    def close(self):
        """The pipe closed once its reader is done (a child that keeps it open past 5 s keeps it, and the thread)."""
        self.join(5)
        if not self.is_alive():
            self.f.close()

    def text(self):
        self.join(5)
        return ' '.join(self.data.decode('utf-8', 'replace').split())[-300:] or 'nothing on stderr'


def listing(agent, conf):
    """{name: item} of the host's list (at most LIST_MOST bytes); Torn when it cannot be had or is not well formed."""
    try:
        p = subprocess.Popen(ssh(agent, conf, 'seeds'), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=agent.ENV, start_new_session=True)
    except OSError as e:
        raise Torn(f'no ssh: {e}') from None
    late = threading.Event()
    timer = threading.Timer(LIST_WAIT, lambda: (late.set(), p.kill()))
    timer.start()
    out = b''
    err = Tail(p.stderr)
    try:
        while len(out) <= LIST_MOST and (chunk := os.read(p.stdout.fileno(), 65536)):
            out += chunk
    finally:
        timer.cancel()
        p.kill()
        code = p.wait()
        p.stdout.close()
        err.close()
    if late.is_set():
        raise Torn(f'no list in {LIST_WAIT} s')
    if len(out) > LIST_MOST:
        raise Torn(f'the host\'s list is above {LIST_MOST} bytes')
    if code:
        raise Torn(f'no list (exit {code}): {err.text()}')
    try:
        got = json.loads(out, parse_constant=no_constant)
        assert isinstance(got, dict) and got.get('v') == 1 and isinstance(got.get('seeds'), list)
        out = {}
        for s in got['seeds']:
            assert isinstance(s, dict) and isinstance(s.get('name'), str) and NAME.fullmatch(s['name'])
            assert all(whole(s.get(k)) and s[k] > 0 for k in ITEM) and ('made' not in s or whole(s.get('bytes'))
                                                                       and whole(s['made']))
            out[s['name']] = s
        return out
    except (ValueError, AssertionError, RecursionError):   # RecursionError: a list nested deeper than json can go
        raise Torn('the host\'s list is not well formed') from None


def no_constant(name):
    raise ValueError(f'{name} is not JSON')


def whole(x):
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


EXTENDED = (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.SOLARIS_XHDTYPE, tarfile.GNUTYPE_LONGNAME,
            tarfile.GNUTYPE_LONGLINK)


PRIVATE = ('_proc_member', '_proc_sparse', '_proc_gnusparse_00', '_proc_gnusparse_01', '_proc_gnusparse_10',
           '_find_link_target')   # the private tarfile parts Info's and Tar's limits rely on: without one, no fetch
SPARSE = {'0.0': {'GNU.sparse.size': '0', 'GNU.sparse.offset': '0', 'GNU.sparse.numbytes': '0'},
          '0.1': {'GNU.sparse.map': '0,0'}, '1.0': {'GNU.sparse.major': '1', 'GNU.sparse.minor': '0'}}   # pax forms


class Info(tarfile.TarInfo):
    """A tar header read with limits tarfile has not: it reads an extended header (pax, or a GNU long name) into
    memory whole and its parsed form takes many times its size, and a sparse member's map can grow without end. So the
    extended headers before one member may hold at most HEADER_MOST bytes together, the global pax headers of the
    whole tar too, and a sparse member is refused (make a seed without --sparse). Torn before tarfile reads one.
    Only a block of zeros ends the tar: tarfile ends it quietly at any other bad header after the first (a pax size
    below 0, a bad checksum), and a short seed would be swapped in (fromtarfile)."""

    @classmethod
    def fromtarfile(cls, tarfile_):
        try:
            return super().fromtarfile(tarfile_)
        except tarfile.EOFHeaderError:   # a block of zeros: the tar's end
            raise
        except tarfile.HeaderError as e:   # tarfile.next() would end the tar here
            raise Torn(f'a bad tar header at byte {tarfile_.offset} ({e}), not the tar\'s end') from None

    def _proc_member(self, tarfile_):
        if self.size < 0:   # tarfile refuses it only from the CVE-2025-8194 fix on; here it would lower `used`
            raise Torn(f'{self.name[:80]!r} has a size below 0')
        used = tarfile_.__dict__.setdefault('fork_headers', [0, 0])   # [before this member, global in all]
        if self.type in EXTENDED:
            used[0] += self.size
            used[1] += self.size if self.type == tarfile.XGLTYPE else 0
            if max(used) > HEADER_MOST:
                raise Torn(f'the tar\'s extended (pax or long-name) headers hold more than {HEADER_MOST >> 20} MB')
        else:
            used[0] = 0
        if self.type == tarfile.GNUTYPE_SPARSE:
            self.sparse_refused()
        return super()._proc_member(tarfile_)

    def sparse_refused(self, member=None, *_):
        raise Torn(f'{(member or self).name[:80]!r} is a sparse member (make the seed without --sparse)')



for _k in dir(tarfile.TarInfo):   # the pax sparse forms: 00, 01, 10 and any a later tarfile adds by that name
    if _k.startswith('_proc_gnusparse_'):
        setattr(Info, _k, Info.sparse_refused)


class Tar(tarfile.TarFile):
    """A link that cannot be made (its path is there, or os.link fails) is never copied from its target: tarfile
    would read the whole rest of the stream into memory to find it (_find_link_target), past every limit here."""

    def _find_link_target(self, tarinfo):
        raise Torn(f'{tarinfo.name[:80]!r} is a link that cannot be made here (its target is not copied instead)')


def probe(form):
    """The small tar sparse_read reads for FORM: a pax sparse form (SPARSE), an old-GNU sparse member ('old GNU', its
    refusal is in Info._proc_member) or an extended header over HEADER_MOST ('headers': only its header, as Info
    refuses it before its data is read)."""
    info = tarfile.TarInfo('s')
    if form == 'headers':
        info.type, info.size = tarfile.XHDTYPE, HEADER_MOST + 1
        return info.tobuf(tarfile.USTAR_FORMAT, 'utf-8', 'surrogateescape')
    info.size = 512
    if form == 'old GNU':
        info.type, fmt = tarfile.GNUTYPE_SPARSE, tarfile.GNU_FORMAT
    else:
        info.pax_headers, fmt = SPARSE[form], tarfile.PAX_FORMAT
    return info.tobuf(fmt, 'utf-8', 'surrogateescape') + b'0\n'.ljust(512, b'\0') + bytes(1024)   # 1.0: its map


PROBES = {**{form: 'is a sparse member' for form in SPARSE}, 'old GNU': 'is a sparse member',
          'headers': 'headers hold more than'}   # each probe's form: the refusal it must be torn by


def sparse_read():
    """The probes (PROBES) this Python's tarfile reads past Info's limits: none while tarfile still calls the
    handlers and the _proc_member Info refuses them in (PRIVATE proves only that they are there). Each probe must be
    torn by its own refusal; anything else is named (alone: read as a sparse member; with why: read whole, torn by
    another limit, another error, or the probe could not even be made), as it is not proven refused."""
    read = []
    for form, refusal in PROBES.items():
        try:
            with Tar.open(fileobj=io.BytesIO(probe(form)), mode='r|', tarinfo=Info) as t:
                got = list(iter(t.next, None))
            read.append(form if any(m.sparse is not None for m in got) else f'{form}: read whole')
        except Torn as e:
            if refusal not in str(e):   # torn, but not by the refusal this form proves
                read.append(f'{form}: {str(e)[:80]}')
        except Exception as e:   # tarfile's own error, or one this code did not foresee: not known to be refused
            read.append(f'{form}: {e.__class__.__name__}: {str(e)[:80]}')
    return read


def unpack(t, data, most):
    """The members of the open stream T (a Tar) into DATA, one at a time: tarfile keeps every member it has read
    in `members` (and extractall each folder besides), so they are let go as they are made; only `guarded`'s count
    of folders stays. A link's path must not be there yet (tarfile would unlink a file, fail on a folder) and a hard
    link must name a file already unpacked (otherwise tarfile would look for it in the rest of the stream)."""
    check = guarded(most)

    def linked(member, path):
        got = check(member, path)
        if got is not None and (got.islnk() or got.issym()) and os.path.lexists(
                os.path.join(path, got.name.rstrip('/'))):   # 'a/' names the path 'a' too
            raise Torn(f'{got.name[:80]!r} is a link to {got.linkname[:80]!r} where a member is already there')
        if got is not None and got.islnk():
            try:
                plain = stat.S_ISREG(os.lstat(os.path.join(path, got.linkname)).st_mode)
            except OSError:
                plain = False
            if not plain:
                raise Torn(f'{got.name[:80]!r} is a hard link to {got.linkname[:80]!r}, not a file unpacked before it')
        return got
    while (member := t.next()) is not None:
        t.members.clear()
        t.extract(member, data, set_attrs=not member.isdir(), filter=linked)   # data_filter keeps no folder mode


def guarded(most):
    """tarfile's data filter, and a limit on what the tar would make on disk: each member's size (a sparse member is
    small in the stream, not on disk) plus ENTRY bytes for it and for each folder it makes, together at most MOST
    bytes (a stream of empty files or deep paths is small but would fill the disk with entries); at most MEMBERS
    members and MEMBERS folders (each is kept in memory); no member more than DEPTH folders deep (unpacking and
    removing a tree goes folder by folder) or with a name or link target over NAME_MOST bytes; the folder names
    kept to count them at most FOLDER_NAMES bytes."""
    seen, folders = [0, 0, 0], {}   # folders: {(its parent's number, its name): its number}, a name kept once

    def check(member, path):
        if member.size < 0 or (member.size and not member.isreg()):   # a size below 0 would lower the count
            raise Torn(f'{member.name[:80]!r} has the size {member.size} (a member that is not a file has 0)')
        parts = [x for x in member.name.split('/') if x not in ('', '.')]
        if len(parts) > DEPTH:
            raise Torn(f'{"/".join(parts[:3])}/... is more than {DEPTH} folders deep')
        for text in (member.name, member.linkname or ''):
            if len(text.encode('utf-8', 'surrogateescape')) > NAME_MOST:
                raise Torn(f'a member\'s name or link target is over {NAME_MOST} bytes: {text[:80]!r}...')
        if secret(parts):
            raise Torn(f'{member.name[:80]!r} is a credential file: never put a secret in a seed, every job of the '
                       f'pool reads it (make the tar without it)')
        new = up = 0
        for i, part in enumerate(parts if member.isdir() else parts[:-1], 1):   # the folders it makes
            if (up, part) not in folders:
                folders[up, part] = len(folders) + 1
                seen[2] += len(part)
                new += i < len(parts)                      # a folder member pays ENTRY once, as a member
            up = folders[up, part]
        seen[0] += 1
        seen[1] += member.size + ENTRY * (1 + new)
        if seen[0] > MEMBERS or len(folders) > MEMBERS or seen[1] > most or seen[2] > FOLDER_NAMES:
            raise Torn(f'the tar holds more than {MEMBERS} members or folders, folder names over '
                       f'{FOLDER_NAMES >> 20} MB, or more than {most >> 20} MB (max_mb; {ENTRY} bytes counted for '
                       f'each member and folder)')
        return tarfile.data_filter(member, path)
    return check


def secret(parts):
    """Whether a member at PARTS (its path's folders and name, no empty or '.' part) is a credential file a seed
    never holds (SECRET_*); case does not matter (a copy from a Windows home may say `_NETRC`)."""
    low = [x.lower() for x in parts]
    return bool(low) and (low[-1] in SECRET_NAMES or not SECRET_FOLDERS.isdisjoint(low)
                          or any(tuple(low[i:i + len(p)]) == p for p in SECRET_PATHS for i in range(len(low)))
                          or (len(low) == 1 and low[0] in SECRET_TOP))


def settle(data):
    """After unpacking: every entry a folder, a plain file or a link that stays inside DATA (a check of its own,
    besides the data filter, which some Python releases let links slip past); folders and files readable by all
    (jobs run as other users; a cache may hold 0600 files), writable by root only. Torn otherwise."""
    top = os.path.realpath(data)

    def unlisted(e):   # a folder os.walk cannot list (a path past PATH_MAX, say) would go unchecked
        raise Torn(f'{os.path.relpath(e.filename or data, data)[:80]} cannot be listed: {e.strerror}')
    for d, dirs, names in os.walk(data, onerror=unlisted):
        for n in dirs + names:
            path = os.path.join(d, n)
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                if os.path.commonpath([top, os.path.realpath(path)]) != top:
                    raise Torn(f'{os.path.relpath(path, data)} is a link that leads out of the seed')
            elif stat.S_ISDIR(st.st_mode):
                os.chmod(path, (st.st_mode & 0o755) | 0o555)
            elif stat.S_ISREG(st.st_mode):
                os.chmod(path, (st.st_mode & 0o755) | 0o444)
            else:
                raise Torn(f'{os.path.relpath(path, data)} is not a folder, a file or a link')


def fetch(agent, conf, item, root, now, wait=FETCH_WAIT):
    """The seed `item` (its maxMb: the smaller of the host's and the desktop's own) into a new version, swapped in;
    its label. The stream is cut after WAIT seconds. Torn (or OSError, TarError) leaves the old one."""
    name, stamp, most = item['name'], time.time_ns(), item['maxMb'] << 20
    new = os.path.join(root + '/.new', f'{name}.{stamp}')
    os.mkdir(new, 0o755)
    os.mkdir(os.path.join(new, 'data'), 0o755)
    p = subprocess.Popen(ssh(agent, conf, 'seed', name), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=agent.ENV, start_new_session=True)
    timer = threading.Timer(wait, p.kill)
    timer.start()
    err = Tail(p.stderr)
    try:
        got = Summed(p.stdout, most)
        with Tar.open(fileobj=got, mode='r|', tarinfo=Info) as t:
            unpack(t, os.path.join(new, 'data'), most)
            while rest := t.fileobj.read(PIECE):   # the end blocks and padding (in the trailer's size and sha256),
                if rest.strip(b'\0'):              # read through tarfile's buffer: zeros only
                    raise Torn(f'bytes after the tar\'s end (at byte {t.offset}): not a whole tar')
        code = p.wait(timeout=30)
    finally:
        timer.cancel()
        p.kill()
        p.wait()
        p.stdout.close()
        err.close()
    last = (err.data.decode('utf-8', 'replace').strip().splitlines() or [''])[-1].split()
    if code or len(last) != 5 or last[:4] != ['seed', name, str(got.size), got.sha.hexdigest()] or \
            not re.fullmatch(r'[0-9]{1,20}', last[4]):
        raise Torn(f'exit {code}, {got.size} bytes, the trailer does not match: {err.text()}')
    if (got.size, int(last[4])) != (item['bytes'], item['made']):   # MADE decides the age drop and every_hours
        raise Torn(f'the trailer does not match the list ({got.size} bytes made {last[4]}, the list said '
                   f'{item["bytes"]} made {item["made"]}): the host made a new one since')
    settle(os.path.join(new, 'data'))
    label = {'v': 1, 'name': name, 'bytes': got.size, 'sha256': got.sha.hexdigest(), 'made': int(last[4]),
             'fetched': int(now()), 'maxAgeHours': item['maxAgeHours']}
    with open(os.path.join(new, 'label.json'), 'x', encoding='utf-8') as f:
        json.dump(label, f)
    os.sync()                                # the new version is on disk before any link names it
    version = os.path.join(root, '.v', os.path.basename(new))
    os.rename(new, version)
    link = os.path.join(root, f'.{name}.link')
    remove(link)
    os.symlink(f'.v/{name}.{stamp}/data', link)
    old = current(root, name)[0]
    if old:
        os.utime(old, (now(), now()))        # replaced now: kept KEEP_OLD for a job still reading it
    os.replace(link, os.path.join(root, name))
    return label


def current(root, name):
    """(version folder or None, label or None) of the link SEEDS/NAME."""
    try:
        m = LINK.fullmatch(os.readlink(os.path.join(root, name)))
    except OSError:
        return None, None
    if not m or m['name'] != name:
        return None, None
    version = os.path.join(root, '.v', m[1])
    try:
        with open(os.path.join(version, 'label.json'), encoding='utf-8') as f:
            label = json.load(f)
        ok = isinstance(label, dict) and label.get('name') == name and all(
            whole(label.get(k)) for k in ('bytes', 'made', 'fetched', 'maxAgeHours'))
    except (OSError, ValueError):
        ok = False
    return version, label if ok else None


def remove(path):
    """PATH, and when it is a folder all it holds, folder by folder without recursion: a tree of any depth (one an
    older release unpacked, before DEPTH) never stops a run with RecursionError. Links are removed, never followed."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(path)
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    below, fd = [], os.open(path, flags)
    try:
        while True:
            sub = None
            with os.scandir(fd) as entries:
                for e in entries:
                    if e.is_dir(follow_symlinks=False):
                        sub = e.name
                        break
                    os.unlink(e.name, dir_fd=fd)
            if sub is not None:                   # down into it; back up once it is empty
                child = os.open(sub, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                below.append(sub)
            elif below:
                up = os.open('..', flags, dir_fd=fd)
                os.close(fd)
                fd = up
                os.rmdir(below.pop(), dir_fd=fd)
            else:
                break
    finally:
        os.close(fd)
    os.rmdir(path)


def drop(root, name, version, now):
    if version and os.path.isdir(version):
        os.utime(version, (now(), now()))    # first: a run that stops here leaves it linked, never pruned early
    remove(os.path.join(root, name))


def own_seeds(conf, config):
    """{name: seed} of this desktop's pool in its own installed fleet config: the only names it takes, and the
    every_hours, max_age_hours and max_mb it holds them to (the host's list never raises them)."""
    try:
        return pool_seeds(conf['POOL'], config)
    except Refused as e:
        raise Torn(f'its own {e}') from None
    except Exception as e:   # a config the fleet's own loader trips on
        raise Torn(f'its own fleet config: {e.__class__.__name__}: {e}') from None


def run(agent, conf, root=SEEDS, now=time.time, say=print, config=CONFIG):
    """One run (the module's docstring). A seed that fails in any way, a deep tree included, is said and the run
    goes on with the next; old versions are pruned in every run. When it may fetch nothing (no data filter or no
    private tarfile part in PRIVATE, a probe of sparse_read not torn by its own refusal, its own fleet config broken or
    without its pool) it still drops each seed past its age, by its label's max_age_hours, and then says why
    (agent.Bad: exit 2, the unit's last result shows it)."""
    cannot, own = None, None
    if not hasattr(tarfile, 'data_filter'):   # releases with known filter bypasses pass this: settle() checks again
        cannot = 'this Python has no tarfile data filter (3.12, or 3.8.17 and later)'
    elif gone := [k for k in PRIVATE if not callable(getattr(tarfile.TarFile if k == '_find_link_target'
                                                             else tarfile.TarInfo, k, None))]:
        cannot = f'this Python\'s tarfile has no {", ".join(gone)} (the limits of Info and Tar need them)'
    elif read := sparse_read():
        cannot = (f'this Python\'s tarfile is not proven to refuse sparse members and long headers '
                  f'({"; ".join(read)})')
    try:
        own = own_seeds(conf, config)
    except Torn as e:
        cannot = cannot or str(e)
    os.umask(0o022)
    for d in (root, root + '/.new', root + '/.v'):   # root: made by the unit (StateDirectory) or here
        os.makedirs(d, 0o755, exist_ok=True)
    with open(os.path.join(root + '/.new', '.lock'), 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            say('another seed run is running')
            return 1
        try:
            clean(root, say)
            for e in os.listdir(root):   # a link made but not yet swapped in
                if e.startswith('.') and e.endswith('.link'):
                    each(say, f'seed link {e}', remove, os.path.join(root, e))
            prune(root, now, say)   # first too: a run killed later (its memory or time limit) skips the finally
            for name in sorted(n for n in os.listdir(root) if NAME.fullmatch(n)):
                each(say, f'seed {name}', age_out, root, name, own, now, say)
            if cannot:
                raise agent.Bad(f'{cannot}: no seeds fetched (each seed here stays until its age drops it)')
            try:
                host = listing(agent, conf)
                items = {n: {**host[n], 'everyHours': s['every_hours'], 'maxAgeHours': s['max_age_hours'],
                             'maxMb': min(host[n]['maxMb'], s['max_mb'])} for n, s in own.items() if n in host}
            except Torn as e:   # the host down, or a host on an older kit (no list, or not one this reads)
                say(f'seeds: {e}: each seed stays until its age drops it')
                return 0        # the torn record stays as it is: no list says nothing about a seed
            torn, end = TornLog(root, now), time.monotonic() + RUN_WAIT
            torn.keep(items)
            for name, item in sorted(items.items()):
                if not each(say, f'seed {name}', take, agent, conf, item, root, now, say, torn, end):
                    clean(root, say)
            torn.save()
            if torn.unsaved:
                say(f'seeds: .torn.json cannot be written ({torn.unsaved}; a full disk?): exit 1 (desk-install '
                    f'check shows it; the tries of this run are not counted for the next)')
            if late := torn.late():
                say(f'seeds: {", ".join(late)} torn on every try for more than {TORN_DAY // 3600} h: exit 1 '
                    f'(desk-install check shows it)')
            if torn.unsaved or late:
                return 1
        finally:
            prune(root, now, say)
    return 0


class TornLog:
    """SEEDS/.torn.json, {name: {"first", "last", "tries", "why", "copy", "early"}}: the seeds whose last fetch was
    torn, written before each fetch (so a fetch that kills the run, by its memory or time limit, counts as torn too)
    and cleared when the seed is fetched or the same as the host's. A seed torn TRIES times in a row is tried again
    only min(2 ** (TRIES - 1), 24) hours after the last try (a link too slow for it, a host that cuts it: not every
    hour), or at once when the host offers another copy (`copy`: its [bytes, made] when last tried), but that only
    once per back-off step (`early`: the last try was such a one). Such a try counts (the next wait doubles) but
    keeps `last`, the try the wait runs from: the next normal try comes at most one step later than it would have
    (h 5, not 3, after an early try at h 1.5), and only at the 24 h cap not at all; never from the early try. So a
    fix made right after another new copy waits for that doubled wait (up to 24 h). One torn on every try since more than TORN_DAY is `late`. Only seeds
    in the host's list are kept, and only in a run that read the list. A missing or unreadable file is an empty
    record; one that cannot be written (a full disk) is kept in memory for this run and said in `unsaved`."""

    def __init__(self, root, now):
        self.path, self.now, self.seeds = root and os.path.join(root, '.torn.json'), now, {}
        self.unsaved = None
        try:
            with open(self.path, encoding='utf-8') as f:
                got = json.load(f)
            self.seeds = {n: r for n, r in got.items() if NAME.fullmatch(n) and isinstance(r, dict) and all(
                whole(r.get(k)) for k in ('first', 'last', 'tries'))}
        except (OSError, TypeError, ValueError, AttributeError, RecursionError):   # TypeError: no path
            pass

    def keep(self, items):
        self.seeds = {n: r for n, r in self.seeds.items() if n in items}

    def left(self, name):
        """The seconds until the seed's back-off is over, None when it is (or it has no record)."""
        r = self.seeds.get(name)
        if not r:
            return None
        wait = min(2 ** (min(r['tries'], 6) - 1), 24) * 3600 - 300   # 5 min early: the hourly timer drifts
        left = r['last'] + wait - self.now()
        return left if 0 < left <= wait else None   # a date ahead of the clock: try now

    def due(self, name, item=None):
        """None when the seed may be tried now, else the hours until it may. ITEM, the host's offer, may skip the
        wait when it is another copy than the one last tried, but only once per back-off step (`early`: the last
        try skipped it), so a host that remakes the seed every hour still meets the back-off."""
        r, left = self.seeds.get(name), self.left(name)
        if left is None or item and not r.get('early') and r.get('copy') not in (None, [item['bytes'], item['made']]):
            return None
        return math.ceil(left / 3600)

    def trying(self, name, item=None):
        """Counted as torn before the fetch, saved: `why` says so until the fetch ends; `early` when it is tried
        before its back-off is over (a new copy): its `last` stays, so the next wait, doubled, runs from the last
        try that waited, not from this one (it ends one step later than it would have, but for the 24 h cap)."""
        early = self.left(name) is not None
        r = self.seeds.get(name) or {'first': int(self.now()), 'tries': 0}
        self.seeds[name] = {**r, 'last': r['last'] if early else int(self.now()), 'tries': r['tries'] + 1,
                            'early': early, 'why': 'the run stopped during the fetch (its memory or time limit?)'}
        if item:
            self.seeds[name]['copy'] = [item['bytes'], item['made']]
        self.save()

    def torn(self, name, why):
        self.seeds[name]['why'] = why[:300]
        self.save()

    def fine(self, name):
        if self.seeds.pop(name, None):
            self.save()

    def late(self):
        return sorted(n for n, r in self.seeds.items() if self.now() - r['first'] > TORN_DAY)

    def save(self):
        """Written by tmp + rename; an OSError (a full disk) is kept in `unsaved` (cleared by a save that works),
        never raised: the run goes on, counts in memory and exits 1."""
        if self.path is None:
            return
        tmp = self.path + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.seeds, f)
            os.replace(tmp, self.path)
            self.unsaved = None
        except OSError as e:
            self.unsaved = f'{e.__class__.__name__}: {e.strerror or e}'


def each(say, what, step, *args):
    """step(*args); any Exception is said, not raised: one seed never stops the others. False when it failed."""
    try:
        return step(*args) is not False
    except Exception as e:
        say(f'{what}: {e.__class__.__name__}: {str(e)[:300]}; tried again next hour')
        return False


def clean(root, say):
    """SEEDS/.new emptied but for the lock: a run (or a fetch) that stopped half-way."""
    for e in os.listdir(root + '/.new'):
        if e != '.lock':
            each(say, f'seeds: removing .new/{e}', remove, os.path.join(root + '/.new', e))


def age_out(root, name, own, now, say):
    version, label = current(root, name)
    if label is None:
        why = 'its label is missing or cannot be read (fetched again now)'
    elif own is not None and name not in own:
        why = 'no longer one of the pool\'s seeds'
    else:
        age = now() - label['made']
        hours = own[name]['max_age_hours'] if own is not None else label['maxAgeHours']   # own config broken
        why = (f'older than {hours} h (max_age_hours)' if age > hours * 3600
               else 'made in the future (the clocks disagree)' if age < -SKEW else None)
    if why:
        drop(root, name, version, now)
        say(f'seed {name}: dropped, {why}; jobs run cold until a new one comes')


def take(agent, conf, item, root, now, say, torn=None, end=None):
    """The listed seed `item`, fetched when it is new and due (and not held back after torn tries, and while the
    run has time left: END, monotonic). False when its fetch failed (the old one stays)."""
    name = item['name']
    torn = torn or TornLog(None, now)   # one take() alone: nothing saved
    end = time.monotonic() + RUN_WAIT if end is None else end
    label = current(root, name)[1]
    if 'made' not in item:
        say(f'seed {name}: the host offers none ({item.get("why", "no reason")}): '
            f'{"the one here stays" if label else "jobs run cold"}')
        torn.fine(name)   # nothing to fetch is not a torn fetch
        return
    if label and (label['bytes'], label['made']) == (item['bytes'], item['made']):
        torn.fine(name)
        return
    if label and 0 <= now() - label['fetched'] < item['everyHours'] * 3600:
        return
    if not -SKEW <= now() - item['made'] <= item['maxAgeHours'] * 3600:
        say(f'seed {name}: the host\'s is too old or made in the future (the clocks disagree): not fetched')
        return
    if (hours := torn.due(name, item)) is not None:
        say(f'seed {name}: torn {torn.seeds[name]["tries"]} times in a row; tried again in about {hours} h')
        return
    left = end - time.monotonic()
    if left < 60:
        say(f'seed {name}: this run has used its {RUN_WAIT // 60} minutes; tried again next hour')
        return
    torn.trying(name, item)
    try:
        got = fetch(agent, conf, item, root, now, wait=min(FETCH_WAIT, left))
    except Exception as e:   # any: a torn stream, a full disk, a tar this Python cannot unpack
        why = f'{e.__class__.__name__}: {str(e)[:300]}'
        torn.torn(name, why)
        r, hours = torn.seeds[name], torn.due(name) or 1   # from `last`: an early try keeps it
        say(f'seed {name}: keeps {"the old one" if label else "none"}: {why}; tried again in about {hours} h'
            + ('' if r['early'] else ' (at once if the host makes another copy before then)'))
        return False
    torn.fine(name)
    say(f'seed {name}: {got["bytes"] >> 20} MB, sha256 checked, swapped in')


def prune(root, now, say=print):
    """Versions no link names, KEEP_OLD after they were replaced or dropped; one that cannot go is said."""
    def old(path):
        if path not in linked and now() - os.lstat(path).st_mtime > KEEP_OLD:
            remove(path)
    try:
        linked = {current(root, n)[0] for n in os.listdir(root) if NAME.fullmatch(n)}
        names = os.listdir(root + '/.v')
    except OSError as e:
        say(f'seeds: no prune: {e}')
        return
    for e in names:
        each(say, f'seeds: old version {e}', old, os.path.join(root, '.v', e))


def main(argv=None):
    a = argparse.ArgumentParser(description='a desk pool\'s warm caches, the desktop\'s side (as root)')
    agent = module('fork_fleet_desk_agent', 'fork-fleet-desk-agent.py')
    a.add_argument('--config', default=agent.CONF)
    a.add_argument('verb', choices=('run',))
    a = a.parse_args(argv)
    try:
        return run(agent, agent.load(a.config))
    except agent.Bad as e:
        print(f'fork-fleet-desk-seed: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
