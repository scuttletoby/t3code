"""A fake machine for the go-live kit's tests, all in one temporary folder: a T3 home served by a fake boot
service (stub systemctl and systemd-run that only record), a real child process standing in for the server (a
copy of `sleep` placed at the home's runtime path, so /proc shows it like the real one), a staged release with
SHA256SUMS, an archive and its extracted runtime (a stub `t3` that prints a report and records how it was run),
and a machine file. Nothing here touches a real T3 home, a real unit or ~/.t3; PATH holds only the stubs.
"""
import base64, fcntl, hashlib, http.server, io, json, os, shutil, signal, socket, socketserver, subprocess, sys, tarfile, \
    tempfile, threading
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMMON = os.path.join(os.path.dirname(KIT), 'common')
sys.path[:0] = [os.path.join(KIT, 'lib'), COMMON]

from golive import config, live, osadapter  # noqa: E402
from golive import handoff, strays  # noqa: E402

# A build that takes no serving lock: the kit lets go of the owner lock at once; one that does and never claims it (a
# test's own model): it keeps it this long.
handoff.HANDOVER_WAIT = 0.05
# The fake boot service's launcher (this test process: the unit's MainPID) holds runtime/service-serving.lock while
# its server runs a build that takes it (handoff.takes_serving_lock), as upstream's #claimServing does, so the kit's
# look at the running launcher before a stop (handoff.launcher_unseen) passes as on a real host. gap.test.py models
# the lock itself and turns this off.
LAUNCHER_SERVES = True

LIVE, TARGET = '0.1.9', '0.1.10-nightly.20261114.4682.fork.1'


def _memory_folder(path='/dev/shm'):
    """A memory filesystem the fake machine can live on (it runs programs from its home), or None. A run journals
    every line with an fsync and a pre-copy syncs its whole disk: on a shared disk each waited for every other job's
    writes, seconds under load, so a test's time followed the machine's disk load, not the kit."""
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    return path if os.access(path, os.W_OK | os.X_OK) and not st.f_flag & os.ST_NOEXEC else None

# The kit's holder (#530) as FakeAdapter.run_detached starts it: a real process, `hold --home <home>` at the end of
# its command line as the real unit's, so the kit finds it in /proc/locks the same way. Machine.close stops them.
HOLDER = (f'import sys; sys.path[:0] = {[os.path.join(KIT, "lib"), COMMON]!r}\n'
          'from golive import handoff\nsys.exit(handoff.serve_holder(sys.argv[3]))')
HOLDERS = []  # [(unit, Popen)]

STUB_T3 = '''#!{python} -I
import json, os, sys
root = os.path.dirname(os.path.realpath(sys.argv[sys.argv.index('--base-dir') + 1]))
with open(os.path.join(root, 'stub-t3-calls.jsonl'), 'a') as f:
    f.write(json.dumps({{'argv': sys.argv[1:], 'env': dict(os.environ), 'cwd': os.getcwd()}}) + '\\n')
with open(os.path.join(root, 'stub-report.txt')) as f:
    sys.stdout.write(f.read())
'''

# The live build's own report (Machine.set_live_report): the live server is a copy of `sleep`, which has none.
LIVE_STUB_T3 = STUB_T3.replace('stub-report.txt', 'stub-live-report.txt')

STUB_SYSTEMCTL = '''#!{python} -I
import json, os, sys
root = {root!r}
with open(os.path.join(root, 'systemctl-calls.jsonl'), 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
with open(os.path.join(root, 'service.json')) as f:
    svc = json.load(f)
if sys.argv[1:3] == ['--user', 'show']:
    print('\\n'.join(f'{{k}}={{v}}' for k, v in svc.items()))
sys.exit(0)
'''

STUB_SYSTEMD_RUN = '''#!{python} -I
import json, os, sys
with open(os.path.join({root!r}, 'systemd-run-calls.jsonl'), 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
'''


def report(**over):
    """A report as fork PR "read-only report command" prints it (only the keys the kit reads, plus a few)."""
    base = {
        'reportVersion': 1, 'version': TARGET, 'home': {'baseDir': '', 'exists': True},
        'database': {'state': 'present', 'openMode': 'readonly-shm', 'pendingMigrations': [82, 83],
                     'unknownMigrations': [], 'counts': {'projects': 3, 'projectsArchived': 0, 'threads': 40,
                                                         'threadsArchived': 2}},
        'settings': {'state': 'present', 'parseWarning': None, 'providerInstances': []},
        'fork': {'features': {'agentSlots': 'off', 'waitFor': 'off', 'usagePacingGate': 'off',
                              'automaticUpdates': 'off', 'reviewRules': 'off', 'handoff': 'off',
                              'playtest': 'off'}, 'featuresOn': [], 'featuresWhere': {}, 'keysInFile': [],
                 'settings': {}},
        'problems': [], 'ok': True,
    }
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = {**base[key], **value}
        else:
            base[key] = value
    return base


