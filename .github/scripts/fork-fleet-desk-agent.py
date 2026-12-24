#!/usr/bin/env python3
"""Fork only: the desktop's side of the desk link (.github/fork-fleet.md, "The desk link"), the desk agent.

A desktop accepts no connection and holds no GitHub token. Its desk agent, as root on the desktop (on WSL2: inside the
distro), dials out over ssh to the always-on host, where its key may only run `fork-fleet-desk.py serve POOL` as the
desk-link user, and runs each launcher verb that comes back through that session:

  python3 -I fork-fleet-desk-agent.py [--config FILE] run     the link; the unit fork-fleet-desk-agent.service runs it
  python3 -I fork-fleet-desk-agent.py [--config FILE] check   the settings and files; connects to nothing

Each request is checked again here (wire.check_request: only the launcher's verbs, each argument well formed, the
`start` input exactly its three lines; anything else ends the session) and runs as `LAUNCH VERB ARGS` with a fixed
environment (PATH and LC_ALL only: the launcher and the walls read their own settings files, never a variable). A
`start` runs only after `WALLS check` exits 0 (any other exit: no runner, answer 1). A verb still running at its
limit (fork-fleet-desk-wire.py, "Time") is killed with its process group and answered 75 (UNKNOWN); when the session
ends, every running verb is killed. The launcher's own 75 is answered 1. At most MAX_VERBS run at once; at most OUT_MAX
frames wait to be sent (an always-on host that stops reading ends the session). Verbs the machine runs only itself
(wire.LOCAL_ONLY: check-net, refresh, paths, tools) never come over the link. Time counts a sleep (Clock):
CLOCK_BOOTTIME, plus any forward step of the wall clock against it (on WSL2 Windows' sleep pauses the distro, so
BOOTTIME may not move and only the wall clock is stepped on resume): a desktop that wakes finds its link and its verbs
past their time at once.

The link drops (sleep, network, the always-on host restarts): the agent dials again after FIRST s, then BASE s
doubling to MAX s, each with jitter; a wake from sleep dials at once. A wrong wire version (ssh exit 76, or a frame of
another version): the side to upgrade is logged, and the next try is MAX s later.
Exit: 0 stopped (SIGTERM), 1 another agent runs here (RUN_DIR/agent.lock), 2 the settings or a file are unusable.

Settings: FILE (default CONF), KEY=value lines, owned by this user and writable by it alone (as launch.conf):
  POOL, HOST     required: the pool (fork-fleet.json) and the always-on host (a name or an IPv4 address)
  PORT 22, USER fleet-desk (the desk-link user: fork-fleet-desk.py's USER)
  KEY            /etc/fork-fleet/desk-key: the private ed25519 key, this user's only (no group or other bits)
  KNOWN_HOSTS    /etc/fork-fleet/desk-known_hosts: the always-on host's key line; nothing else is ever trusted
  WALLS          /opt/fork-fleet/fork-fleet-walls.py (run as python3 -I). The launcher it runs is KIT_LAUNCHER in the
                 same folder (the folder's real path): the one those walls read and ask what jobs see, so the walls
                 that pass a `start` are the walls of the launcher that runs it. One kit, never two
  LAUNCH         optional, only for old settings files: it must lead to that same launcher, or nothing runs (exit 2)
  RUN_DIR        /run/fork-fleet-desk-agent (its lock: one agent per desktop), SSH /usr/bin/ssh
On macOS (the release pool, .github/fork-fleet.md "The release pool") the agent is a LaunchAgent of the owner's user,
not root: the files default to ~/.fork-fleet (desk.conf, desk-key, desk-known_hosts, run/, and the kit in kit/), and
the launcher is KIT_LAUNCHER_MAC beside WALLS, which is that same file: its `check` is the walls check. Each verb runs
as `python3 -I LAUNCH VERB ARGS`. Time counts a sleep through CLOCK_MONOTONIC (macOS's counts it; time.monotonic does not).
The Mac's kit follows the always-on host (follow_host): ~/.fork-fleet/kit is a link to kits/SHA, and before each
dial (start, wake, a dropped link) the agent asks the host which main commit its fleet files come from (`ssh ... kit`,
answered by the same forced command; serve ends its session when those files change, so a host upgrade is the event).
Another commit, on main (fork-fleet.py's release_commit_refused): its Mac kit files are fetched from that commit,
checked, made kits/SHA, the link is switched in one step, and the agent exits 0 for launchd to start the new kit. The
kit before stays (a runner started by it keeps its hook); older ones go. No answer, or any doubt: the kit stays, and
~/.fork-fleet/kit-stays says why (the launcher's `ready` hands it to the heartbeat). A download that failed (a 429,
a dropped connection) is tried again by itself: the session ends for it once no verb runs, after KIT_RETRY s doubling
to KIT_RETRY_MAX, or the server's Retry-After when that is longer. Nothing is asked again when nothing failed.
Standard library only (macOS's own /usr/bin/python3, 3.9, runs it). Linux (and WSL2) or macOS; another OS is refused
by the walls.
"""
import argparse, fcntl, importlib.util, json, os, pwd, queue, random, re, select, shutil, signal, stat, subprocess, sys
import tempfile, threading, time, urllib.error, urllib.request

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
_spec = importlib.util.spec_from_file_location('fork_fleet_desk_wire', os.path.join(HERE, 'fork-fleet-desk-wire.py'))
wire = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wire)