TCP_HEAD = '  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n'


class Machine:
    def __init__(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix='golive-test-', dir=_memory_folder()))
        os.chmod(self.root, 0o700)
        self.home = self.path('home')
        self.stage = self.path('stage')
        self.state = self.path('kit-state')
        self.backups = self.path('backups')
        self.bin = self.path('bin')
        self.server, self.http, self.loopback_hold = None, None, None
        self.serves_link = True  # False: a server that does not serve runtime/web-live
        self.barrier = None  # FakeBarrier: a live build that has one (None: an older build, 404)
        self.listen()
        self.strays = []  # stray servers a test started (spawn_stray)
        self.serving = None  # the fd by which the fake launcher holds the serving lock (LAUNCHER_SERVES)
        self._saved = (config.MACHINE_FILE, config.MACHINE_OWNER, osadapter.SYSTEMCTL, osadapter.SYSTEMD_RUN,
                       osadapter.CGROUP_FILE, os.environ.get('PATH'), handoff.CGROUP_OF, strays.NET_TCP,
                       live.fork_report)  # fork_report last (_fork_report)
        for d in (self.bin, self.backups, self.path('etc')):
            os.makedirs(d)
            os.chmod(d, 0o755)  # a umask of 002 would leave them group-writable, which the loader refuses
        for name, text in (('systemctl', STUB_SYSTEMCTL), ('systemd-run', STUB_SYSTEMD_RUN),
                           ('t3-live-stub', LIVE_STUB_T3)):
            self.write(f'bin/{name}', text.format(python=sys.executable, root=self.root), mode=0o755)
        os.environ['PATH'] = self.bin
        live.fork_report = self._fork_report
        config.MACHINE_FILE, config.MACHINE_OWNER = self.path('etc/machine.json'), os.getuid()
        osadapter.SYSTEMCTL = os.path.join(self.bin, 'systemctl')
        osadapter.SYSTEMD_RUN = os.path.join(self.bin, 'systemd-run')
        # This test may itself run inside a T3 terminal: never let that decide what the kit sees.
        osadapter.CGROUP_FILE = self.write('cgroup', '0::/user.slice/user-1000.slice/user@1000.service/app.slice/'
                                                     'some-shell.scope\n')
        # The fake boot service's main process is this test process: in t3code.service, as systemd runs the
        # launcher (handoff.in_unit). A pid with no file here is not in this /proc.
        handoff.CGROUP_OF = self.path('proc/{pid}/cgroup')
        self.in_unit(os.getpid())
        # No SSH connections to the T3 port unless a test writes some (the machine's own would count otherwise);
        # strays: only a process given a cgroup file here can be one (any other is "cannot be placed").
        strays.NET_TCP = (self.write('net/tcp', TCP_HEAD), self.write('net/tcp6', TCP_HEAD))

    def in_unit(self, pid, unit=osadapter.UNIT):
        """Process `pid` runs in `unit` as this /proc shows it (handoff.in_unit); unit None: not in this /proc."""
        path = self.path(f'proc/{pid}/cgroup')
        if unit is None:
            if os.path.exists(path):
                os.unlink(path)
            return
        self.write(f'proc/{pid}/cgroup', f'0::/user.slice/user-1000.slice/user@1000.service/app.slice/{unit}\n')

    def path(self, rel):
        return os.path.join(self.root, rel)

    def write(self, rel, text, mode=0o644):
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb' if isinstance(text, bytes) else 'w') as f:
            f.write(text)
        os.chmod(p, mode)
        return p

    def close(self):
        self.launcher_stopped()
        if self.server is not None:
            kill(self.server)
            self.server = None
        for stray in self.strays:
            kill(stray)
        for held in [h for h in HOLDERS if h[1].args[-1].startswith(self.root + os.sep)]:
            kill(held[1])
            HOLDERS.remove(held)
        for pid in [int(p) for p in os.listdir('/proc') if p.isdigit()]:  # holders a kit run in a subprocess left
            try:
                with open(f'/proc/{pid}/cmdline', 'rb') as f:
                    argv = f.read().decode(errors='replace').split('\0')[:-1]
            except OSError:
                continue
            if argv[-3:-1] == ['hold', '--home'] and argv[-1].startswith(self.root + os.sep):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        (config.MACHINE_FILE, config.MACHINE_OWNER, osadapter.SYSTEMCTL, osadapter.SYSTEMD_RUN,
         osadapter.CGROUP_FILE, path, handoff.CGROUP_OF, strays.NET_TCP, live.fork_report) = self._saved
        os.environ['PATH'] = path or ''
        self._stop_listening()
        shutil.rmtree(self.root, ignore_errors=True)

    def listen(self, host=None, says=None):
        """The HTTP listener of the fake servers spawned from now on, on a free port of `host` (None: 127.0.0.1, and
        the runtime record names no host). This process answers; a fake server inherits the socket, so it is that
        server's own listener as /proc shows it.

        On another IPv4 address (127.0.0.2) the port is held on 127.0.0.1 too, as tests ask or listen on loopback at
        the same port (#2513): the kernel picks a port free on `host` only, so it can be taken on 127.0.0.1. The hold
        is bound, not listening: loopback refuses, no other socket takes the port, and `listener` can still bind it
        (both reuse the address)."""
        self._stop_listening()
        self.host = host
        for _ in range(100):
            self.http = listener(host or '127.0.0.1', says, barrier=self.barrier)
            self.http.web = self.web_file
            self.port = self.http.server_address[1]
            if not host or ':' in host or host in ('127.0.0.1', '0.0.0.0'):
                return
            try:
                self.loopback_hold = bound('127.0.0.1', self.port)
                return
            except OSError:  # taken on 127.0.0.1: pick another port
                self._stop_listening()
        raise RuntimeError(f'no port free on both {host} and 127.0.0.1 in 100 picks')

    def web_file(self, path):
        """What the running server's web folder holds at `path`, as apps/server/src/fork/liveWeb.ts picks the folder:
        the linked one while it is newer than the server and has the same contracts. None: no such file."""
        with open(self.path('home/runtime/service-state.json')) as f:
            version = json.load(f)['activeVersion']
        own, link = self.path(f'home/runtime/versions/{version}/client'), self.path('home/runtime/web-live')

        def read(folder, name):
            try:
                with open(os.path.join(folder, name), 'rb') as f:
                    return f.read()
            except OSError:
                return None
        at = os.path.realpath(link)
        fits = (self.serves_link and os.path.isdir(at)
                and live.compare_versions(os.path.basename(os.path.dirname(at)), version) > 0
                and read(at, 'contracts.sha256') == read(own, 'contracts.sha256') is not None)
        return read(at if fits else own, 'index.html' if path == '/' else path[1:])

    def _stop_listening(self):
        if self.http is not None:
            self.http.shutdown()
            self.http.server_close()
        if self.loopback_hold is not None:
            self.loopback_hold.close()
        self.http = self.loopback_hold = None

    # --- the pieces; each test changes what it needs afterwards ---
    def standard(self, version=LIVE, target=TARGET):
        self.config(targetVersion=target)
        self.t3_home(version)
        self.unit()
        self.stage_release(target)
        self.set_report(report(version=target))
        return self

    def config(self, **golive):
        section = {'home': self.home, 'targetVersion': TARGET, 'stageDir': self.stage, 'backupDir': self.backups,
                   'stateDir': self.state, 'freeFloorMb': 1, **golive}
        self.write('etc/machine.json', json.dumps({'version': 1, 'golive': {k: v for k, v in section.items()
                                                                             if v is not None}}))
        os.chmod(self.path('etc'), 0o755)

    def t3_home(self, version=LIVE):
        if self.server is not None:
            kill(self.server)
        runtime = self.write(f'home/runtime/versions/{version}/t3', open(shutil.which('sleep', path='/usr/bin:/bin'),
                                                                          'rb').read(), mode=0o755)
        self.write(f'home/runtime/versions/{version}/.install-complete', version)
        self.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': version}))
        self.write('home/userdata/statev2.sqlite', b'SQLite format 3\0' + b'x' * 4096)
        self.write('home/userdata/statev2.sqlite-wal', b'w' * 1024)
        self.write('home/userdata/settings.json', '{}')
        self.spawn_server(version)

    def spawn_server(self, version=LIVE):
        """The fake server of `version`: a child of this test process (the unit's MainPID), with its runtime file."""
        runtime = self.path(f'home/runtime/versions/{version}/t3')
        if self.server is not None:
            kill(self.server)  # reap the one the fake stop killed
        self.server = subprocess.Popen([runtime, '600'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True,
                                       pass_fds=(self.http.fileno(),))
        self.runtime_file(pid=self.server.pid, serverVersion=version)
        self.launcher_stopped()
        if LAUNCHER_SERVES and handoff.takes_serving_lock(version):  # its launcher claimed the lock first
            fd = os.open(self.path('home/runtime/service-serving.lock'), os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a POSIX lock, as SQLite's
            self.serving = fd

    def spawn_stray(self, args=None, env=None):
        """A `serve` on this home outside the boot service, as a desktop app's SSH launch starts one: its argv
        names `serve --base-dir <home>` (or `args`), its cgroup a login session."""
        script = self.write('stray-serve.py', 'import time\ntime.sleep(600)\n')
        args = ['serve', '--base-dir', self.home] if args is None else args
        proc = subprocess.Popen([sys.executable, script, *args], stdin=subprocess.DEVNULL, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.strays.append(proc)
        self.in_unit(proc.pid, 'session-9.scope')
        return proc

    def launcher_stopped(self):
        """The fake launcher lets go of the serving lock (the service stopped)."""
        if self.serving is not None:
            os.close(self.serving)
            self.serving = None

    def runtime_file(self, **fields):
        self.write('home/userdata/server-runtime.json', json.dumps({
            'version': 1, 'port': self.port, 'origin': f'http://127.0.0.1:{self.port}', 'ownerId': 'x',
            'startedAt': '2026-01-01T00:00:00Z', **({'host': self.host} if self.host else {}), **fields}))

    def unit(self, home=None, **props):
        unit_path = self.write('units/t3code.service',
                               f'[Service]\nEnvironment=T3CODE_HOME="{home or self.home}"\nExecStart=/x\n')
        self.service(**{'LoadState': 'loaded', 'ActiveState': 'active', 'UnitFileState': 'enabled',
                        'FragmentPath': unit_path, 'MainPID': os.getpid(), **props})

    def service(self, **props):
        self.write('service.json', json.dumps(props))

    def stage_release(self, version=TARGET, files=None):
        stem = f't3-{version}-{live.platform_key()}'
        files = files or {'t3': STUB_T3.format(python=sys.executable), 'lib/runtime.txt': 'runtime data'}
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w:gz') as tar:
            for rel, text in files.items():
                data = text if isinstance(text, bytes) else text.encode()
                info = tarfile.TarInfo(f'{stem}/{rel}')
                info.size, info.mode = len(data), 0o755 if rel == 't3' else 0o644
                tar.addfile(info, io.BytesIO(data))
        archive = buf.getvalue()
        self.write(f'stage/{stem}.tar.gz', archive)
        self.write('stage/SHA256SUMS', f'{hashlib.sha256(archive).hexdigest()}  {stem}.tar.gz\n')
        for rel, text in files.items():
            self.write(f'stage/{version}/{rel}', text, mode=0o755 if rel == 't3' else 0o644)

    def set_report(self, value, prefix=''):
        self.write('stub-report.txt', prefix + (json.dumps(value, indent=2) if isinstance(value, dict) else value))

    def set_live_report(self, value):
        """What the home's own runtime builds report (the live fork build's `__fork-report`); None: they have none
        (a `sleep` copy fails, as an older build without this report version would)."""
        if value is None:
            os.remove(self.path('stub-live-report.txt'))
        else:
            self.write('stub-live-report.txt', json.dumps(value, indent=2) if isinstance(value, dict) else value)

    def _fork_report(self, binary, home, run=None):
        real = self._saved[-1]
        runtimes = os.path.join(self.home, 'runtime', 'versions') + os.sep
        if os.path.realpath(binary).startswith(runtimes) and os.path.exists(self.path('stub-live-report.txt')):
            return real(self.path('bin/t3-live-stub'), home)
        return real(binary, home)

    # --- what happened ---
    def calls(self, name):
        try:
            with open(self.path(name)) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def snapshot(self, top=None):
        """Every file and folder under the T3 home: bytes hash (a link: where it leads), size, mtime, mode."""
        out = {}
        top = top or self.home
        for d, dirs, names in os.walk(top):
            for n in dirs + names:
                p = os.path.join(d, n)
                st = os.lstat(p)
                digest = hashlib.sha256(open(p, 'rb').read()).hexdigest() if os.path.isfile(p) else None
                digest = os.readlink(p) if os.path.islink(p) else digest
                out[os.path.relpath(p, top)] = (digest, st.st_size, st.st_mtime_ns, st.st_mode)
        return out


class FakeAdapter(osadapter.SystemdUser):
    """The systemd adapter with stop, start and run_detached faked on the test machine (service() still reads the
    stub systemctl): stop kills the fake server and marks the unit inactive; start spawns a new one of the version
    in the home's service state (needs `machine`: only the test process can be its parent). Calls are recorded in
    fake-adapter-calls.jsonl; `on` maps a call name to a function run after it (a test's kill or failure)."""

    def __init__(self, root, machine=None, on=None):
        self.root, self.machine, self.on = root, machine, on or {}
        self.guard_up, self.guard_alive = True, True  # a detached guard logs that it waits, and keeps running
        self.holder_up = True  # a detached holder (`hold`) really runs: False, as if systemd-run had failed

    def _svc(self, **props):
        path = os.path.join(self.root, 'service.json')
        with open(path) as f:
            svc = json.load(f)
        svc.update(props)
        with open(path, 'w') as f:
            json.dump(svc, f)

    def _record(self, *call):
        with open(os.path.join(self.root, 'fake-adapter-calls.jsonl'), 'a') as f:
            f.write(json.dumps(call) + '\n')
        if call[0] in self.on:
            self.on[call[0]](*call[1:])

    def stop(self):
        try:
            with open(os.path.join(self.root, 'home/userdata/server-runtime.json')) as f:
                os.kill(json.load(f)['pid'], signal.SIGKILL)
        except (OSError, ValueError, KeyError):
            pass
        if self.machine is not None:
            self.machine.launcher_stopped()
            if self.machine.server is not None:
                self.machine.server.wait()
        self._svc(ActiveState='inactive', MainPID=0)
        self._record('stop')

    def start(self):
        with open(os.path.join(self.root, 'home/runtime/service-state.json')) as f:
            version = json.load(f)['activeVersion']
        if self.machine is not None:
            self.machine.spawn_server(version)
        self._svc(ActiveState='active', MainPID=os.getpid())
        self._record('start')

    def run_detached(self, unit, argv, guard_after_seconds=None, guard_argv=None, properties=()):
        if not osadapter._UNIT_NAME.match(unit):
            raise osadapter.AdapterError(f'not a safe unit name: {unit!r}')
        self._record('run_detached', unit, argv, *([guard_after_seconds, guard_argv] if guard_argv else []),
                     *([list(properties)] if properties else []))
        if argv[1:2] == ['hold']:  # the holder: one unit of a name at a time, as systemd-run
            if any(u == unit and p.poll() is None for u, p in HOLDERS):
                raise osadapter.AdapterError(f'systemd-run: Unit {unit}.service was already loaded or has a fragment')
            if not self.holder_up:
                raise osadapter.AdapterError('systemd-run: Failed to start transient service unit')
            HOLDERS.append((unit, subprocess.Popen([sys.executable, '-I', '-c', HOLDER, *argv[1:]],
                                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                   stderr=subprocess.DEVNULL, start_new_session=True)))
        if self.guard_up and argv[1:3] in (['guard', '--run'], ['switch-guard', '--run']):  # copy's guard; switch's
            from golive import coldcopy
            run_id = argv[argv.index('--run') + 1]
            coldcopy._guard_log(os.path.join(self.root, 'kit-state'), {'run': run_id, 'waiting': True})

    def unit_active(self, unit):
        if unit.startswith('t3-golive-hold-'):
            return any(u == unit and p.poll() is None for u, p in HOLDERS)
        return self.guard_alive


class PreStopFailures:
    """The same recovery contract for copy and switch, before either attempts a stop."""

    def check_failure(self, detail, calls, retry=False):
        from golive import barrier, journal

        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assertRegex(run['end']['detail'], detail)
        self.assertEqual([c for c in self.calls() if c != 'run_detached'], calls)
        self.assertEqual(barrier.needs_lift(run), retry)
        self.assertEqual(self.barrier.barrier is not None, retry)
        self.assertIsNotNone(journal.unfinished(self.m.state))

    def guards_twice(self, check_marker=False):
        from golive import coldcopy, pause, switch

        run = self.last_run()
        for _ in range(2):
            if run['command'] == 'copy':
                coldcopy.guard(config.load(), self.adapter, run['id'])
            else:
                switch.guard(config.load(), self.adapter, run['id'], False, say=self.said.append)
            if check_marker:
                self.assertIsNone(pause.read(self.m.state))

    def fail_step(self, names, phase, message):
        from golive import journal

        append = journal.Run._append

        def fail(run, event, **fields):
            if fields.get('step') in names and fields.get('phase') == phase:
                raise OSError(message)
            append(run, event, **fields)

        return mock.patch.object(journal.Run, '_append', fail)

    def test_revocation_during_the_last_probe_prevents_the_stop(self):
        from golive import coldcopy, handoff, journal, pause

        probe = handoff.handover_blind

        def revoke(*args, **kwargs):
            result = probe(*args, **kwargs)
            if self.barrier.barrier:
                self.barrier.barrier = None
            return result

        with (
            mock.patch.object(handoff, 'handover_blind', revoke),
            mock.patch.object(coldcopy, 'open_gap', return_value='gap opened too early') as gap,
            self.assertRaisesRegex(journal.Refused, 'barrier is not up'),
        ):
            self.update()
        gap.assert_not_called()
        self.assertEqual(self.last_run()['end']['result'], 'refused')
        self.assertEqual([c for c in self.calls() if c != 'run_detached'], ['raise', 'pre', 'post'])
        self.assertIsNone(pause.read(self.m.state))

    def test_watch_interrupt_keeps_the_previous_runs_marker(self):
        from golive import pause

        with pause.hooks_lock(self.m.state):
            pause.mark(self.m.state, 't3-golive switch', 'previous', runId='previous')
        previous = pause.read(self.m.state)
        with mock.patch.object(strays, 'Watch', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.update()
        self.guards_twice()
        self.assertEqual(pause.read(self.m.state), previous)
        self.assertEqual([c for c in self.calls() if c != 'run_detached'], ['raise', 'pre', 'lift'])

    def test_interrupt_entering_stop_without_pre_hooks_closes_watch_and_keeps_replacement(self):
        from golive import journal, pause

        self.configure(preHooks=[])
        append = journal.Run._append

        def interrupt_after_write(run, event, **fields):
            append(run, event, **fields)
            if fields.get('step') in ('stop-service', 'stopping') and fields.get('phase') == 'started':
                raise interrupt

        def replacement(*args):
            with pause.hooks_lock(self.m.state):
                pause.mark(self.m.state, 't3-golive copy', 'replacement', runId='other')
            return watch

        watch = mock.Mock()
        watch.close.side_effect = OSError('closing')
        interrupt = SystemExit('interrupted')
        with (
            mock.patch.object(strays, 'Watch', replacement),
            mock.patch.object(journal.Run, '_append', interrupt_after_write),
            self.assertRaises(SystemExit) as caught,
        ):
            self.update()
        self.assertIs(caught.exception, interrupt)
        watch.close.assert_called_once_with()
        self.guards_twice()
        self.assertEqual(pause.read(self.m.state)['runId'], 'other')
        self.assertEqual([c for c in self.calls() if c != 'run_detached'], ['raise', 'lift'])

    def test_interrupt_after_marker_replace_never_resumes_jobs(self):
        from golive import pause

        with (
            mock.patch.object(pause, '_fsync_dir', side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.update()
        self.assertEqual(pause.read(self.m.state)['runId'], self.last_run()['id'])
        self.guards_twice()
        self.assertIsNone(pause.read(self.m.state))
        self.assertEqual([c for c in self.calls() if c != 'run_detached'], ['raise', 'lift'])

    def test_marker_only_survives_failure_to_start_post_cleanup(self):
        from golive import pause

        with (
            mock.patch.object(pause, '_fsync_dir', side_effect=OSError('mark sync')),
            self.fail_step({'post-hooks'}, 'started', 'post journal'),
            self.assertRaisesRegex(OSError, 'mark sync'),
        ):
            self.update()
        self.check_failure('mark sync.*post journal', ['raise', 'lift'])
        self.check_marker_only_recovery()

    def check_marker_only_recovery(self):
        from golive import pause

        self.assertEqual(pause.read(self.m.state)['runId'], self.last_run()['id'])
        self.guards_twice(check_marker=True)
        self.assertNotIn('post', self.calls())
        hook = mock.Mock(return_value=(0, 'post', ''))
        self.assertEqual(pause.main(mock.Mock(command='resume'), config.load(), hook, None, out=io.StringIO()), 0)
        hook.assert_not_called()

    def test_guard_retries_marker_removal_without_starting_jobs_that_never_paused(self):
        from golive import pause

        with (
            mock.patch.object(pause, '_fsync_dir', side_effect=OSError('mark sync')),
            mock.patch.object(pause, 'unmark', side_effect=OSError('unlink failed')),
            self.assertRaisesRegex(OSError, 'mark sync'),
        ):
            self.update()
        self.check_failure('mark sync.*unlink failed', ['raise', 'lift'])
        self.check_marker_only_recovery()

    def test_interrupted_cleanup_keeps_a_replacement_marker(self):
        from golive import pause

        with (
            mock.patch.object(pause, '_fsync_dir', side_effect=OSError('mark sync')),
            mock.patch.object(pause, 'hooks_lock', side_effect=[pause.hooks_lock(self.m.state), KeyboardInterrupt]),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.update()
        with pause.hooks_lock(self.m.state):
            pause.unmark(self.m.state)
            pause.mark(self.m.state, 't3-golive copy', 'replacement', runId='another')
        self.guards_twice()
        self.assertNotIn('post', self.calls())
        self.assertEqual(pause.read(self.m.state)['runId'], 'another')

    def test_dead_guard_leaves_a_previous_pause_alone(self):
        from golive import journal, pause

        with pause.hooks_lock(self.m.state):
            pause.mark(self.m.state, 't3-golive copy', 'previous')
        previous = pause.read(self.m.state)
        self.adapter.guard_alive = False
        with self.assertRaisesRegex(journal.Refused, 'guard .*not running'):
            self.update()
        self.guards_twice()
        self.assertEqual(pause.read(self.m.state), previous)
        self.assertEqual([c for c in self.calls() if c != 'run_detached'], ['raise', 'pre', 'lift'])

    def test_no_pre_hooks_means_no_jobs_to_resume_on_refusal(self):
        from golive import journal

        self.configure(preHooks=[])
        self.adapter.guard_alive = False
        with self.assertRaisesRegex(journal.Refused, 'guard .*not running'):
            self.update()
        self.guards_twice()
        self.assertEqual([c for c in self.calls() if c != 'run_detached'], ['raise', 'lift'])

    def test_watch_error_and_failed_lift_keep_both_errors_and_resume_jobs(self):
        from golive import barrier, pause

        with (
            mock.patch.object(strays, 'Watch', side_effect=OSError('watch setup')),
            mock.patch.object(barrier, 'release', side_effect=OSError('no lift')),
            self.assertRaisesRegex(OSError, 'watch setup'),
        ):
            self.update()
        self.check_failure('watch setup.*no lift', ['raise', 'pre', 'post'], retry=True)
        self.guards_twice()
        self.assertIsNone(pause.read(self.m.state))
        self.assertEqual(self.calls().count('lift'), 1)
        self.assertEqual(self.calls().count('post'), 1)

    def test_stop_step_entry_failure_closes_watch_and_undoes_both_pauses(self):
        with (
            mock.patch.object(strays, 'Watch') as watch,
            self.fail_step({'stop-service', 'stopping'}, 'started', 'stop journal'),
            self.assertRaisesRegex(OSError, 'stop journal'),
        ):
            self.update()
        watch.return_value.close.assert_called_once_with()
        self.check_failure('stop journal', ['raise', 'pre', 'post', 'lift'])

    def check_lift_journal_failure(self, phase):
        from golive import barrier

        self.adapter.guard_alive = False
        with (
            self.fail_step({'barrier-lift'}, phase, 'lift journal'),
            mock.patch.object(barrier, 'release', wraps=barrier.release) as lift,
            self.assertRaisesRegex(RuntimeError, 'guard .*not running.*lift journal'),
        ):
            self.update()
        lift.assert_called_once()
        run = self.last_run()
        self.assertEqual(lift.call_args.args[-1], run['id'])
        self.assertTrue(barrier.needs_lift(run))
        self.assertIsNone(self.barrier.barrier)
        self.guards_twice()
        self.assertEqual([c for c in self.calls() if c != 'run_detached'], ['raise', 'pre', 'post', 'lift'])

    def test_unreadable_journal_after_post_cannot_strand_the_barrier(self):
        from golive import journal

        self.adapter.guard_alive = False
        append, read = journal.Run._append, journal.read
        fail_next = False

        def after_post(run, event, **fields):
            nonlocal fail_next
            append(run, event, **fields)
            if (fields.get('step'), fields.get('phase')) == ('post-hooks', 'done'):
                fail_next = True

        def reread(state):
            nonlocal fail_next
            if fail_next:
                fail_next = False
                raise OSError('journal read')
            return read(state)

        with (
            mock.patch.object(journal.Run, '_append', after_post),
            mock.patch.object(journal, 'read', reread),
            self.assertRaisesRegex(RuntimeError, 'guard .*not running.*journal read'),
        ):
            self.update()
        self.assertIsNone(self.barrier.barrier)
        self.guards_twice()
        self.assertEqual(self.calls().count('lift'), 1)

    def test_failed_lift_record_does_not_authorize_another_barrier(self):
        from golive import coldcopy

        def changed(_home):
            self.barrier.barrier['by'] += ' another owner'
            raise OSError('last check')

        with (
            mock.patch.object(coldcopy, 'open_gap', side_effect=changed),
            self.fail_step({'barrier-lift'}, 'started', 'lift journal'),
            self.assertRaisesRegex(OSError, 'last check'),
        ):
            self.update()
        self.check_failure('last check.*lift journal', ['raise', 'pre', 'post'], retry=True)
        self.guards_twice()
        self.assertNotIn('lift', self.calls())

    def test_lift_start_failure_still_releases_with_a_dead_guard(self):
        self.check_lift_journal_failure('started')

    def test_lift_done_failure_never_releases_twice(self):
        self.check_lift_journal_failure('done')

    def test_marker_sync_before_the_first_hook(self):
        from golive import pause

        self.adapter.guard_alive = False
        with (
            mock.patch.object(pause, '_fsync_dir', side_effect=[OSError('mark sync'), None]),
            self.assertRaisesRegex(OSError, 'mark sync'),
        ):
            self.update()
        self.check_failure('mark sync', ['raise', 'lift'])
        self.assertIsNone(pause.read(self.m.state))

    def test_final_check_error_undoes_the_pause_once(self):
        from golive import coldcopy, pause

        with (
            mock.patch.object(coldcopy, 'open_gap', side_effect=OSError('last check')),
            self.assertRaisesRegex(OSError, 'last check'),
        ):
            self.update()
        self.check_failure('last check', ['raise', 'pre', 'post', 'lift'])
        self.assertIsNone(pause.read(self.m.state))

    def test_final_check_error_with_failed_cleanup_and_lift(self):
        from golive import barrier, coldcopy, pause

        with (
            mock.patch.object(coldcopy, 'open_gap', side_effect=OSError('last check')),
            mock.patch.object(pause, 'unmark', side_effect=OSError('cannot unlink')),
            mock.patch.object(barrier, 'release', side_effect=OSError('no lift')) as lift,
            self.assertRaisesRegex(OSError, 'last check'),
        ):
            self.update()
        run = self.last_run()
        lift.assert_called_once()
        self.assertEqual(lift.call_args.args[-1], run['id'])
        self.check_failure('last check.*cannot unlink.*no lift', ['raise', 'pre', 'post'], retry=True)
        self.assertEqual(pause.read(self.m.state)['by'], f't3-golive {run["command"]}')

    def check_prior_pause(self, owner):
        from golive import coldcopy, pause

        with pause.hooks_lock(self.m.state):
            pause.mark(self.m.state, owner, 'previous pause')
        previous = pause.read(self.m.state)
        with (
            mock.patch.object(coldcopy, 'open_gap', side_effect=OSError('last check')),
            self.assertRaisesRegex(OSError, 'last check'),
        ):
            self.update()
        self.check_failure('last check', ['raise', 'pre', 'lift'])
        self.assertEqual(pause.read(self.m.state), previous)

    def test_failure_does_not_take_over_an_earlier_runs_marker(self):
        self.check_prior_pause('t3-golive copy')

    def test_a_held_pause_survives_a_raised_check(self):
        from golive import pause

        self.check_prior_pause(pause.BY)


class FakeBarrier:
    """The update barrier of the live T3 (barrier.py): what its routes answer, and the calls in the adapter's
    log. It outlives the fake server, as the real one's marker does. busy(): the runs not paused, asked while it is up."""

    def __init__(self, machine):
        self.machine, self.barrier, self.busy, self.refuse = machine, None, lambda: [], None
        self.raised = []  # each raise's body
        self.ended = None  # (body) -> whether that work ended; None: a build older than the question
        self.cannot_tell = None  # why it can never read paused; ended() may answer such a text too
        self.only_in_use = False  # what is busy is a terminal used a moment ago
        self.token = b'\xfb\xff token'
        machine.write('home/userdata/secrets/update-barrier-token.bin', self.token)
        machine.barrier = self
        machine.listen(machine.host)

    def raise_as(self, by):
        self.barrier = {'by': by, 'targetVersion': TARGET, 'raisedAt': '2026-12-27T00:00:00.000Z'}

    def answer(self, method, path, headers, body):
        if headers.get('authorization') != 'Bearer ' + base64.urlsafe_b64encode(self.token).decode().rstrip('='):
            return 401, {'error': 'update barrier token missing or wrong'}
        if (method, path) == ('GET', ''):
            busy = self.busy() if self.barrier else []
            return 200, {'raised': self.barrier is not None, 'barrier': self.barrier, 'startingWork': 0,
                         'paused': self.barrier is not None and not busy and not self.cannot_tell,
                         'notPaused': busy, 'cannotTell': self.barrier and self.cannot_tell,
                         'onlyInUse': bool(busy) and self.only_in_use}
        if path == '/ended' and self.ended is None:
            return 404, None
        self._log(path[1:])
        if path == '/raise':
            self.raised.append(body)
        if path == '/ended':
            said = self.ended(body)
            return 200, {'ended': None, 'cannotTell': said} if isinstance(said, str) else {'ended': said}
        if self.refuse:
            return 409, {'state': 'refused', 'reason': self.refuse}
        was = self.barrier
        if path == '/raise':
            if was is None:
                self.raise_as(body['by'])
            return 200, {'state': 'raised', 'alreadyRaised': was is not None, 'barrier': self.barrier}
        self.barrier = None
        return 200, {'state': 'none'} if was is None else {'state': 'lifted', 'heldRuns': [], 'runs': [
            {'threadId': 't', 'runId': 'r1', 'outcome': 'continues'}]}

    def _log(self, call):
        with open(self.machine.path('fake-adapter-calls.jsonl'), 'a') as f:
            f.write(json.dumps([call]) + '\n')


class Answers(http.server.BaseHTTPRequestHandler):
    def _barrier(self, method):
        path = self.path.removeprefix('/api/fork/update-barrier')
        if path == self.path:
            return False
        body = self.rfile.read(int(self.headers.get('content-length') or 0))
        code, said = (404, None) if self.server.barrier is None else self.server.barrier.answer(
            method, path, self.headers, json.loads(body or b'null'))
        self.send_response(code)
        self.end_headers()
        self.wfile.write(b'Not Found' if said is None else json.dumps(said).encode())
        return True

    def do_POST(self):
        self._barrier('POST')

    def do_GET(self):
        if self._barrier('GET'):
            return
        if (page := self.server.web and self.server.web(self.path)) is not None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(page)
            return
        said = self.server.says  # None: any HTTP answer counts (T3 asks for a login first)
        self.send_response(401 if said is None else 200)
        self.end_headers()
        self.wfile.write(b'' if said is None else json.dumps(said).encode())

    def log_message(self, *args):
        pass


class Listener(socketserver.TCPServer):
    allow_reuse_address = True


def listener(host, says=None, port=0, barrier=None):
    """An HTTP listener of this test process; says: the JSON it answers with."""
    cls = type('Listener6', (Listener,), {'address_family': socket.AF_INET6}) if ':' in host else Listener
    found = cls((host, port), Answers)
    found.says, found.barrier, found.web = says, barrier, None
    threading.Thread(target=found.serve_forever, args=(0.02,), daemon=True).start()
    return found


def bound(host, port):
    """A socket bound to host:port and not listening: it holds the port; a listener that reuses the address may
    still bind it."""
    sock = socket.socket()
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    return sock


def kill(proc):
    try:
        proc.send_signal(signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()