DARWIN = sys.platform == 'darwin'
KIT_LAUNCHER_MAC = 'fork-fleet-launch-mac.py'   # the Mac's launcher, its own walls (WALLS is this file there)
if DARWIN:
    _MINE = os.path.join(pwd.getpwuid(os.geteuid()).pw_dir, '.fork-fleet')   # launchd gives no HOME to rely on
    CONF = os.path.join(_MINE, 'desk.conf')
    DEFAULTS = {'PORT': '22', 'USER': 'fleet-desk', 'KEY': os.path.join(_MINE, 'desk-key'),
                'KNOWN_HOSTS': os.path.join(_MINE, 'desk-known_hosts'),
                'WALLS': os.path.join(_MINE, 'kit', KIT_LAUNCHER_MAC), 'RUN_DIR': os.path.join(_MINE, 'run'),
                'SSH': '/usr/bin/ssh'}
else:
    CONF = '/etc/fork-fleet/desk.conf'
    DEFAULTS = {'PORT': '22', 'USER': 'fleet-desk', 'KEY': '/etc/fork-fleet/desk-key',
                'KNOWN_HOSTS': '/etc/fork-fleet/desk-known_hosts', 'WALLS': '/opt/fork-fleet/fork-fleet-walls.py',
                'RUN_DIR': '/run/fork-fleet-desk-agent',
                'SSH': '/usr/bin/ssh'}
PATH_KEYS = ('KEY', 'KNOWN_HOSTS', 'LAUNCH', 'WALLS', 'RUN_DIR', 'SSH')
SHAPES = {'POOL': wire.POOL, 'HOST': re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}'),
          'PORT': re.compile(r'[1-9][0-9]{0,4}'), 'USER': re.compile(r'[a-z_][a-z0-9_-]{0,31}'),
          **{k: re.compile(r'/[A-Za-z0-9._/-]{1,255}') for k in PATH_KEYS}}
# Beside WALLS: the launcher fork-fleet-walls.py reads (its LAUNCHER); on macOS the walls file itself.
KIT_LAUNCHER = KIT_LAUNCHER_MAC if DARWIN else 'fork-fleet-launch.sh'
PYTHON = '/usr/bin/python3'
# All a verb, the walls and ssh get (macOS has no C.UTF-8 locale everywhere).
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'en_US.UTF-8' if DARWIN else 'C.UTF-8'}
FIRST, BASE, MAX = (2, 10), 30, 900   # seconds: after a link that was up; then doubling from BASE to MAX
CONNECT, DEAD = 15, 45   # ssh's connect time; no frame in DEAD s (serve pings every 15 s): the link is gone
TERM_BEFORE, KILL_BEFORE = 3, 1   # seconds before a verb's limit: SIGTERM to its process group, then SIGKILL
MAX_VERBS = 8
KIT_RETRY, KIT_RETRY_MAX = 60, 3600   # seconds before a failed kit download is tried again, doubling to the most
OUT_MAX = 64   # frames waiting to be sent (at most MAX_FRAME bytes each): more, and the session ends
KIT_FILES = (('fork-fleet-desk-agent.py', 'scripts/fork-fleet-desk-agent.py', 0o644),   # the Mac kit: name, source, mode
             ('fork-fleet-desk-wire.py', 'scripts/fork-fleet-desk-wire.py', 0o644),
             ('fork-fleet-launch-mac.py', 'scripts/fork-fleet-launch-mac.py', 0o644),
             ('fork-fleet-hook.sh', 'scripts/fork-fleet-hook.sh', 0o755),
             ('fork-fleet.py', 'scripts/fork-fleet.py', 0o644), ('fork-fleet.json', 'fork-fleet.json', 0o644),
             ('fork-fleet-desk-agent.plist', 'scripts/fork-fleet-desk-agent.plist', 0o644),
             ('fork-fleet-refresh.plist', 'scripts/fork-fleet-refresh.plist', 0o644))
SHA = re.compile(r'[0-9a-f]{40}')
REPO = re.compile(r'[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}')
KIT_ASK = 45   # seconds the host has to say its commit
SLEPT = 10   # BOOTTIME ran this many seconds ahead of MONOTONIC, or the wall clock ahead of BOOTTIME: the desktop slept
ERR_PIECE = 4096   # bytes of ssh's stderr read at a time (one endless line from the host stays small)
SSH_EXIT = 2   # seconds ssh has to exit on its own after its stdout ends (it passes on serve's exit code, e.g. 76)


def boottime():
    """Seconds since boot, a sleep included: Linux's CLOCK_BOOTTIME; macOS's CLOCK_MONOTONIC counts a sleep (its
    time.monotonic, mach_absolute_time, does not), and macOS has no CLOCK_BOOTTIME."""
    return time.clock_gettime(time.CLOCK_MONOTONIC if DARWIN else time.CLOCK_BOOTTIME)


def slept_for():
    return boottime() - time.monotonic()


class Clock:
    """Seconds that count a sleep and never go back: BOOTTIME, plus each forward step of the wall clock against it of
    more than SLEPT s past the furthest it has been ahead so far. On a Linux sleep both move together (nothing added);
    on WSL2 Windows' sleep pauses the distro and only the wall clock is stepped on resume. A wall clock set back and
    later put right adds nothing (the correction only returns to where it was); one set forward by hand (or a first
    time sync that steps it) counts as a sleep: the link is dialled again and running verbs are answered 75. The cost:
    after a set-back that is never put right, a WSL2 sleep shorter than the set-back is not seen here for the rest of
    the session; the dead link (DEAD, 45 s) still ends it."""

    def __init__(self):
        self.lock, self.added, self.top = threading.Lock(), 0.0, None

    def __call__(self):
        with self.lock:
            now = boottime()
            skew = time.time() - now
            if self.top is not None and skew - self.top > SLEPT:
                self.added += skew - self.top
            self.top = skew if self.top is None else max(self.top, skew)
            return now + self.added


class Bad(Exception):
    """The settings or a file are unusable: exit 2."""


def owned_safe(path, kind, private=False):
    """`path` is a `kind` ('file' or 'dir') of this user, not a link, that no one else may write (`private`: nor
    read), in a folder of this user or root that no one else may write."""
    for p, want, mask in ((os.path.dirname(path) or '/', 'dir', 0o022), (path, kind, 0o077 if private else 0o022)):
        try:
            st = os.lstat(p)
        except OSError as e:
            raise Bad(f'{p}: {e.strerror}') from None
        ok = stat.S_ISDIR(st.st_mode) if want == 'dir' else stat.S_ISREG(st.st_mode)
        owners = (os.geteuid(),) if p == path else (0, os.geteuid())
        if not ok or st.st_uid not in owners or st.st_mode & mask:
            raise Bad(f'{p} must be a {want} (not a link) of uid {" or ".join(map(str, owners))} that '
                      f'{"only it may read or write" if mask == 0o077 else "only it may write"}')


def load(path):
    owned_safe(path, 'file')
    conf, seen = dict(DEFAULTS), set()
    with open(path, encoding='ascii', errors='replace') as f:
        for n, line in enumerate(f.read().splitlines(), 1):
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            key, _, value = line.partition('=')
            if key not in SHAPES or not SHAPES[key].fullmatch(value) or '..' in value.split('/'):
                raise Bad(f'{path}:{n}: not a setting: {wire.clean(key)[:40]!r}')
            if key in seen:
                raise Bad(f'{path}:{n}: {key} given twice')
            seen.add(key)
            conf[key] = value
    for key in ('POOL', 'HOST'):
        if key not in conf:
            raise Bad(f'{path}: {key} is required')
    if not 1 <= int(conf['PORT']) <= 65535:
        raise Bad(f'{path}: PORT is 1 to 65535')
    owned_safe(conf['KEY'], 'file', private=True)
    owned_safe(conf['KNOWN_HOSTS'], 'file')
    # The kit is fixed here, once: WALLS in its real path, and the launcher beside it. A link above WALLS (a `current`
    # an upgrade repoints) would otherwise lead each walls run to the new kit while the agent starts the old launcher.
    # After an upgrade the agent runs the kit it started with, whole, until it is restarted.
    conf['WALLS'] = os.path.realpath(conf['WALLS'])
    conf['LAUNCH'] = kit_launcher(path, conf)
    return conf


def kit_launcher(path, conf):
    """The launcher the agent runs: the one beside WALLS (in its folder's real path, as fork-fleet-walls.py finds
    its own), the one those walls read. A LAUNCH setting (old settings files) must lead to it: a launcher elsewhere,
    say an old copy, would run behind walls that never read it."""
    launch = os.path.join(os.path.dirname(conf['WALLS']), KIT_LAUNCHER)   # WALLS: its real path (load)
    if 'LAUNCH' in conf and os.path.realpath(conf['LAUNCH']) != launch:
        raise Bad(f'{path}: LAUNCH={conf["LAUNCH"]} is not {launch}, the launcher beside WALLS that its walls read: '
                  'the walls and the launcher are one kit; drop the LAUNCH line')
    return launch


def launch_argv(conf, verb, args, darwin=DARWIN):
    """The launcher's command line: the Linux kit's launcher runs itself; the Mac's is a Python file."""
    return [PYTHON, '-I', conf['LAUNCH'], verb, *args] if darwin else [conf['LAUNCH'], verb, *args]


def ssh_argv(conf):
    """ssh with no config file, no agent and no forwarding, the pinned host key only, ed25519 only."""
    opts = ['BatchMode=yes', 'IdentitiesOnly=yes', 'IdentityAgent=none', 'StrictHostKeyChecking=yes',
            f'UserKnownHostsFile={conf["KNOWN_HOSTS"]}', 'GlobalKnownHostsFile=none', 'HostKeyAlgorithms=ssh-ed25519',
            'UpdateHostKeys=no', 'VerifyHostKeyDNS=no', 'CheckHostIP=no', f'ConnectTimeout={CONNECT}',
            'ServerAliveInterval=15', 'ServerAliveCountMax=3', 'ClearAllForwardings=yes', 'ControlMaster=no',
            'ControlPath=none', 'PermitLocalCommand=no', 'RequestTTY=no', 'LogLevel=ERROR']
    return [conf['SSH'], '-F', 'none', '-T', '-a', '-x', '-i', conf['KEY'], '-p', conf['PORT'], '-l', conf['USER'],
            *[a for o in opts for a in ('-o', o)], '--', conf['HOST'], 'serve', conf['POOL']]


class Ended(Exception):
    pass


class Verb:
    def __init__(self, ident, frame, began):
        self.ident, self.verb, self.args, self.stdin = ident, frame['verb'], frame['args'], frame.get('stdin')
        self.limit = began + wire.limit(self.verb)
        self.proc, self.killed, self.answered, self.lock = None, False, False, threading.Lock()


class Session:
    """One ssh session: hello, then requests, pings and answers until it ends. run() -> (linked, exit code)."""

    def __init__(self, conf, log, stopping, clock=None, until=None):
        self.conf, self.log, self.stopping, self.clock = conf, log, stopping, clock or Clock()
        self.until = until   # boottime() when a failed kit download is due again: the session ends then, idle
        self.out, self.verbs, self.lock = queue.Queue(OUT_MAX), {}, threading.Lock()
        self.jammed, self.closed = False, threading.Event()

    def say(self, msg):
        print(f'fork-fleet-desk-agent {self.conf["POOL"]}: {msg}', file=self.log, flush=True)

    def run(self):
        self.proc = subprocess.Popen(ssh_argv(self.conf), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=ENV, start_new_session=True)
        threads = [threading.Thread(target=f, daemon=True) for f in (self.write, self.relay)]
        for t in threads:
            t.start()
        linked, code = False, None
        try:
            self.send({'v': wire.VERSION, 'hello': self.conf['POOL']})
            reader, fd = wire.Reader(), self.proc.stdout.fileno()
            heard = self.clock()
            while not self.stopping.is_set():
                if select.select([fd], [], [], 0.5)[0]:
                    data = os.read(fd, 65536)
                    if not data:   # ssh's stdout ends a moment before ssh exits with serve's code: wait for it
                        try:
                            self.proc.wait(SSH_EXIT)
                        except subprocess.TimeoutExpired:
                            pass
                        break
                    heard = self.clock()
                    for frame in reader.feed(data):
                        linked = self.frame(frame, linked)
                if self.jammed:
                    raise Ended(f'the always-on host reads nothing: {OUT_MAX} frames wait to be sent')
                now = self.clock()
                if now - heard > (DEAD if linked else CONNECT + DEAD):
                    raise Ended(f'no word from the always-on host in {round(now - heard)} s (asleep, or the link '
                                'is down)')
                self.police(now)
                if self.until is not None and boottime() >= self.until:
                    with self.lock:
                        idle = not self.verbs
                    if idle:
                        raise Ended('the kit download is due again')
        except wire.VersionError as e:
            code = wire.WRONG_VERSION
            side = "this desktop's desk agent" if e.got > wire.VERSION else "the always-on host's fork-fleet files"
            self.say(f'the always-on host speaks wire version {e.got}, this agent {wire.VERSION}: upgrade {side}')
        except (Ended, wire.WireError, OSError) as e:
            self.say(f'session ends: {e}')
        finally:
            self.end()
            for t in threads:
                t.join(5)
            for pipe in (self.proc.stdout, self.proc.stderr):
                pipe.close()
        return linked, self.proc.returncode if code is None else code

    def frame(self, frame, linked):
        if not linked:
            wire.check_hello(frame, self.conf['POOL'])
            self.say('linked')
            return True
        if 'ping' in frame:
            self.send({'v': wire.VERSION, 'pong': wire.check_ping(frame, 'ping')})
            return True
        frame = wire.check_request(frame, with_id=True)
        with self.lock:
            if frame['id'] in self.verbs:
                raise wire.WireError(f'request {frame["id"]} is running already')
            if len(self.verbs) >= MAX_VERBS:
                self.send(wire.answer(1, stderr=f'fork-fleet-desk-agent: {MAX_VERBS} verbs run already: not run\n',
                                      ident=frame['id']))
                return True
            v = self.verbs[frame['id']] = Verb(frame['id'], frame, self.clock())
        threading.Thread(target=self.do, args=(v,), daemon=True).start()
        return True

    def do(self, v):
        try:
            if v.verb == 'start':
                code, out, err = self.child(v, [PYTHON, '-I', self.conf['WALLS'], 'check'], None, 'WALLS')
                if code != 0:
                    return self.answer(v, 1, '', f'fork-fleet-desk-agent: the walls check exited {code}: no runner '
                                                 f'started\n{out}{err}')
            code, out, err = self.child(v, launch_argv(self.conf, v.verb, v.args), v.stdin, 'LAUNCH')
            if code == wire.UNKNOWN:
                code, err = 1, err + f'fork-fleet-desk-agent: the launcher itself exited {wire.UNKNOWN}\n'
            self.answer(v, code, out, err)
        except (Bad, OSError) as e:
            self.answer(v, 1, '', f'fork-fleet-desk-agent: not run: {e}\n')
        except Ended:
            pass        # killed: police() or end() answered it

    def child(self, v, argv, stdin, key):
        owned_safe(self.conf[key], 'file')
        with v.lock:
            if v.killed:
                raise Ended()
            v.proc = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL, cwd='/', env=ENV,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        out, err = v.proc.communicate(stdin.encode() if stdin else None)
        if v.killed:
            raise Ended()
        code = v.proc.returncode
        err = err.decode('utf-8', 'replace')
        if code < 0:
            name = 'the walls check' if key == 'WALLS' else v.verb
            code, err = 1, err + f'fork-fleet-desk-agent: {name} died of signal {-code}\n'
        return code, out.decode('utf-8', 'replace'), err

    def answer(self, v, code, out, err):
        with v.lock:
            if v.answered:
                return
            v.answered = True
        with self.lock:
            self.verbs.pop(v.ident, None)
        self.send(wire.answer(code, out, err, ident=v.ident))

    def send(self, frame):
        """Queued for the writer; a full queue (the always-on host reads nothing) ends the session (run's loop)."""
        try:
            self.out.put_nowait(wire.encode(frame))
        except queue.Full:
            self.jammed = True

    def kill(self, v, sig):
        with v.lock:
            v.killed = True
            if v.proc is not None and v.proc.returncode is None:
                try:
                    os.killpg(v.proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass

    def police(self, now):
        """Each verb at its limit: SIGTERM, then SIGKILL, then answered UNKNOWN (also when a pipe is still held)."""
        with self.lock:
            verbs = list(self.verbs.values())
        for v in verbs:
            if now >= v.limit - TERM_BEFORE:
                self.kill(v, signal.SIGTERM if now < v.limit - KILL_BEFORE else signal.SIGKILL)
            if now >= v.limit:
                self.kill(v, signal.SIGKILL)
                self.say(f'{v.verb} ran into its limit of {wire.limit(v.verb)} s: killed')
                self.answer(v, wire.UNKNOWN, '', f'fork-fleet-desk-agent: {v.verb} killed at its limit of '
                                                 f'{wire.limit(v.verb)} s: it may or may not have run\n')

    def end(self):
        """Every running verb killed (TERM, then KILL), ssh ended."""
        with self.lock:
            verbs = list(self.verbs.values())
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for v in verbs:
                self.kill(v, sig)
            deadline = time.monotonic() + 2
            while sig == signal.SIGTERM and time.monotonic() < deadline and \
                    any(v.proc and v.proc.poll() is None for v in verbs):
                time.sleep(0.05)
        if verbs:
            self.say(f'session ended: killed {", ".join(v.verb for v in verbs)}')
        self.closed.set()
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for v in verbs:
            if v.proc is not None:
                try:
                    v.proc.wait(5)
                except subprocess.TimeoutExpired:
                    pass

    def write(self):
        """Sends what is queued until the session is closed and nothing is left (or ssh is gone)."""
        while True:
            try:
                data = self.out.get(timeout=0.2)
            except queue.Empty:
                if self.closed.is_set():
                    break
                continue
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except OSError:
                break
        try:
            self.proc.stdin.close()
        except OSError:
            pass

    def relay(self):
        """ssh's own stderr (and serve's log lines): to the log, cleaned, each line cut to 500 characters. Read in
        pieces of at most ERR_PIECE bytes: the host's side can send one endless line, and the agent never holds it,
        and logs only its first piece (the rest of a long line is skipped, not logged piece by piece)."""
        whole = True   # the last piece ended its line
        while piece := self.proc.stderr.readline(ERR_PIECE):
            if whole:
                self.say(f'ssh: {wire.clean(piece[:2000].decode("utf-8", "replace").rstrip())[:500]}')
            whole = piece.endswith(b'\n')


def host_source(conf, run=subprocess.run):
    """The main commit the always-on host's fleet files come from (its SOURCE), or None: ssh's `kit`, which the same
    forced command answers. An older host runs serve instead; with no stdin it ends at once and says no commit."""
    argv = ssh_argv(conf)[:-2] + ['kit']
    try:
        got = run(argv, stdin=subprocess.DEVNULL, capture_output=True, env=ENV, timeout=KIT_ASK, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    text = got.stdout[:100].decode('ascii', 'replace').strip()
    return text if got.returncode == 0 and SHA.fullmatch(text) else None


def fetch_url(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'fork-fleet-desk-agent'})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(4 * 1024 * 1024)


def kit_module(kit):
    spec = importlib.util.spec_from_file_location('fork_fleet_kit', os.path.join(kit, 'fork-fleet.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def retry_after(e):
    """The seconds an HTTP answer's Retry-After asks for, or 0."""
    raw = (getattr(e, 'headers', None) or {}).get('Retry-After') or ''
    return min(int(raw), KIT_RETRY_MAX) if raw.strip().isdigit() else 0


def follow_host(conf, log, link=None, ask=host_source, fetch=fetch_url, refused=None, retry=None, now=boottime):
    """macOS: the kit link follows the host's commit (module doc). True: the link now leads to a new kit. `retry` (the
    run's own dict) holds a failed download's tries and when it is due again ('at', boottime); a download that is not
    due yet is not tried."""
    link = link or os.path.join(_MINE, 'kit')   # macOS only: _MINE is ~/.fork-fleet
    retry = {} if retry is None else retry
    stays = os.path.join(os.path.dirname(link), 'kit-stays')

    def say(msg):
        print(f'fork-fleet-desk-agent {conf["POOL"]}: {msg}', file=log, flush=True)

    def note(text):
        with open(stays + '.new', 'w') as f:
            f.write(text[:300] + '\n')
        os.replace(stays + '.new', stays)
    if retry.get('at') is not None and now() < retry['at']:
        return False
    want = None
    try:
        want = ask(conf)
        if want is None:
            return False
        if not os.path.islink(link):
            say(f'{link} is a folder, not a link to kits/SHA: it cannot follow the host ({want[:12]}); install it as '
                '.github/fork-fleet.md, The release pool, says')
            return False
        here = os.path.realpath(link)
        if os.path.basename(here) == want:
            retry.clear()
            if os.path.lexists(stays):
                os.unlink(stays)
            return False
        with open(os.path.join(here, 'fork-fleet.json')) as f:
            cfg = json.load(f)
        repo = cfg.get('repository')
        if not (isinstance(repo, str) and REPO.fullmatch(repo)):
            say(f'the kit names no repository: it stays at {os.path.basename(here)[:12]}')
            return False
        why = (refused or kit_module(here).release_commit_refused)(cfg, want)
        if why:
            say(f'the host runs fleet files of {want[:12]}; not taken: {why}')
            retry.clear()
            note(f'the host runs {want[:12]}, not taken: {why}')
            return False
        kits = os.path.join(os.path.dirname(link), 'kits')
        os.makedirs(kits, 0o755, exist_ok=True)
        new = os.path.join(kits, want)
        if not os.path.isdir(new):   # kits/SHA appears only whole (a rename); a stop half-way leaves a .new- folder
            tmp = tempfile.mkdtemp(prefix='.new-', dir=kits)
            for name, src, mode in KIT_FILES:
                data = fetch(f'https://raw.githubusercontent.com/{repo}/{want}/.github/{src}')
                if name.endswith('.py'):
                    compile(data, name, 'exec')
                elif name.endswith('.json'):
                    json.loads(data)
                with open(os.path.join(tmp, name), 'wb') as f:
                    f.write(data)
                os.chmod(os.path.join(tmp, name), mode)
            with open(os.path.join(tmp, 'SOURCE'), 'w') as f:
                f.write(want + '\n')
            os.chmod(tmp, 0o755)
            os.rename(tmp, new)
        swap = link + '.new'
        if os.path.lexists(swap):
            os.unlink(swap)
        os.symlink(os.path.join('kits', want), swap)
        os.replace(swap, link)   # one step: the link leads to the old kit or the new one, never to nothing
        for name in os.listdir(kits):   # the kit before stays (a runner it started keeps its hook)
            if name not in (want, os.path.basename(here)):
                shutil.rmtree(os.path.join(kits, name), ignore_errors=True)
        say(f'kit {os.path.basename(here)[:12]} -> {want[:12]} (the host\'s): starting on it')
        retry.clear()
        if os.path.lexists(stays):
            os.unlink(stays)
        return True
    except Exception as e:   # any doubt: the kit stays, the link is dialled as before
        why = f'{e.__class__.__name__}: {str(e)[:200]}'
        again = ''
        if isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError)):   # the network: it passes
            wait = max(min(KIT_RETRY_MAX, KIT_RETRY * 2 ** retry.get('tries', 0)), retry_after(e))
            retry.update(tries=retry.get('tries', 0) + 1, at=now() + wait)
            again = f'; trying again in {wait} s'
        else:
            retry.clear()
        say(f'the kit stays: following the host failed ({why}){again}')
        try:
            if want:
                note(f'the host runs {want[:12]}, not taken: {why}{again}')
        except OSError:
            pass
        return False


def wait(seconds, stopping, now=boottime, gap=slept_for):
    """Waits `seconds` of BOOTTIME; returns early on a stop, or True when the desktop slept meanwhile: BOOTTIME ran
    ahead of MONOTONIC, or the wall clock ahead of BOOTTIME (WSL2, see Clock), by more than SLEPT s."""
    until, slept, skew = now() + seconds, gap(), time.time() - now()
    while not stopping.is_set() and now() < until:
        stopping.wait(min(5.0, max(0.0, until - now())))
        if gap() - slept > SLEPT or time.time() - now() - skew > SLEPT:
            return True
    return False


def delay(tries, linked, code):
    if code == wire.WRONG_VERSION:
        return MAX
    if linked:
        return random.uniform(*FIRST)
    return min(MAX, BASE * 2 ** tries) * random.uniform(0.5, 1.0)


def run(conf, log=sys.stderr, stopping=None, session=Session, follow=None):
    stopping = stopping or threading.Event()
    try:
        os.makedirs(conf['RUN_DIR'], 0o700, exist_ok=True)
        owned_safe(conf['RUN_DIR'], 'dir')
        lock = os.open(os.path.join(conf['RUN_DIR'], 'agent.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        raise Bad(f'{conf["RUN_DIR"]}: {e.strerror}') from None
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print('fork-fleet-desk-agent: another desk agent runs on this desktop: one per desktop', file=log)
        return 1
    follow = (follow_host if DARWIN else None) if follow is None else follow
    tries, retry = 0, {}
    while not stopping.is_set():
        if follow and follow(conf, log, retry=retry):
            break   # a new kit: exit 0, launchd starts it (KeepAlive)
        began = boottime()
        linked, code = session(conf, log, stopping, until=retry.get('at')).run()
        if stopping.is_set():
            break
        up = linked and boottime() - began >= BASE    # a link that drops at once counts as a failure: no hammering
        tries = 0 if up else tries + 1
        seconds = delay(max(0, tries - 1), up, code)
        print(f'fork-fleet-desk-agent {conf["POOL"]}: ssh exited {code}; dialling again in {round(seconds)} s',
              file=log, flush=True)
        if wait(seconds, stopping):
            tries = 0
            print(f'fork-fleet-desk-agent {conf["POOL"]}: the desktop slept: dialling now', file=log, flush=True)
    os.close(lock)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog='fork-fleet-desk-agent.py')
    p.add_argument('--config', default=CONF)
    p.add_argument('verb', choices=('run', 'check'))
    a = p.parse_args(argv)
    try:
        conf = load(a.config)
        if a.verb == 'check':
            owned_safe(conf['LAUNCH'], 'file')
            owned_safe(conf['WALLS'], 'file')
            print(f'pool {conf["POOL"]}: {conf["USER"]}@{conf["HOST"]}:{conf["PORT"]}, launcher {conf["LAUNCH"]}, '
                  f'walls {conf["WALLS"]}: settings ok')
            return 0
        stopping = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda *_: stopping.set())
        return run(conf, stopping=stopping)
    except Bad as e:
        print(f'fork-fleet-desk-agent: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
