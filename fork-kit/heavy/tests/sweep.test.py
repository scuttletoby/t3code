"""heavy sweep on a fake host: a fake /proc, fake systemctl and docker (tests/fake_tools.py), a temporary machine
file, a fixed clock and recorded signals. No root, no systemd, no Docker; nothing on this machine is swept.

  python3 -I -B fork-kit/heavy/tests/sweep.test.py

RedCheck breaks each stop or report rule in a copy of lib/heavy_sweep.py and shows the test for that rule fails.
One test sends real signals, to a child process this test starts.
"""
import contextlib, fcntl, importlib.machinery, importlib.util, io, json, os, re, shutil, signal, subprocess, sys
import tempfile, time, types, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SWEEP = os.path.join(KIT, 'lib', 'heavy_sweep.py')
FAKE_TOOLS = os.path.join(KIT, 'tests', 'fake_tools.py')
HEAVY = os.path.join(KIT, 'bin', 'heavy')
UID = os.getuid()
CLK = os.sysconf('SC_CLK_TCK')
BTIME = 1_700_000_000
NOW = BTIME + 500_000
MANAGER, SELF, SELF_PARENT, SERVICE = 500, 999, 998, 600
CG = f'/user.slice/user-{UID}.slice/user@{UID}.service'
LABEL = 'fork-kit.heavy.owner'


def load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def load_sweep(source=None):
    if source is None:
        return load_module('heavy_sweep', SWEEP)
    mod = types.ModuleType('heavy_sweep')
    mod.__file__ = SWEEP
    exec(compile(source, SWEEP, 'exec'), mod.__dict__)
    return mod


REAL = load_sweep()


class Host:
    """A fake /proc and the state file the fake tools read."""

    def __init__(self, root):
        self.root = root
        self.proc = os.path.join(root, 'proc')
        os.makedirs(self.proc)
        with open(os.path.join(self.proc, 'stat'), 'w') as f:
            f.write(f'cpu 1 2 3\nbtime {BTIME}\n')
        self.state_path = os.path.join(root, 'state.json')
        self.state = {'proc': self.proc, 'units': {}, 'containers': []}
        self.save()
        self.ticks_later = {}
        self.full = {}                  # short container id -> full id (the sweep removes by the full id)

    def save(self):
        with open(self.state_path, 'w') as f:
            json.dump(self.state, f)

    def load(self):
        with open(self.state_path) as f:
            self.state = json.load(f)
        return self.state

    def calls(self, tool=None, verb=None):
        return [c for c in self.load().get('calls', []) if (tool is None or c[0] == tool)
                and (verb is None or verb in c)]

    def add(self, pid, ppid, comm, cmd, unit_path, age, uid=UID, cpu=0, state='S'):
        """cmd: words split on spaces, or a list (arguments with spaces). cpu: percent used during the sweep's
        one-second sample."""
        d = os.path.join(self.proc, str(pid))
        os.makedirs(d, exist_ok=True)
        start = int((NOW - BTIME - age) * CLK)
        self.write_stat(pid, comm, state, ppid, 1000, start)
        with open(os.path.join(d, 'status'), 'w') as f:
            f.write(f'Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n')
        with open(os.path.join(d, 'cmdline'), 'wb') as f:
            f.write(b'\0'.join(a.encode() for a in (cmd if isinstance(cmd, list) else cmd.split())) + b'\0')
        with open(os.path.join(d, 'cgroup'), 'w') as f:
            f.write(f'0::{unit_path}\n')
        if cpu:
            self.ticks_later[pid] = 1000 + int(cpu / 100 * CLK)
        return start

    def write_stat(self, pid, comm, state, ppid, ticks, start):
        rest = [state, ppid, pid, pid, 0, -1, 0, 0, 0, 0, 0, ticks, 0, 0, 0, 20, 0, 1, 0, start] + [0] * 30
        with open(os.path.join(self.proc, str(pid), 'stat'), 'w') as f:
            f.write(f'{pid} ({comm}) ' + ' '.join(map(str, rest)) + '\n')

    def stat(self, pid):
        with open(os.path.join(self.proc, str(pid), 'stat')) as f:
            text = f.read()
        r = text.rfind(')')
        return text[text.find('(') + 1:r], text[r + 2:].split()

    def set_start(self, pid, start):
        comm, rest = self.stat(pid)
        self.write_stat(pid, comm, rest[0], rest[1], rest[11], start)

    def apply_cpu(self):
        for pid, ticks in self.ticks_later.items():
            if self.exists(pid):
                comm, rest = self.stat(pid)
                self.write_stat(pid, comm, rest[0], rest[1], ticks, rest[19])

    def exists(self, pid):
        return os.path.isdir(os.path.join(self.proc, str(pid)))

    def kill(self, pid):
        shutil.rmtree(os.path.join(self.proc, str(pid)), ignore_errors=True)

    def container(self, cid, name, age, running=True, owner=None, image='mariadb:11', **extra):
        created = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(NOW - age)) + '.123456789Z'
        c = {'Id': (cid * 64)[:64], 'Name': '/' + name, 'Created': created, 'State': {'Running': running},
             'Config': {'Labels': {LABEL: owner} if owner else {'other': 'x'}, 'Image': image}}
        c.update(extra)
        self.state['containers'].append(c)
        self.save()
        self.full[c['Id'][:12]] = c['Id']
        return c['Id'][:12]


class SweepTests(unittest.TestCase):
    mod = REAL

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix='heavy-sweep-test-'))
        os.chmod(self.root, 0o755)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.host = Host(self.root)
        self.report = os.path.join(self.root, 'report')
        self.cfg = {'stop': True, 'minAgeSeconds': 600, 'longLivedSeconds': 7200, 'busyCpuPercent': 20,
                    'report': self.report, 'knownUnits': ['known.service'], 'knownContainers': ['dev-db'],
                    'testPatterns': ['pytest', r'\.test\.sh'], 'ignorePatterns': ['^tmux']}
        self.machine = os.path.join(self.root, 'machine.json')
        self.write_machine()
        h = self.host
        h.add(1, 0, 'systemd', '/sbin/init', '/init.scope', 400000, uid=0)
        h.add(MANAGER, 1, 'systemd', '/lib/systemd/systemd --user', f'{CG}/init.scope', 400000)
        h.add(SERVICE, MANAGER, 'node', 'node app.js', f'{CG}/app.slice/t3code.service', 300000, cpu=50)
        h.add(SELF_PARENT, SERVICE, 'sh', 'sh -c heavy sweep', f'{CG}/app.slice/t3code.service', 100)
        h.add(SELF, SELF_PARENT, 'python3', 'python3 heavy sweep', f'{CG}/app.slice/t3code.service', 1)
        h.state['units'] = {'t3code.service': {'MainPID': SERVICE, 'ActiveState': 'active'}}
        h.save()
        self.sent = []
        self.stubborn = set()
        self.before_open = None
        self.after_send = None
        self.note_dirs = tuple(os.path.join(self.root, d, 'heavy', 'labelled') for d in ('run', 'state'))
        self.shm = os.path.join(self.root, 'shm dir')       # the fake host's tmpfs (a space: mountinfo's \\040)
        self.mountinfo = os.path.join(self.root, 'mountinfo')
        with open(self.mountinfo, 'w') as f:
            f.write(f'21 1 0:20 / / rw - ext4 /dev/sda1 rw\n'
                    f'30 21 0:30 / {self.shm.replace(" ", chr(92) + "040")} rw,nosuid - tmpfs tmpfs rw\n')

    def write_machine(self, data=None):
        data = data if data is not None else {'version': 1, 'heavy': {'sweep': self.cfg}}
        with open(self.machine, 'w') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        os.chmod(self.machine, 0o644)

    def shim(self, tool):
        path = os.path.join(self.root, tool)
        with open(path, 'w') as f:
            f.write(f'#!/bin/sh\nexec "{sys.executable}" -I -B -S "{FAKE_TOOLS}" "{self.host.state_path}" {tool} "$@"\n')
        os.chmod(path, 0o755)
        return path

    def sweep(self, docker=True):
        s = self.mod.Sweep()
        s.proc, s.machine_path, s.owner_uid = self.host.proc, self.machine, UID
        s.systemctl, s.docker = self.shim('systemctl'), (self.shim('docker') if docker else '')
        s.uid, s.pid, s.clk, s.stop_grace = UID, SELF, CLK, 0.3
        s._now = lambda: NOW
        # docker-label's notes: this test's folders, never the user's (the fake host's scopes are not the real ones)
        s.note_dirs = self.note_dirs
        s.mountinfo = self.mountinfo      # never the machine's own tmpfs mounts (a real /dev/shm/.pnpm-store)
        s.pnpm = os.path.join(self.root, 'no-pnpm')       # never the user's own pnpm
        sampled = []

        def sleep(_seconds):
            if not sampled:
                sampled.append(1)
                self.host.apply_cpu()
            else:
                time.sleep(0.01)
        s._sleep = sleep

        def pidfd_open(pid):
            if self.before_open:
                self.before_open(pid)
            if not self.host.exists(pid):
                raise ProcessLookupError(pid)
            return pid

        def pidfd_send(fd, sig):
            self.sent.append((fd, signal.Signals(sig).name))
            if not (sig == signal.SIGTERM and fd in self.stubborn):
                self.host.kill(fd)
            if self.after_send:
                self.after_send(fd, sig)
        s._pidfd_open, s._pidfd_send, s._close = pidfd_open, pidfd_send, lambda fd: None
        return s

    def label_proc(self, cgroup):
        """A fake /proc for owner_value: its own cgroup (None: no cgroup v2 line) and its parent, a python3."""
        proc = os.path.join(self.root, 'label-proc')
        shutil.rmtree(proc, ignore_errors=True)
        os.makedirs(os.path.join(proc, 'self'))
        with open(os.path.join(proc, 'self', 'cgroup'), 'w') as f:
            f.write(f'0::{cgroup}\n' if cgroup is not None else '1:name=systemd:/\n')
        parent = os.path.join(proc, str(os.getppid()))
        os.makedirs(parent)
        with open(os.path.join(parent, 'stat'), 'w') as f:
            f.write(f'{os.getppid()} (python3) S 1 ' + ' '.join(['0'] * 17) + ' 4321 ' + ' '.join(['0'] * 20) + '\n')
        with open(os.path.join(parent, 'status'), 'w') as f:
            f.write(f'Name:\tpython3\nUid:\t{UID}\t{UID}\t{UID}\t{UID}\n')
        return proc

    def test_docker_label_names_the_scope_the_process_is_in(self):
        # HEAVY_SCOPE is only inherited: a process that left heavy's scope (systemd-run --scope from inside the
        # command) keeps it, yet heavy would remove its container while it still runs. Its own cgroup decides
        old = os.environ.get('HEAVY_SCOPE')
        self.addCleanup(lambda: os.environ.__setitem__('HEAVY_SCOPE', old) if old is not None
                        else os.environ.pop('HEAVY_SCOPE', None))
        os.environ['HEAVY_SCOPE'] = 'heavy-a-0a1b2c3d.scope'
        value = self.mod.owner_value(proc=self.label_proc(f'{CG}/heavy.slice/heavy-b-0a1b2c3d.scope'))
        self.assertEqual(value, f'uid={UID},scope=heavy-b-0a1b2c3d.scope')
        value = self.mod.owner_value(proc=self.label_proc(f'{CG}/app.slice/run-r0a1b2c3d.scope'))
        self.assertEqual(value, f'uid={UID},pid={os.getppid()},start=4321')
        value = self.mod.owner_value(proc=self.label_proc(None))      # the cgroup cannot be told: HEAVY_SCOPE then
        self.assertEqual(value, f'uid={UID},scope=heavy-a-0a1b2c3d.scope')

    def test_heavy_docker_must_be_an_absolute_path(self):
        # as bin/heavy: a relative HEAVY_DOCKER left in a shell would run ./<it> from whatever folder the sweep runs in
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root)
        with open('docker-here', 'w') as f:
            f.write('#!/bin/sh\nexit 0\n')
        os.chmod('docker-here', 0o755)
        old = os.environ.get('HEAVY_DOCKER')
        self.addCleanup(lambda: os.environ.__setitem__('HEAVY_DOCKER', old) if old is not None
                        else os.environ.pop('HEAVY_DOCKER', None))
        for value, want in (('docker-here', ''), (os.path.join(self.root, 'docker-here'),
                                                  os.path.join(self.root, 'docker-here'))):
            with self.subTest(value=value):
                os.environ['HEAVY_DOCKER'] = value
                self.assertEqual(self.mod.Sweep().docker_path(), want)

    def run_sweep(self, *argv, docker=True, sweep=None):
        out, err = io.StringIO(), io.StringIO()
        code = self.mod.sweep_main(list(argv), sweep=sweep or self.sweep(docker), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def orphan(self, pid, cmd, age=3 * 3600, cpu=0, unit='app.slice/t3code.service', **kw):
        first = (cmd if isinstance(cmd, list) else cmd.split())[0]
        return self.host.add(pid, MANAGER, first.rsplit('/', 1)[-1][:15], cmd, f'{CG}/{unit}', age, cpu=cpu, **kw)

    def signalled(self):
        return sorted({pid for pid, _ in self.sent})

    def nothing_stopped(self):
        self.assertEqual(self.sent, [])
        self.assertEqual(self.host.calls('systemctl', 'stop'), [])
        self.assertEqual(self.host.calls('docker', 'rm'), [])

    # ---------- processes ----------

    def test_test_shaped_busy_orphan_is_stopped_with_what_it_started(self):
        self.orphan(2001, 'python3 -m pytest tests/', age=1200, cpu=95)
        self.host.add(2002, 2001, 'sleep', 'sleep 5', f'{CG}/app.slice/t3code.service', 1)
        code, out, err = self.run_sweep()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.signalled(), [2001, 2002])
        self.assertFalse(self.host.exists(2001) or self.host.exists(2002))
        self.assertIn('2 processes stopped', out)
        self.assertIn("stopped: pid 2001 python3", out)
        self.assertIn("busy; test-shaped ('pytest')", out)
        with open(os.path.join(self.report, 'sweep.log')) as f:
            log = f.read()
        self.assertIn('stopping pid 2001', log)
        self.assertIn('result pid 2001: 2 stopped, 0 reused, 0 left', log)
        with open(os.path.join(self.report, 'last-report.txt')) as f:
            self.assertEqual(f.read(), out)

    def test_long_lived_idle_test_shaped_orphan_is_stopped(self):
        self.orphan(2001, 'bash run.test.sh', age=3 * 86400, cpu=0)
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.assertEqual(self.signalled(), [2001])
        self.assertIn('long-lived; test-shaped', out)

    def test_not_test_shaped_is_only_reported(self):
        self.orphan(2001, 'java -jar server.jar', age=3 * 3600, cpu=300)
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.nothing_stopped()
        self.assertIn('report only: pid 2001 java', out)
        self.assertIn('busy and long-lived; not test-shaped', out)
        self.assertIn('1 reported', out)

    def test_young_orphan_is_left_alone(self):
        self.orphan(2001, 'python3 -m pytest', age=300, cpu=100)
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertNotIn('2001', out)

    def test_idle_orphan_that_is_not_long_lived_is_left_alone(self):
        self.orphan(2001, 'python3 -m pytest', age=1200, cpu=5)
        self.run_sweep()
        self.nothing_stopped()

    def test_process_with_a_living_parent_is_left_alone(self):
        self.host.add(2001, SERVICE, 'python3', 'python3 -m pytest', f'{CG}/app.slice/t3code.service', 3600, cpu=99)
        self.run_sweep()
        self.nothing_stopped()

    def test_orphan_of_pid_1_counts_too(self):
        self.host.add(2001, 1, 'python3', 'python3 -m pytest', f'/user.slice/user-{UID}.slice/session-4.scope',
                      3600, cpu=99)
        self.run_sweep()
        self.assertEqual(self.signalled(), [2001])

    def test_a_units_own_main_process_is_left_alone(self):
        self.orphan(2001, 'python3 -m pytest --serve', unit='app.slice/runner.service', cpu=99)
        self.host.load()['units']['runner.service'] = {'MainPID': 2001, 'ActiveState': 'active'}
        self.host.save()
        self.run_sweep()
        self.nothing_stopped()

    def test_known_unit_is_left_alone(self):
        self.orphan(2001, 'python3 -m pytest', unit='app.slice/known.service', cpu=99)
        self.run_sweep()
        self.nothing_stopped()

    def test_ignore_pattern_is_left_alone_and_not_reported(self):
        self.orphan(2001, 'tmux new -d pytest', cpu=99)
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertNotIn('2001', out)

    def test_other_users_and_zombies_are_left_alone(self):
        self.orphan(2001, 'python3 -m pytest', cpu=99, uid=UID + 1)
        self.orphan(2002, 'python3 -m pytest', cpu=0, state='Z')
        self.run_sweep()
        self.nothing_stopped()

    def test_never_stops_itself_or_what_started_it(self):
        self.host.add(SELF_PARENT, MANAGER, 'bash', 'bash sweep.test.sh', f'{CG}/app.slice/t3code.service',
                      3 * 3600, cpu=90)
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertNotIn(f'pid {SELF_PARENT}', out)

    def test_stubborn_process_gets_kill_after_the_grace_time(self):
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        self.stubborn.add(2001)
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.assertEqual(self.sent, [(2001, 'SIGTERM'), (2001, 'SIGKILL')])

    def test_pid_reused_before_the_stop_is_not_signalled(self):
        start = self.orphan(2001, 'python3 -m pytest', cpu=99)

        def reuse(pid):
            if pid == 2001:
                self.host.set_start(2001, start + 500)     # another process got the pid
        self.before_open = reuse
        code, out, _ = self.run_sweep()
        self.assertEqual(self.sent, [])
        self.assertTrue(self.host.exists(2001))
        self.assertIn('1 pids now belong to another process, left alone', out)

    # ---------- what is never stopped: sessions, a live heavy, another unit; only the own command is matched ----------

    def test_session_leaders_and_multiplexers_are_never_stopped(self):
        # #183 security F2: `tmux new -d python3 a.test.py` leaves a tmux server whose command line names a test;
        # it hosts other sessions. Left alone by the code itself (no ignore pattern here), and nothing inside it.
        self.cfg.update(ignorePatterns=[], testPatterns=['pytest', r'\.test\.(py|sh)'])
        self.write_machine()
        h = self.host
        h.add(3001, MANAGER, 'tmux: server', 'tmux new -d -s t python3 a.test.py', f'{CG}/tmux-spawn-1.scope',
              3 * 3600, cpu=90)
        h.add(3002, 3001, 'bash', '-bash', f'{CG}/tmux-spawn-2.scope', 3000)
        h.add(3003, 3002, 'python3', 'python3 a.test.py', f'{CG}/tmux-spawn-2.scope', 3000, cpu=99)
        h.add(3010, MANAGER, 'screen', 'screen -dmS s pytest', f'{CG}/app.slice/t3code.service', 3 * 3600, cpu=90)
        h.add(3020, MANAGER, 'SCREEN', 'SCREEN -dmS x bash run.test.sh', f'{CG}/app.slice/t3code.service', 3 * 3600)
        h.add(3021, 3020, 'bash', 'bash run.test.sh', f'{CG}/app.slice/t3code.service', 3 * 3600, cpu=90)
        h.add(3030, MANAGER, 'bash', '-bash', f'{CG}/app.slice/t3code.service', 3 * 86400, cpu=90)
        h.add(3040, MANAGER, 'zsh', 'zsh -i', f'{CG}/app.slice/t3code.service', 3 * 86400, cpu=90)
        h.add(3050, MANAGER, 'sshd', 'sshd: me@pts/0', f'{CG}/app.slice/t3code.service', 3 * 86400, cpu=90)
        h.add(3060, 1, 'zellij', 'zellij --session a.test.py', f'/user.slice/user-{UID}.slice/session-4.scope',
              3 * 86400, cpu=90)
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.nothing_stopped()
        for pid in (3001, 3002, 3003, 3010, 3020, 3021, 3030, 3040, 3050, 3060):
            self.assertNotIn(f'pid {pid}', out)

    def test_default_ignore_patterns(self):
        del self.cfg['ignorePatterns']
        self.write_machine()
        cfg = self.sweep().settings()
        self.assertEqual(cfg['ignorePatterns'], list(self.mod.DEFAULT_IGNORE))
        for line in ('tmux new -d pytest', 'tmux: server', 'screen -dmS x', 'SCREEN -dmS x', '-bash', '-zsh'):
            self.assertTrue(any(re.search(r, line) for r in cfg['ignorePatterns']), line)
        for line in ('python3 -m pytest', 'tmuxinator x', 'bash run.test.sh'):
            self.assertFalse(any(re.search(r, line) for r in cfg['ignorePatterns']), line)

    def test_only_the_own_command_is_test_shaped_never_its_arguments(self):
        self.cfg.update(testPatterns=['(^|[ /])pytest( |$)', r'\.test\.(py|sh|cjs)( |$)', 'GradleWorkerMain( |$)'])
        self.write_machine()
        self.orphan(2001, ['claude', '-p', 'fix tests/a.test.py then run pytest'], cpu=90)   # a prompt names a test
        self.orphan(2002, 'python3 -I tool.py --then pytest', cpu=90)
        self.orphan(2003, 'vim tests/a.test.py', cpu=90)
        self.orphan(2011, 'python3 -I -B -m pytest -x', cpu=90)
        self.orphan(2012, 'timeout -s KILL 600 python3 a.test.py --fast', cpu=90)
        self.orphan(2013, 'java -Xmx1g -cp g.jar worker.org.gradle.process.internal.worker.GradleWorkerMain 3',
                    cpu=90)
        self.orphan(2014, ['bash', '-c', 'cd x && pytest -q'], cpu=90)
        self.orphan(2015, 'node --test web/x.test.cjs', cpu=90)
        code, out, _ = self.run_sweep()
        self.assertEqual(self.signalled(), [2011, 2012, 2013, 2014, 2015], out)
        for pid in (2001, 2002, 2003):
            self.assertIn(f'report only: pid {pid}', out)

    def test_own_command(self):
        own = self.mod.own_command
        self.assertEqual(own(['python3', '-I', '-B', '-m', 'pytest', '-x']), ['python3', '-m', 'pytest'])
        self.assertEqual(own(['/usr/bin/python3', '-W', 'error', 'a.test.py', 'b']), ['/usr/bin/python3', 'a.test.py'])
        self.assertEqual(own(['timeout', '-s', 'KILL', '600', 'python3', 'a.test.py', '--token=x']),
                         ['timeout', 'python3', 'a.test.py'])
        self.assertEqual(own(['env', 'A=1', '-u', 'B', 'nohup', 'pytest', '-x']), ['env', 'nohup', 'pytest'])
        self.assertEqual(own(['bash', '-e', '-c', 'pytest -x', 'arg0']), ['bash', '-c', 'pytest -x'])
        self.assertEqual(own(['bash', '-o', 'pipefail', 'run.test.sh', 'x']), ['bash', 'run.test.sh'])
        self.assertEqual(own(['java', '-cp', 'a.jar', '-Dx=1', 'Main', 'pytest']), ['java', 'Main'])
        self.assertEqual(own(['java', '-jar', 'server.jar', 'nogui']), ['java', '-jar', 'server.jar'])
        self.assertEqual(own(['node', '--require', 'ts-node', 'x.js', 'y']), ['node', 'x.js'])
        self.assertEqual(own(['node', '-e', 'run()', 'x']), ['node', '-e', 'run()'])
        self.assertEqual(own(['perl', '-I', 'lib', 't/a.t']), ['perl', 't/a.t'])
        self.assertEqual(own(['claude', '-p', 'run pytest']), ['claude'])
        self.assertEqual(own(['tmux', 'new', 'pytest']), ['tmux'])
        self.assertEqual(own(['bash']), ['bash'])
        self.assertEqual(own([]), [])
        self.assertEqual(own(['timeout', '60', 'bash', '-c', 'pytest -x --pw=a'], shown=True),
                         ['timeout', 'bash', '-c', '[pytest ... 16 chars]'])
        self.assertEqual(own(['bash', '-c', 'pytest'], shown=True), ['bash', '-c', '[6 chars]'])   # one word: length
        self.assertEqual(own(['bash', '-lc'], shown=True), ['bash', '-lc'])              # no code word: nothing to cut
        self.assertEqual(own(['bash', '-c', 'admin:pw'], shown=True), ['bash', '-c', '[8 chars]'])
        self.assertEqual(own(['python3', '-m', 'pytest'], shown=True), ['python3', '-m', 'pytest'])
        self.assertEqual(own(['java', '-jar', 'server.jar'], shown=True), ['java', '-jar', 'server.jar'])
        self.assertEqual(own(['sh', '-c', ''], shown=True), ['sh', '-c', '[0 chars]'])
        # a short-option cluster: -o/-O in it take the next word; one that holds the code letter is the inline option
        self.assertEqual(own(['bash', '-euo', 'pipefail', '-c', 'pytest', 'x']), ['bash', '-c', 'pytest'])
        self.assertEqual(own(['bash', '-eo', 'pipefail', 'run.test.sh', 'x']), ['bash', 'run.test.sh'])
        self.assertEqual(own(['bash', '-lc', 'pytest -q', 'x']), ['bash', '-lc', 'pytest -q'])
        self.assertEqual(own(['bash', '-lc', 'pytest -q'], shown=True), ['bash', '-lc', '[pytest ... 9 chars]'])
        self.assertEqual(own(['dash', '-ce', 'x'], shown=True), ['dash', '-ce', '[1 chars]'])
        self.assertEqual(own(['bash', '-eO', 'extglob', '-c', 'pytest', 'x']), ['bash', '-c', 'pytest'])
        # zsh takes -o's value attached (-oerrexit); an option name never starts with '-', so -c is still the code
        self.assertEqual(own(['zsh', '-oerrexit', '-c', 'pytest', 'x']), ['zsh', '-c', 'pytest'])
        self.assertEqual(own(['bash', '-C', 'a.test.sh']), ['bash', 'a.test.sh'])          # bash -C is noclobber
        # fish: --command is its -c; -C/--init-command code runs before the script (or the prompt), never shown
        self.assertEqual(own(['fish', '--command', 'pytest -q', 'x']), ['fish', '--command', 'pytest -q'])
        self.assertEqual(own(['fish', '-C', 'set -x A 1', 'a.test.fish', 'x']), ['fish', 'a.test.fish'])
        self.assertEqual(own(['fish', '--init-command', 'set -x A 1']), ['fish'])
        # env -S splits its string into the command (the form a `#!/usr/bin/env -S` line gives, too)
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'bash -c "pytest -q"', 'x']),
                         ['timeout', 'env', 'bash', '-c', 'pytest -q'])
        self.assertEqual(own(['timeout', '5', 'env', '-S python3 -u', 'a.test.py']),
                         ['timeout', 'env', 'python3', 'a.test.py'])
        self.assertEqual(own(['timeout', '5', 'env', '--split-string=bash -c pytest']),
                         ['timeout', 'env', 'bash', '-c', 'pytest'])
        self.assertEqual(own(['timeout', '5', 'env', '-iS', 'bash -c "pytest -q"']),
                         ['timeout', 'env', 'bash', '-c', 'pytest -q'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'bash -c "unclosed']),        # env refuses it; no crash
                         ['timeout', 'env', 'bash', '-c', '"unclosed'])
        # env reads its split string itself: its own assignments and options there are not the program
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'CI=1 pytest -x']), ['timeout', 'env', 'pytest'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', '-i -u A -- bash -c pytest']),
                         ['timeout', 'env', 'bash', '-c', 'pytest'])
        # after env's --, NAME=value is still env's assignment (GNU env), not the program
        self.assertEqual(own(['timeout', '5', 'env', '-S', '-- CI=1 pytest']), ['timeout', 'env', 'pytest'])
        self.assertEqual(own(['timeout', '5', 'env', '--', 'CI=1', 'LANG=C', 'pytest', '-x']),
                         ['timeout', 'env', 'pytest'])
        self.assertEqual(own(['python3', '-um', 'pytest', '-x']), ['python3', '-um', 'pytest'])
        self.assertEqual(own(['python3', '-uW', 'error', 'a.test.py']), ['python3', 'a.test.py'])
        self.assertEqual(own(['python3', '-Wignore', '-c', 'p="x"'], shown=True), ['python3', '-c', '[5 chars]'])
        self.assertEqual(own(['python3', '-OO', 'a.test.py']), ['python3', 'a.test.py'])
        self.assertEqual(own(['node', '-pe', 'f()', 'x']), ['node', '-pe', 'f()'])
        self.assertEqual(own(['perl', '-lne', 'print', 'f']), ['perl', '-lne', 'print'])
        self.assertEqual(own(['java', '-ea', 'Main']), ['java', 'Main'])
        self.assertEqual(own(['perl', '-Mre', '-e', 'x']), ['perl', '-e', 'x'])        # -M takes the rest of its word
        # a letter whose value is attached ends the bundle (-Fx, -lFx); -0 and -l take digits (-0777ne, -l0ne)
        self.assertEqual(own(['perl', '-Fx', '-lane', 'x']), ['perl', '-lane', 'x'])
        self.assertEqual(own(['perl', '-lFx', '-ane', 'x']), ['perl', '-ane', 'x'])
        self.assertEqual(own(['perl', '-0777ne', 'x', 'f']), ['perl', '-0777ne', 'x'])
        self.assertEqual(own(['perl', '-l0ne', 'x', 'f']), ['perl', '-l0ne', 'x'])
        self.assertEqual(own(['perl', '-lI', 'lib', 't/a.t']), ['perl', 't/a.t'])     # -I with its value as a word
        # as perl reads it: e is -i's backup suffix and the next word a script (perl stops at once: no such file)
        self.assertEqual(own(['perl', '-pie', 's/a/b/', 'f']), ['perl', 's/a/b/'])
        # -F and -C take the rest of their word too (-Fe: the pattern is e; -CE: the flags are E)
        self.assertEqual(own(['perl', '-Fe', '-lane', 'x', 'f']), ['perl', '-lane', 'x'])
        self.assertEqual(own(['perl', '-CE', '-e', 'x']), ['perl', '-e', 'x'])
        # shown, a script word after a bundle that ends in e is cut like code (-pie, -Fxe); an option word is not one
        self.assertEqual(own(['perl', '-Mre', '-e', 'x'], shown=True), ['perl', '-e', '[1 chars]'])
        # #352: env's =word, a # comment in -S, a shell's -c --, php's -d, long options that take a value
        self.assertEqual(own(['timeout', '5', 'env', '=x', 'pytest', '-x']), ['timeout', 'env', 'pytest'])
        self.assertEqual(own(['env', '=x', '-u', 'B', 'nohup', 'pytest']), ['env', 'nohup', 'pytest'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', '-- =x pytest']), ['timeout', 'env', 'pytest'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'CI=1 #note', 'pytest', '-x']),
                         ['timeout', 'env', 'pytest'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'pytest "#x" #y z']), ['timeout', 'env', 'pytest'])
        # #352 lens: as GNU env reads it, a # starts a comment only at the start of a word (a#b is one word), and the
        # comment runs to the end of the whole string, past a newline; a # in quotes is part of its word
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'sh -c a#b', 'x']), ['timeout', 'env', 'sh', '-c', 'a#b'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'sh -c "a #b" #c', 'x']),
                         ['timeout', 'env', 'sh', '-c', 'a #b'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', "sh -c 'a #b'", 'x']), ['timeout', 'env', 'sh', '-c', 'a #b'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'CI=1 #note\npytest', './server']),
                         ['timeout', 'env', './server'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', 'CI=1\t#note pytest', './server']),
                         ['timeout', 'env', './server'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', '#c pytest', './server']), ['timeout', 'env', './server'])
        self.assertEqual(own(['timeout', '5', 'env', '-S', '#', './server']), ['timeout', 'env', './server'])
        self.assertEqual(own(['bash', '-c', '--', 'pytest -q', 'x']), ['bash', '-c', 'pytest -q'])
        self.assertEqual(own(['bash', '-lc', '--', 'pytest -q', 'x']), ['bash', '-lc', 'pytest -q'])
        self.assertEqual(own(['bash', '-c', '--'], shown=True), ['bash', '-c'])    # no code word: nothing to cut
        # only a shell's -c: python and node read the next word as the code, -- too
        self.assertEqual(own(['python3', '-c', '--', 'x']), ['python3', '-c', '--'])
        self.assertEqual(own(['python3', '-uc', '--', 'x']), ['python3', '-uc', '--'])
        self.assertEqual(own(['php', '-d', 'x=1', 'a.test.php']), ['php', 'a.test.php'])
        self.assertEqual(own(['php', '-c', 'php.ini', '-z', 'ext.so', 'a.test.php']), ['php', 'a.test.php'])
        self.assertEqual(own(['perl', '-d', 't/a.t']), ['perl', 't/a.t'])     # perl's -d (the debugger) takes none
        self.assertEqual(own(['python3', '--check-hash-based-pycs', 'never', 'a.test.py']), ['python3', 'a.test.py'])
        self.assertEqual(own(['node', '--env-file', '.env', '--test-reporter', 'dot', '--test', 'x.test.cjs']),
                         ['node', 'x.test.cjs'])
        self.assertEqual(own(['node', '--test', 'x.test.cjs']), ['node', 'x.test.cjs'])   # --test takes no value

    def test_a_tree_stops_only_its_own_unit_and_never_a_session_or_a_live_heavy_below_it(self):
        h, svc = self.host, f'{CG}/app.slice/t3code.service'
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        h.add(2002, 2001, 'node', 'node server.js', f'{CG}/app.slice/other.service', 3600)       # another unit
        h.add(2003, 2001, 'tmux: server', 'tmux new -d', svc, 3600)                               # a session
        h.add(2004, 2003, 'bash', '-bash', svc, 3600)
        h.add(2005, 2001, 'python3', 'python3 /usr/local/bin/heavy pytest', svc, 3600)            # a live heavy
        h.add(2006, 2005, 'pytest', 'pytest', f'{CG}/heavy.slice/heavy-pytest-0a1b2c3d.scope', 3600, cpu=90)
        h.add(2007, 2001, 'sleep', 'sleep 60', svc, 3600)                                         # its own
        code, out, _ = self.run_sweep()
        self.assertEqual(self.signalled(), [2001, 2007], out)
        self.assertIn('3 it started left alone (another unit, a session or a live heavy)', out)

    def test_a_detached_heavy_of_a_live_scope_is_never_stopped_whatever_its_age(self):
        # #183 lens F3: `nohup heavy pytest tests/ &` (or setsid): heavy is reparented, its scope is live
        # 'heavy': a pattern that would match heavy's own command (python3 /usr/local/bin/heavy)
        self.cfg.update(testPatterns=['(^|[ /])pytest( |$)', r'\.test\.(py|sh|cjs)( |$)', 'heavy'])
        self.write_machine()
        scope = 'heavy-pytest-0a1b2c3d.scope'
        self.orphan(3000, '/usr/bin/python3 -IB /usr/local/bin/heavy /usr/bin/pytest tests/', age=30 * 86400, cpu=40)
        self.host.add(3001, 3000, 'pytest', '/usr/bin/pytest tests/', f'{CG}/heavy.slice/{scope}', 30 * 86400, cpu=90)
        self.host.load()['units'][scope] = {'ActiveState': 'active'}
        self.host.save()
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertNotIn('pid 3000', out)
        self.assertNotIn('pid 3001', out)

    def test_secrets_and_other_arguments_never_reach_the_log_the_report_or_the_journal(self):
        self.orphan(5001, 'bash run.test.sh --token=ghp_SECRETVALUE123', cpu=90)
        self.orphan(5002, ['bash', '-c', 'curl -H "Authorization: Bearer abc.def" --token=s3cr3tVALUE '
                           'https://me:pw123456@host/x; pytest'], cpu=90)
        self.orphan(5003, 'java -jar server.jar --password hunter2xyz', cpu=90)
        code, out, _ = self.run_sweep()
        with open(os.path.join(self.report, 'sweep.log')) as f:
            text = f.read() + out
        for secret in ('ghp_SECRETVALUE123', 'abc.def', 's3cr3tVALUE', 'pw123456', 'hunter2xyz'):
            self.assertNotIn(secret, text)
        self.assertIn('pid 5001 bash (3h0m old, cpu 90%, unit t3code.service): bash run.test.sh (+1 args)', out)
        self.assertIn('java -jar server.jar (+2 args)', out)

    def test_short_secrets_inside_inline_code_never_reach_the_log_the_report_or_the_journal(self):
        # #193: the -c/-e text is the own command (it decides "test-shaped"), but a short password in it is not
        # token-shaped; only its first word, when it looks like a program name, is shown
        self.cfg.update(testPatterns=['(^|[ /])pytest( |$)'])
        self.write_machine()
        self.orphan(5101, ['sh', '-c', 'mysql -uroot -phunter2 db && pytest'], cpu=90)
        self.orphan(5102, ['bash', '-c', 'lftp -u admin:hunter3 x; pytest -q'], cpu=90)
        self.orphan(5103, ['sh', '-c', 'PASS=hunter4 pytest'], cpu=90)
        self.orphan(5104, ['python3', '-c', "import os; os.system('mysql -phunter5')", 'x'], cpu=90)
        self.orphan(5105, ['node', '-e', "run('-phunter6')"], cpu=90)
        self.orphan(5106, ['sh', '-c', '-phunter7'], cpu=90)
        self.orphan(5107, ['python3', '/tmp/ghp_SECRETVALUE456/run.test.py'], cpu=90)
        code, out, _ = self.run_sweep()
        with open(os.path.join(self.report, 'sweep.log')) as f:
            text = f.read() + out
        with open(os.path.join(self.report, 'last-report.txt')) as f:
            text += f.read()
        for secret in ('hunter2', 'hunter3', 'hunter4', 'hunter5', 'hunter6', 'hunter7', 'admin:', 'ghp_SECRETVALUE456'):
            self.assertNotIn(secret, text)
        self.assertIn('unit t3code.service): sh -c [mysql ... 35 chars]', out)
        self.assertIn('unit t3code.service): bash -c [lftp ... 34 chars]', out)
        self.assertIn('unit t3code.service): sh -c [19 chars]', out)
        self.assertIn('unit t3code.service): python3 -c [39 chars] (+1 args)', out)      # python's first word is code
        self.assertIn('unit t3code.service): sh -c [9 chars]', out)
        self.assertEqual(self.signalled(), [5101, 5102, 5103], out)     # matching still reads the whole text

    def test_short_option_clusters_and_other_interpreters_never_show_their_inline_code(self):
        # bash -lc is how agent CLIs run each shell command: -lc is the -c option, so its text is code as well
        self.cfg.update(testPatterns=['(^|[ /])pytest( |$)'])
        self.write_machine()
        rows = [
            (['bash', '-lc', 'mysql -phunter2 db && pytest'], 'bash -lc [mysql ... 28 chars]'),
            (['sh', '-ec', 'lftp -u admin:hunter3 h'], 'sh -ec [lftp ... 23 chars]'),
            (['sh', '-xc', 'PASS=hunter4 pytest'], 'sh -xc [19 chars]'),
            (['dash', '-ce', 'mysql -phunter5'], 'dash -ce [mysql ... 15 chars]'),
            (['python3', '-uc', 'x.run(pw="hunter6")'], 'python3 -uc [19 chars]'),
            (['python3', '-Bc', 'import x; x.run("hunter7")'], 'python3 -Bc [26 chars]'),
            (['python3', '-Sc', 'p="hunter8"'], 'python3 -Sc [11 chars]'),
            (['node', '-pe', 'f("hunter9")'], 'node -pe [12 chars]'),
            (['perl', '-le', 'print "hunter10"'], 'perl -le [16 chars]'),
            (['perl', '-ne', 'x("hunter11")'], 'perl -ne [13 chars]'),
            (['perl', '-we', 'system("x -phunter12")'], 'perl -we [22 chars]'),
            (['ruby', '-we', 'x("hunter13")'], 'ruby -we [13 chars]'),
            (['perl', '-e', 'x("hunter14")'], 'perl -e [13 chars]'),
            (['ruby', '-e', 'system "mysql -phunter15"'], 'ruby -e [25 chars]'),
            (['php', '-r', 'f("hunter16");'], 'php -r [14 chars]'),
            (['timeout', '60', 'bash', '-lc', 'mysql -phunter17'], 'timeout bash -lc [mysql ... 16 chars]'),
            # parser rows: stdbuf, env, nice, nohup and setsid exec the command they start, so a live process has
            # their argv only behind a wrapper that stays (timeout, time, xvfb-run): `timeout 60 env -S ...` below
            (['stdbuf', '-oL', 'bash', '-lc', 'mysql -phunter18'], 'stdbuf bash -lc [mysql ... 16 chars]'),
            (['timeout', '60', 'python3', '-uc', 'p="hunter19"'], 'timeout python3 -uc [12 chars]'),
            # #312: a letter whose value is attached (-F, -0, -l) inside a perl bundle
            (['perl', '-Fx', '-lane', 'x("hunter20")'], 'perl -lane [13 chars]', 2),
            (['perl', '-lFx', '-ane', 'x("hunter21")'], 'perl -ane [13 chars]', 2),
            (['perl', '-0ne', 'x("hunter22")'], 'perl -0ne [13 chars]'),
            (['perl', '-0777ne', 'x("hunter23")'], 'perl -0777ne [13 chars]'),
            # code of one word, and the first word of perl/ruby/php/python/node code, are never shown
            (['sh', '-c', 'abc123hunter24'], 'sh -c [14 chars]'),
            (['python3', '-c', 'hunter25'], 'python3 -c [8 chars]'),
            (['perl', '-pi', '-e', 's/OLDPW/hunter26/', 'f'], 'perl -e [17 chars]', 3),
            (['ruby', '-e', 'hunter27 = 1; x(hunter27)'], 'ruby -e [25 chars]'),
            # fish's other code options, env -S, zsh's attached -o
            (['fish', '--command', 'mysql -phunter28'], 'fish --command [mysql ... 16 chars]'),
            (['fish', '-C', 'mysql -phunter29'], 'fish arg0', 2),          # -C's code runs before the script
            (['timeout', '60', 'env', '-S', 'bash -c "mysql -phunter30"'],
             'timeout env bash -c [mysql ... 16 chars]', 1),
            (['zsh', '-oerrexit', '-c', 'mysql -phunter31'], 'zsh -c [mysql ... 16 chars]', 2),
            # #328 lens: env reads its split string itself, so an assignment there (a password) is env's, not shown
            (['timeout', '60', 'env', '-S', 'DB_PASS=hunter32 ./server'], 'timeout env ./server', 3),
            (['timeout', '60', 'env', '-SPGPASS=hunter33 psql'], 'timeout env psql', 2),
            (['timeout', '60', 'env', '--split-string=X=hunter34 ./server --port 1'], 'timeout env ./server', 2),
            (['timeout', '60', 'env', '-S', '-i X=hunter35 sh -c "mysql -phunter36"'],
             'timeout env sh -c [mysql ... 16 chars]', 1),
            (['timeout', '60', 'env', '-S', '-- bash -c "mysql -phunter37"'],
             'timeout env bash -c [mysql ... 16 chars]', 1),
            # perl reads the word after -Fxe or -pie as a script (and stops at once); shown, it is cut like code
            (['perl', '-Fxe', 'print "hunter38"'], 'perl -Fxe [16 chars]'),
            (['perl', '-pie', 's/OLDPW/hunter39/', 'f'], 'perl -pie [17 chars]', 2),
            # #328 lens round 2: after env's --, NAME=value is still env's assignment (GNU env), not the program
            (['timeout', '60', 'env', '-S', '-- DB_PASS=hunter40 ./server'], 'timeout env ./server', 3),
            (['timeout', '60', 'env', '--', 'X=hunter41', './server'], 'timeout env ./server', 4),
            (['timeout', '60', 'env', '--', 'A=hunter42', 'B=hunter43', './server'], 'timeout env ./server', 5),
            # #352: a word that starts with = is an assignment too (an empty name: GNU env runs the command)
            (['timeout', '60', 'env', '--', '=hunter44', './server'], 'timeout env ./server', 4),
            (['timeout', '60', 'env', '-S', '-- =hunter45 ./server'], 'timeout env ./server', 3),
            (['timeout', '60', 'env', '=hunter46', './server'], 'timeout env ./server', 3),
            # the cut rule covers -E and -r too, not only -e
            (['perl', '-FxE', 'say "hunter47"'], 'perl -FxE [14 chars]'),
            (['ruby', '-Fxr', 'hunter48'], 'ruby -Fxr [8 chars]'),
            # a # word in env -S starts a comment to the end of the string; the command can follow the string
            (['timeout', '60', 'env', '-S', 'A=x #hunter49', './server'], 'timeout env ./server', 4),
            # #352 lens: the comment runs past a newline to the end of the string; a # inside a word is part of it
            (['timeout', '600', 'env', '-S', 'A=x #c\nhunter59', './server'], 'timeout env ./server', 4),
            (['timeout', '600', 'env', '-S', 'DB_PASS=hunter60#cd ./client', 'hunter61'], 'timeout env ./client', 4),
            # php's -d, -c and -z take a separate value; -B and -R take code like -r and -E
            (['php', '-d', 'mysqli.default_pw=hunter50', '-r', 'f();'], 'php -r [4 chars]', 3),
            (['php', '-c', 'hunter51.ini', '-B', '$p="hunter52";', '-R', 'x();'], 'php -B [14 chars]', 5),
            (['php', '-R', 'f("hunter53");'], 'php -R [14 chars]'),
            # a shell's -c reads its code after a --
            (['bash', '-c', '--', 'mysql -phunter54'], 'bash -c [mysql ... 16 chars]', 2),
            (['sh', '-ec', '--', 'mysql -phunter55'], 'sh -ec [mysql ... 16 chars]', 2),
            # long options that take a separate value
            (['python3', '--check-hash-based-pycs', 'never', '-c', 'p="hunter56"'], 'python3 -c [12 chars]', 3),
            (['node', '--env-file', 'hunter57.env', '-e', 'f()'], 'node -e [3 chars]', 3),
            (['node', '--title', 'hunter58', 'server.js'], 'node server.js', 3),
        ]
        for n, (argv, *_) in enumerate(rows):
            self.orphan(5201 + n, argv + ['arg0'], cpu=90)
        code, out, _ = self.run_sweep()
        with open(os.path.join(self.report, 'sweep.log')) as f:
            text = f.read() + out
        with open(os.path.join(self.report, 'last-report.txt')) as f:
            text += f.read()
        self.assertNotIn('hunter', text)
        self.assertNotIn('admin:', text)
        for argv, shown, *count in rows:
            extra = 2 if argv[0] in ('timeout', 'stdbuf') else 1         # the wrapper's own value is not shown either
            extra = count[0] if count else extra                        # or the options left out
            self.assertIn(f'unit t3code.service): {shown} (+{extra} args)', out)
        self.assertEqual(self.signalled(), [5201, 5203], out)     # matching still reads the whole code text

    def test_inline_code_through_a_wrapper_is_still_matched(self):
        # the cut is for showing only: what is test-shaped is read from the whole text, through wrappers too
        self.cfg.update(testPatterns=['(^|[ /])pytest( |$)', '(^|[ /])tests/'])
        self.write_machine()
        self.orphan(5301, ['timeout', '60', 'sh', '-c', 'PASS=hunter2 pytest'], cpu=90)
        self.orphan(5302, ['stdbuf', '-oL', 'bash', '-lc', 'pytest -q'], cpu=90)   # a parser row: stdbuf execs
        self.orphan(5303, ['timeout', '600', 'env', '-S', 'CI=1 pytest -x'], cpu=90)  # env's assignment is skipped
        self.orphan(5304, ['timeout', '600', 'env', '-S', '-- CI=1 pytest'], cpu=90)  # after its -- too
        self.orphan(5305, ['timeout', '600', 'bash', '-c', '--', 'pytest -q'], cpu=90)  # #352: -c's code after --
        self.orphan(5306, ['timeout', '600', 'env', '-S', 'CI=1 #note', 'pytest'], cpu=90)  # a comment in -S
        # #352 lens: env runs ./server in both (the comment runs to the end of the string; ab#cd is one word)
        self.orphan(5307, ['timeout', '600', 'env', '-S', 'CI=1 #note\npytest', './server'], cpu=90)
        self.orphan(5308, ['timeout', '600', 'env', '-S', 'DB_PASS=ab#cd ./server', 'tests/fixtures.json'], cpu=90)
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.signalled(), [5301, 5302, 5303, 5304, 5305, 5306], out)
        self.assertIn('timeout env pytest (+2 args)', out)
        self.assertIn('stopped: pid 5301 timeout', out)
        self.assertIn('timeout sh -c [19 chars]', out)
        self.assertNotIn('hunter2', out)

    def test_a_command_line_nested_too_deep_is_not_read_only_reported_the_same_each_run(self):
        # #352: wrappers or env -S nested past a cap are not read (no RecursionError, no slow split of a crafted
        # word): that process is reported with the reason, the rest of the sweep goes on, and the next run says the same
        self.cfg.update(testPatterns=['(^|[ /])pytest( |$)', '(^|[ /])env( |$)'])
        self.write_machine()
        self.orphan(6001, ['env'] * 2000 + ['pytest'], cpu=90)
        self.orphan(6002, ['timeout', '60', 'env', '-S' * 1200 + ' pytest'], cpu=90)    # env -S-S-S...
        self.orphan(6003, ['timeout', '60', 'env', '-S', 'nice nohup env -S "A=1 pytest"'], cpu=90)   # 6 deep
        self.orphan(6004, ['timeout', '60'] + ['nice'] * 8 + ['pytest'], cpu=90)                    # 9 deep
        self.orphan(6005, ['timeout', '60'] + ['nice'] * 7 + ['pytest'], cpu=90)                    # 8 deep: read
        for run in (1, 2):
            code, out, _ = self.run_sweep()
            self.assertEqual(code, 0, out)
            self.assertEqual(self.signalled(), [6003, 6005], out)
            for pid, shown in ((6001, 'env (+2000 args)'), (6002, 'timeout (+3 args)'), (6004, 'timeout (+10 args)')):
                line = next(t for t in out.splitlines() if t.startswith(f'  report only: pid {pid} '))
                self.assertIn(f'): {shown}; ', line)
                self.assertIn('; not read: wrappers or env -S nested more than 8 deep; not test-shaped', line)

    def test_a_crafted_env_split_word_is_read_only_to_the_cap(self):
        # #352: each env -S level splits the rest of the word again; one 128 KB word (the most one word can be) took
        # minutes before the cap, then raised RecursionError
        start = time.monotonic()
        with self.assertRaises(self.mod.Unreadable):
            self.mod.own_command(['timeout', '60', 'env', '-S' * 65000 + ' pytest'])
        self.assertLess(time.monotonic() - start, 10)

    def test_redact(self):
        r = self.mod.redact
        self.assertEqual(r('--token=abc x'), '--token=*** x')
        self.assertEqual(r('--password abc x'), '--password *** x')
        self.assertEqual(r('GITHUB_TOKEN=abc'), 'GITHUB_TOKEN=***')
        self.assertEqual(r('Authorization: Bearer abc'), 'Authorization: *** ***')
        self.assertEqual(r('see ghp_abcDEF123'), 'see ***')
        self.assertEqual(r('git clone https://u:p4ss@github.com/x'), 'git clone https://u:***@github.com/x')
        self.assertEqual(r('python3 -m pytest -x'), 'python3 -m pytest -x')

    # ---------- heavy scopes ----------

    def scope(self, name='heavy-pytest-0a1b2c3d.scope'):
        return f'heavy.slice/{name}'

    def test_live_heavy_scope_is_left_alone(self):
        self.host.add(3000, SERVICE, 'python3', 'python3 heavy pytest', f'{CG}/app.slice/t3code.service', 3600)
        self.host.add(3001, 3000, 'pytest', 'pytest -x', f'{CG}/{self.scope()}', 3600, cpu=90)
        self.orphan(3002, 'python3 -m pytest worker', unit=self.scope(), cpu=99)      # its job ended; heavy still runs
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertNotIn('300', out.replace('3000', ''))

    def notes(self, *names, age=700, folders=None):
        """Empty notes of docker-label (made in both folders), age seconds old on the fake clock."""
        for folder in folders or self.note_dirs:
            os.makedirs(folder, 0o700, exist_ok=True)
            for d in (folder, os.path.dirname(folder), os.path.dirname(os.path.dirname(folder))):
                os.chmod(d, 0o700)                     # as heavy makes them (makedirs's parents follow the umask)
            for name in names:
                path = os.path.join(folder, name)
                open(path, 'w').close()
                os.utime(path, (NOW - age, NOW - age))

    def left_notes(self):
        return [sorted(os.listdir(d)) if os.path.isdir(d) else None for d in self.note_dirs]

    def test_old_notes_of_gone_scopes_are_removed_and_no_other(self):
        # #761 item 7: heavy and its guard both killed with -9 (or a kept scope that ended) leave docker-label's empty
        # note; in ~/.local/state nothing else would ever remove it
        live = 'heavy-pytest-0a1b2c3d.scope'
        self.host.add(3000, SERVICE, 'python3', 'python3 heavy pytest', f'{CG}/app.slice/t3code.service', 3600)
        self.host.add(3001, 3000, 'pytest', 'pytest -x', f'{CG}/{self.scope(live)}', 3600)
        listed = 'heavy-keep-db-0a1b2c3d.scope'         # a kept scope systemd still lists, with no process
        self.host.load()['units'][listed] = {'ActiveState': 'active'}
        self.host.save()
        self.notes('heavy-gone-0a1b2c3d.scope', 'heavy-keep-gone-0a1b2c3d.scope', live, listed)
        self.notes('heavy-gone-0a1b2c3d.scope.pid', live + '.pid')
        self.notes('heavy-young-0a1b2c3d.scope', age=100)              # its scope may have just ended: next time
        self.notes('notes.txt')                                       # not a note of heavy's
        for d in self.note_dirs:
            with open(os.path.join(d, 'heavy-full-0a1b2c3d.scope'), 'w') as f:
                f.write('x')                                           # not empty: not docker-label's
            os.utime(os.path.join(d, 'heavy-full-0a1b2c3d.scope'), (NOW - 700, NOW - 700))
            os.symlink('/nowhere', os.path.join(d, 'heavy-link-0a1b2c3d.scope'))
        kept = sorted(['heavy-young-0a1b2c3d.scope', 'notes.txt', 'heavy-full-0a1b2c3d.scope',
                       'heavy-link-0a1b2c3d.scope', live, listed, live + '.pid'])
        code, out, _ = self.run_sweep('--dry-run')                     # a dry run changes nothing
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.left_notes()[0]), len(kept) + 3)
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.left_notes(), [kept, kept])
        with open(os.path.join(self.report, 'sweep.log')) as f:
            self.assertIn('removed 6 old notes of docker-label for scopes that are gone', f.read())
        code, out, _ = self.run_sweep()                                # again: nothing more, no error
        self.assertEqual((code, self.left_notes()), (0, [kept, kept]))

    def test_notes_in_a_folder_others_can_write_or_a_missing_one_are_left(self):
        # missing folders (no note ever written, a fresh machine): nothing to do, no error
        self.assertEqual((self.run_sweep()[0], self.left_notes()), (0, [None, None]))
        self.notes('heavy-gone-0a1b2c3d.scope')
        os.chmod(self.note_dirs[0], 0o777)              # not a folder of heavy's (heavy and docker-label skip it too)
        self.addCleanup(os.chmod, self.note_dirs[0], 0o700)
        self.assertEqual(self.run_sweep()[0], 0)
        self.assertEqual(self.left_notes(), [['heavy-gone-0a1b2c3d.scope'], []])

    def test_notes_behind_a_linked_or_open_parent_folder_or_a_link_are_left(self):
        # #767 item 3: the same folder rule as heavy's own (own_folder): labelled/, heavy/ and the base each a real
        # folder of this user's that no one else can write. And a note that is a link is never followed (#764 nit)
        elsewhere = os.path.join(self.root, 'elsewhere', 'heavy', 'labelled')
        self.notes('heavy-gone-0a1b2c3d.scope', folders=(elsewhere,))
        run_base, state_base = (os.path.dirname(os.path.dirname(d)) for d in self.note_dirs)
        os.symlink(os.path.dirname(os.path.dirname(elsewhere)), run_base)            # the base a link
        os.makedirs(state_base, 0o700)
        os.symlink(os.path.dirname(elsewhere), os.path.join(state_base, 'heavy'))    # heavy/ a link
        self.assertEqual(self.run_sweep()[0], 0)
        self.assertEqual(os.listdir(elsewhere), ['heavy-gone-0a1b2c3d.scope'])
        # real folders, but a base others can write: left too
        os.remove(run_base)
        os.remove(os.path.join(state_base, 'heavy'))
        self.notes('heavy-gone-0a1b2c3d.scope')
        os.chmod(run_base, 0o777)
        self.addCleanup(os.chmod, run_base, 0o700)
        # a note that links to an old empty file elsewhere: the link is not an empty file of docker-label's
        target = os.path.join(self.root, 'old-empty')
        open(target, 'w').close()
        os.utime(target, (NOW - 700, NOW - 700))
        os.symlink(target, os.path.join(self.note_dirs[1], 'heavy-link-0a1b2c3d.scope'))
        self.assertEqual(self.run_sweep()[0], 0)
        self.assertEqual(self.left_notes(), [['heavy-gone-0a1b2c3d.scope'], ['heavy-link-0a1b2c3d.scope']])
        self.assertTrue(os.path.isfile(target))

    def test_state_notes_under_a_local_folder_others_can_write_or_a_linked_one_are_left(self):
        # #771 nit: the second (state) folder's base's parent (~/.local) is checked as bin/heavy own_folder checks it:
        # a real folder of this user's that no one else can write. The /run/user base's parent is root's: not checked
        local = os.path.join(self.root, 'home', '.local')
        self.note_dirs = (self.note_dirs[0], os.path.join(local, 'state', 'heavy', 'labelled'))
        self.notes('heavy-gone-0a1b2c3d.scope')
        os.chmod(local, 0o777)
        self.addCleanup(os.chmod, local, 0o700)
        code, out, err = self.run_sweep()
        self.assertEqual(code, 0)
        self.assertEqual(self.left_notes(), [[], ['heavy-gone-0a1b2c3d.scope']])
        self.assertIn(f'chmod go-w {local}', out + err, '#945: said, not left silently')
        os.chmod(local, 0o700)                                  # only this user's again: removed
        self.assertEqual(self.run_sweep()[0], 0)
        self.assertEqual(self.left_notes(), [[], []])
        real = os.path.join(self.root, 'dotfiles', '.local')    # a linked ~/.local, even to the user's own folder
        os.makedirs(os.path.dirname(real), 0o700)
        os.rename(local, real)
        os.symlink(real, local)
        self.notes('heavy-gone-0a1b2c3d.scope', folders=(self.note_dirs[1],))
        self.assertEqual(self.run_sweep()[0], 0)
        self.assertEqual(self.left_notes(), [[], ['heavy-gone-0a1b2c3d.scope']])

    def test_the_user_s_own_note_folders_by_default(self):
        # the sweep the timer runs reads the folders heavy reads (bin/heavy marks_dirs): /run/user/<uid> and the
        # state folder of a home this user owns
        s = self.mod.Sweep()
        with mock.patch.object(self.mod, 'RUNTIME_ROOT', os.path.join(self.root, 'run')), \
                mock.patch.dict(os.environ, {'HOME': self.root}):
            self.assertEqual(s.note_folders(), (os.path.join(self.root, 'run', str(UID), 'heavy', 'labelled'),
                                                os.path.join(self.root, '.local', 'state', 'heavy', 'labelled')))

    def test_delegated_sweep_stops_only_its_orphan_and_removes_the_empty_group(self):
        sweep = self.sweep(docker=False)
        group = '/work.slice/build.service'
        folder = os.path.join(self.root, 'heavy.slice')
        unit = 'heavy-test-abcd.scope'
        os.makedirs(os.path.join(folder, unit))
        sweep.service = types.SimpleNamespace(group=group + '/heavy.slice', folder=folder,
                                              remove=lambda u: os.rmdir(os.path.join(folder, u)))
        self.host.add(3002, 1, 'sleep', 'sleep 9', sweep.service.group + '/' + unit, 1200)
        self.host.add(3003, 1, 'pytest', 'pytest', group + '/heavy-agents', 10000)
        self.host.add(3004, 1, 'sleep', 'sleep 9', '/other.service/heavy.slice/' + unit, 1200)
        code, out, err = self.run_sweep(sweep=sweep)
        self.assertEqual(code, 0, out + err)
        self.assertFalse(self.host.exists(3002))
        self.assertTrue(self.host.exists(3003) and self.host.exists(3004))
        self.assertEqual(os.listdir(folder), [])
        self.assertFalse(self.host.calls('systemctl'))

    def test_scope_whose_heavy_is_gone_is_stopped_as_a_whole(self):
        self.orphan(3002, 'node worker.js', unit=self.scope(), age=1200, cpu=0)      # not test-shaped, not busy
        self.host.add(3003, 3002, 'sleep', 'sleep 9', f'{CG}/{self.scope()}', 1200)
        self.host.load()['units']['heavy-pytest-0a1b2c3d.scope'] = {'ActiveState': 'active'}
        self.host.save()
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.assertIn(['systemctl', '--user', 'stop', '--', 'heavy-pytest-0a1b2c3d.scope'], self.host.calls('systemctl'))
        self.assertFalse(self.host.exists(3002) or self.host.exists(3003))
        self.assertIn('stopped heavy-pytest-0a1b2c3d.scope (20m old): its heavy is gone; 2 processes', out)

    def test_young_scope_whose_heavy_is_gone_waits(self):
        self.orphan(3002, 'node worker.js', unit=self.scope(), age=30)
        self.host.load()['units']['heavy-pytest-0a1b2c3d.scope'] = {'ActiveState': 'active'}
        self.host.save()
        self.run_sweep()
        self.nothing_stopped()

    def test_scope_that_does_not_stop_is_a_problem_then_killed_by_hand(self):
        self.orphan(3002, 'node worker.js', unit=self.scope(), age=1200)
        st = self.host.load()
        st['units']['heavy-pytest-0a1b2c3d.scope'] = {'ActiveState': 'active'}
        st['stuckUnits'] = ['heavy-pytest-0a1b2c3d.scope']
        self.host.save()
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.signalled(), [3002])

    def test_kept_scope_is_never_stopped_only_reported(self):
        kept = self.scope('heavy-keep-server-0a1b2c3d.scope')
        self.orphan(3002, 'python3 -m pytest --serve', unit=kept, age=3 * 3600, cpu=90)
        st = self.host.load()
        st['units']['heavy-keep-server-0a1b2c3d.scope'] = {'ActiveState': 'active'}
        st['units']['heavy-keep-empty-0a1b2c3d.scope'] = {'ActiveState': 'active'}
        self.host.save()
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertIn('report only: pid 3002', out)
        self.assertIn('kept on purpose (HEAVY_KEEP=1 in heavy-keep-server-0a1b2c3d.scope)', out)

    def test_empty_heavy_scope_is_stopped(self):
        self.host.load()['units']['heavy-x-0a1b2c3d.scope'] = {'ActiveState': 'failed'}
        self.host.save()
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.assertIn(['systemctl', '--user', 'stop', '--', 'heavy-x-0a1b2c3d.scope'], self.host.calls('systemctl'))
        self.assertIn(['systemctl', '--user', 'reset-failed', '--', 'heavy-x-0a1b2c3d.scope'],
                      self.host.calls('systemctl'))
        self.assertIn('stopped heavy-x-0a1b2c3d.scope: no process left in it', out)

    def heavy_scope_name(self, cmd, keep):
        """The scope name heavy's own run() (bin/heavy as it ships) gives `cmd`, with HEAVY_KEEP=1 or without."""
        heavy = load_module('heavy_bin', HEAVY)
        names, real = [], heavy.unit_name

        class Named(Exception):
            pass

        def named(*args):
            names.append(real(*args))
            raise Named()
        heavy.unit_name, heavy.tool = named, (lambda name: '/bin/false')
        heavy.check_slice, heavy.in_heavy_scope = (lambda *a: '/user.slice/heavy.slice'), (lambda *a: False)
        old = os.environ.get('HEAVY_KEEP')
        os.environ['HEAVY_KEEP'] = '1' if keep else '0'
        try:
            with self.assertRaises(Named):
                heavy.run([cmd, 'arg'], {'slice': 'heavy.slice', 'grace_seconds': 30})
        finally:
            if old is None:
                os.environ.pop('HEAVY_KEEP')
            else:
                os.environ['HEAVY_KEEP'] = old
        return names[0]

    def test_scope_names_from_heavy_itself_kept_never_stopped_a_command_named_keep_is_not_kept(self):
        # #183 lens F1: the keep name comes from heavy (bin/heavy run(), HEAVY_KEEP=1), not from a copy of the rule
        kept = self.heavy_scope_name('/opt/start-server.sh', keep=True)
        plain = self.heavy_scope_name('keep', keep=False)              # a command named `keep`
        self.assertRegex(kept, r'^heavy-keep-start_server\.sh-[0-9a-f]{8}\.scope$')
        self.assertRegex(plain, r'^heavy-keep_-[0-9a-f]{8}\.scope$')
        self.orphan(3002, 'java -jar purpur.jar nogui', unit=f'heavy.slice/{kept}', age=3 * 3600, cpu=90)
        self.orphan(3010, 'node worker.js', unit=f'heavy.slice/{plain}', age=1200)
        st = self.host.load()
        st['units'][kept] = st['units'][plain] = {'ActiveState': 'active'}
        self.host.save()
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.assertTrue(self.host.exists(3002))
        self.assertIn(f'kept on purpose (HEAVY_KEEP=1 in {kept})', out)
        self.assertEqual(self.host.calls('systemctl', 'stop'), [['systemctl', '--user', 'stop', '--', plain]])
        self.assertFalse(self.host.exists(3010))

    def test_scope_whose_heavy_is_gone_but_holds_a_session_is_only_reported(self):
        # `heavy tmux` whose client ended: the tmux server stays in the scope and may host other sessions
        unit = 'heavy-tmux-0a1b2c3d.scope'
        self.host.add(3002, MANAGER, 'tmux: server', 'tmux', f'{CG}/heavy.slice/{unit}', 3 * 3600)
        self.host.add(3003, 3002, 'bash', '-bash', f'{CG}/heavy.slice/{unit}', 3 * 3600)
        self.host.load()['units'][unit] = {'ActiveState': 'active'}
        self.host.save()
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertIn(f'report only: {unit} (3h0m old): its heavy is gone, but it holds a session or multiplexer; 2 processes',
                      out)

    def test_scope_holding_only_another_users_processes_is_reported_not_stopped(self):
        unit = 'heavy-x-0a1b2c3d.scope'
        self.host.add(3100, 1, 'java', 'java -jar x.jar', f'{CG}/heavy.slice/{unit}', 3600, uid=UID + 1)
        self.host.load()['units'][unit] = {'ActiveState': 'active'}
        self.host.save()
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertIn(f"report only: {unit}: holds only another user's processes", out)

    # ---------- dry run, settings, lock, half-way ----------

    def test_dry_run_is_the_default_and_stops_nothing(self):
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        self.host.add(SELF_PARENT + 1000, 1, 'x', 'x', f'{CG}/x.service', 1)
        self.host.load()['units']['heavy-x-0a1b2c3d.scope'] = {'ActiveState': 'failed'}
        self.host.save()
        cid = self.host.container('a', 'db1', 3600, owner=f'uid={UID},pid=4242,start=1')
        del self.cfg['stop']
        self.write_machine()
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.nothing_stopped()
        self.assertIn('dry run (heavy.sweep.stop is off in', out)
        self.assertIn('3 to stop or remove', out)
        self.assertIn('would stop: pid 2001', out)
        self.assertIn(f'would remove: container {cid}', out)
        self.cfg['stop'] = True
        self.write_machine()
        code, out, _ = self.run_sweep('--dry-run')
        self.nothing_stopped()
        self.assertIn('dry run (--dry-run)', out)

    def test_empty_sweep_section_runs_with_defaults_as_a_dry_run(self):
        self.write_machine({'version': 1, 'heavy': {'sweep': {}}})
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        s = self.sweep()
        os.environ['HOME'], home = self.root, os.environ.get('HOME')
        try:
            code, out, _ = self.run_sweep(sweep=s)
        finally:
            os.environ['HOME'] = home
        self.assertEqual(code, 0)
        self.nothing_stopped()
        self.assertIn('report only: pid 2001', out)          # no testPatterns: nothing is test-shaped
        self.assertTrue(os.path.isfile(os.path.join(self.root, '.local/state/heavy-sweep/last-report.txt')))

    def test_bad_machine_file_refuses_and_stops_nothing(self):
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        self.host.container('a', 'db1', 3600, owner=f'uid={UID},pid=4242,start=1')
        cases = {'missing': None, 'broken': '{"version": 1,', 'newer': {'version': 2, 'heavy': {'sweep': {}}},
                 'no heavy': {'version': 1}, 'no sweep': {'version': 1, 'heavy': {}},
                 'unknown key': {'version': 1, 'heavy': {'sweep': {'stopp': True}}},
                 'unknown heavy key': {'version': 1, 'heavy': {'sweep': {}, 'slice': 'x.slice'}},
                 'bad type': {'version': 1, 'heavy': {'sweep': {'stop': 'yes'}}},
                 'bad pattern': {'version': 1, 'heavy': {'sweep': {'testPatterns': ['(']}}},
                 'too young': {'version': 1, 'heavy': {'sweep': {'minAgeSeconds': 5}}}}
        for name, data in cases.items():
            with self.subTest(case=name):
                if data is None:
                    os.unlink(self.machine)
                else:
                    self.write_machine(data)
                code, out, err = self.run_sweep()
                self.assertEqual(code, 1, err)
                self.assertIn('nothing checked or stopped', err)
                self.assertIn(self.machine, err)
                self.nothing_stopped()
                self.assertEqual(self.host.calls(), [])
        self.assertFalse(os.path.exists(self.report))

    def test_machine_file_others_can_write_is_refused(self):
        os.chmod(self.machine, 0o666)
        code, _, err = self.run_sweep()
        self.assertEqual(code, 1)
        self.assertIn('writable by group or others', err)

    def test_user_manager_unreachable_refuses_and_stops_nothing(self):
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        self.host.state['systemdDown'] = True
        self.host.save()
        code, out, err = self.run_sweep()
        self.assertEqual(code, 1)
        self.assertIn('cannot reach the systemd user manager', err)
        self.nothing_stopped()

    def test_two_sweeps_at_once_the_second_does_nothing(self):
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        os.makedirs(self.report, mode=0o700)
        with open(os.path.join(self.report, 'sweep.lock'), 'a+') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.assertIn('another sweep is running', out)
        self.nothing_stopped()
        self.assertEqual(self.host.calls(), [])
        code, out, _ = self.run_sweep()                       # the lock is free again
        self.assertEqual(self.signalled(), [2001])

    def test_killed_half_way_then_the_next_sweep_finishes(self):
        self.orphan(2001, 'python3 -m pytest a', cpu=99)
        self.orphan(2002, 'python3 -m pytest b', cpu=99)

        def die(fd, sig):
            raise KeyboardInterrupt('killed half-way (test)')
        self.after_send = die
        with self.assertRaises(KeyboardInterrupt):
            self.run_sweep()
        self.assertEqual(self.signalled(), [2001])
        with open(os.path.join(self.report, 'sweep.log')) as f:
            self.assertIn('stopping pid 2001', f.read())
        self.assertFalse(os.path.exists(os.path.join(self.report, 'last-report.txt')))
        self.after_send = None
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.assertEqual(self.signalled(), [2001, 2002])
        self.assertIn('1 processes stopped', out)

    def test_report_folder_others_could_change_is_refused(self):
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        safe = os.path.join(self.root, 'safe')
        os.makedirs(safe, mode=0o700)
        cases = {'group-writable': None, 'a link': safe, 'a file': 'file'}
        for name, target in cases.items():
            with self.subTest(case=name):
                folder = os.path.join(self.root, 'r-' + name.replace(' ', '-'))
                if target is None:
                    os.makedirs(folder)
                    os.chmod(folder, 0o770)
                elif target == 'file':
                    with open(folder, 'w'):
                        pass
                else:
                    os.symlink(target, folder)
                self.cfg['report'] = folder
                self.write_machine()
                code, out, err = self.run_sweep()
                self.assertEqual(code, 1, out)
                self.assertIn('nothing checked or stopped', err)
                self.nothing_stopped()
                self.assertEqual(self.host.calls(), [])
        self.assertIn('is owned by uid', self.mod.folder_problem(safe, UID + 1))
        self.assertIsNone(self.mod.folder_problem(safe, UID))

    def test_log_is_appended_and_rotated(self):
        os.makedirs(self.report, mode=0o700)
        log = os.path.join(self.report, 'sweep.log')
        with open(log, 'w') as f:
            f.write('x' * (self.mod.LOG_MAX + 1))
        self.run_sweep()
        self.run_sweep()
        self.assertTrue(os.path.isfile(log + '.1'))
        with open(log) as f:
            self.assertEqual(f.read().count('sweep start'), 2)

    def test_json_looks_only(self):
        self.orphan(2001, 'python3 -m pytest a', cpu=90)
        self.orphan(2002, 'python3 -m pytest b', cpu=60)
        self.orphan(2003, 'java -jar x.jar', cpu=30)
        code, out, _ = self.run_sweep('--json')
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data['v'], 1)
        self.assertEqual(data['leftovers'], [{'comm': 'python3', 'count': 2, 'cpuPercent': 150},
                                             {'comm': 'java', 'count': 1, 'cpuPercent': 30}])
        self.assertEqual([i['pids'] for i in data['stop']], [[2001], [2002]])
        self.assertEqual([i['pids'] for i in data['report']], [[2003]])
        self.nothing_stopped()
        self.assertFalse(os.path.exists(self.report))
        os.unlink(self.machine)
        code, out, _ = self.run_sweep('--json')
        self.assertEqual(code, 1)
        self.assertIn('not there', json.loads(out)['error'])

    # ---------- heavy leftovers: look only, by owner and age ----------

    def run_leftovers(self, *argv, docker=True):
        out, err = io.StringIO(), io.StringIO()
        code = self.mod.leftovers_main(list(argv), sweep=self.sweep(docker), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def leftover_host(self):
        self.orphan(2001, 'python3 -m pytest a', age=1200, cpu=0)          # idle, 20 minutes: not long-lived
        self.orphan(2002, 'java -jar x.jar', age=3 * 3600, cpu=0, unit='app.slice/other.service')
        self.orphan(2003, 'python3 -m pytest b', age=120, cpu=99)           # young: never named
        self.host.add(2010, MANAGER, 'node', 'node a.test.js', f'{CG}/heavy.slice/heavy-node-0a1b2c3d.scope', 900)
        self.host.container('a', 'db1', 7200, owner=f'uid={UID},scope=heavy-gone-0a1b2c3d.scope')
        self.host.container('b', 'old-db', 29 * 3600)                       # running, no label: only ever named

    def test_leftovers_without_the_sweep_settings_names_them_by_owner_and_age_and_stops_nothing(self):
        # no machine file, or one with no heavy section, or one with only heavy.queue: the default rules
        self.leftover_host()
        for name, data in (('no file', None), ('no heavy', {'version': 1}),
                           ('queue only', {'version': 1, 'heavy': {'queue': {}}})):
            with self.subTest(case=name):
                if data is None:
                    os.unlink(self.machine)
                else:
                    self.write_machine(data)
                code, out, err = self.run_leftovers()
                self.assertEqual(code, 0, err)
                head, *lines = out.splitlines()
                self.assertRegex(head, r'^heavy leftovers \S+: 5 older than 10m, look only, default rules ')
                text = '\n'.join(lines)
                # idle for 20 minutes, which the sweep (long-lived: 2 hours) leaves alone: named here
                self.assertIn('report only: pid 2001 python3 (20m old, cpu 0%, unit t3code.service)', text)
                self.assertIn('pid 2002 java (3h0m old, cpu 0%, unit other.service)', text)
                self.assertIn('would stop heavy-node-0a1b2c3d.scope (15m old): its heavy is gone', text)
                self.assertIn('would remove: container aaaaaaaaaaaa db1 (mariadb:11, 2h0m old, running); '
                              'owner heavy-gone-0a1b2c3d.scope is gone', text)
                self.assertIn('report only: container bbbbbbbbbbbb old-db (mariadb:11, 1d5h old, running); '
                              'no owner label', text)
                self.assertNotIn('2003', text)
                self.nothing_stopped()
                self.assertFalse(os.path.exists(self.report))       # no log, no report, no lock
                self.assertEqual(self.host.calls('systemctl', 'stop') + self.host.calls('docker', 'rm'), [])

    def test_leftovers_older_than_a_limit(self):
        self.leftover_host()
        code, out, _ = self.run_leftovers('--older-than', '1h')
        self.assertEqual(code, 0)
        self.assertRegex(out.splitlines()[0], r': 3 older than 1h0m, look only, rules from ')
        self.assertNotIn('pid 2001', out)
        self.assertIn('pid 2002 java', out)
        code, out, _ = self.run_leftovers('--older-than=60')
        self.assertIn('pid 2003 python3', out)                  # 2 minutes old: older than one
        code, out, _ = self.run_leftovers('--older-than', '30d')
        self.assertRegex(out.splitlines()[0], r': none older than 30d0h, look only')
        self.assertEqual(len(out.splitlines()), 1, out)
        for bad in (['--older-than'], ['--older-than', '-5'], ['--older-than', '2w'], ['--stop'], ['x']):
            with self.subTest(argv=bad):
                code, _, err = self.run_leftovers(*bad)
                self.assertEqual(code, 2)
                self.assertIn('usage: heavy leftovers', err)
        self.nothing_stopped()

    def test_leftovers_json_gives_owner_and_age(self):
        self.leftover_host()
        code, out, _ = self.run_leftovers('--json', '--older-than', '10m')
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual((data['v'], data['olderThanSeconds'], data['defaults']), (1, 600, False))
        got = {(i['kind'], i['owner'], i['ageSeconds'], i['action']) for i in data['items']}
        self.assertEqual(got, {('process', 't3code.service', 1200, 'stop'),          # test-shaped
                               ('process', 'other.service', 3 * 3600, 'report'),
                               ('scope', 'heavy-node-0a1b2c3d.scope', 900, 'stop'),
                               ('container', f'uid={UID},scope=heavy-gone-0a1b2c3d.scope', 7200, 'remove'),
                               ('container', 'no label', 29 * 3600, 'report')})
        self.nothing_stopped()

    def test_leftovers_refuses_a_broken_machine_file(self):
        self.leftover_host()
        for name, data in (('broken', '{"version": 1,'), ('newer', {'version': 2}),
                           ('unknown key', {'version': 1, 'heavy': {'sweep': {'stopp': True}}}),
                           ('too young', {'version': 1, 'heavy': {'sweep': {'minAgeSeconds': 5}}})):
            with self.subTest(case=name):
                self.write_machine(data)
                code, out, err = self.run_leftovers()
                self.assertEqual(code, 1, err)
                self.assertIn('heavy leftovers:', err)
                self.assertIn('nothing checked', err)
                self.assertEqual(out, '')
                self.assertEqual(self.host.calls(), [])
        self.write_machine()
        os.chmod(self.machine, 0o666)
        code, _, err = self.run_leftovers('--json')
        self.assertEqual(code, 1)
        self.assertIn('writable by group or others', err)

    def test_leftovers_runs_again_with_the_same_answer_and_after_a_sweep_none_of_what_it_removed(self):
        self.leftover_host()
        first = self.run_leftovers()
        second = self.run_leftovers()
        strip = lambda r: (r[0], r[1].split(':', 1)[1])          # everything but the time stamp
        self.assertEqual(strip(first), strip(second))
        self.nothing_stopped()
        code, _, _ = self.run_sweep()                           # the sweep stops the dead scope, removes db1
        self.assertEqual(code, 0)
        code, out, _ = self.run_leftovers()
        self.assertNotIn('heavy-node-0a1b2c3d.scope', out)
        self.assertNotIn(' db1 ', out)
        self.assertIn('old-db', out)                            # never the sweep's to remove
        self.assertTrue(self.host.exists(2001) and self.host.exists(2002))

    def test_heavy_leftovers_from_the_wrapper_looks_only(self):
        # through bin/heavy, on this machine's own processes: it looks, never stops, and needs no sweep settings
        # (a machine with none uses the defaults); never the machine's Docker (HEAVY_DOCKER names no program)
        env = dict(os.environ, HEAVY_DOCKER=os.path.join(self.root, 'no-docker'), HOME=self.root)
        r = subprocess.run([HEAVY, 'leftovers', '--older-than', '30d', '--json'], capture_output=True, text=True,
                           timeout=120, env=env)
        if r.returncode == 1 and 'nothing checked' in r.stderr:
            self.skipTest(f"this machine's machine file is refused: {r.stderr.strip()}")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual((data['v'], data['olderThanSeconds']), (1, 30 * 86400))
        self.assertIn('docker: not installed; containers not checked', data['notes'])
        self.assertFalse(os.path.exists(os.path.join(self.root, '.local')))     # no report folder, no log
        r = subprocess.run([HEAVY, 'leftovers', '--older-than', 'soon'], capture_output=True, text=True, timeout=60,
                           env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn('usage: heavy leftovers', r.stderr)

    def test_leftovers_with_docker_missing_or_down_still_names_the_processes(self):
        self.leftover_host()
        code, out, _ = self.run_leftovers(docker=False)
        self.assertEqual(code, 0)
        self.assertIn('pid 2001', out)
        self.assertIn('note: docker: not installed; containers not checked', out)
        self.host.load()['dockerDown'] = True
        self.host.save()
        code, out, _ = self.run_leftovers()
        self.assertEqual(code, 0)
        self.assertIn('pid 2002', out)
        self.assertIn('Cannot connect to the Docker daemon', out)

    # ---------- containers ----------

    def test_container_whose_owner_pid_is_gone_is_removed(self):
        cid = self.host.container('a', 'db1', 3 * 86400, owner=f'uid={UID},pid=4242,start=77')
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.host.calls('docker', 'rm'), [['docker', 'rm', '-f', '-v', '--', self.host.full[cid]]])
        self.assertIn(f'removed: container {cid} db1 (mariadb:11, 3d0h old, running); owner pid 4242 is gone', out)
        self.assertIn('1 containers removed', out)

    def test_container_with_a_living_owner_is_kept(self):
        start = self.orphan(4242, 'python3 testrunner', age=3600)
        self.host.container('a', 'db1', 3600, owner=f'uid={UID},pid=4242,start={start}')
        self.host.container('b', 'db2', 3600, owner=f'uid={UID},scope=heavy-gradle-0a1b2c3d.scope')
        self.host.add(3000, SERVICE, 'python3', 'python3 heavy gradle', f'{CG}/app.slice/t3code.service', 3600)
        self.host.add(3001, 3000, 'java', 'java gradle', f'{CG}/heavy.slice/heavy-gradle-0a1b2c3d.scope', 3600)
        self.run_sweep()
        self.nothing_stopped()

    def test_container_whose_owner_pid_was_reused_is_removed(self):
        start = self.orphan(4242, 'python3 something-else', age=60)
        cid = self.host.container('a', 'db1', 3600, owner=f'uid={UID},pid=4242,start={start - 999}')
        self.run_sweep()
        self.assertEqual(self.host.calls('docker', 'rm'), [['docker', 'rm', '-f', '-v', '--', self.host.full[cid]]])

    def test_container_whose_scope_is_gone_or_stopped_is_removed(self):
        gone = self.host.container('a', 'db1', 3600, owner=f'uid={UID},scope=heavy-old-0a1b2c3d.scope')
        self.orphan(3002, 'node worker.js', unit='heavy.slice/heavy-dead-0a1b2c3d.scope', age=1200)
        dead = self.host.container('b', 'db2', 3600, owner=f'uid={UID},scope=heavy-dead-0a1b2c3d.scope')
        self.run_sweep()
        self.assertEqual(sorted(c[-1] for c in self.host.calls('docker', 'rm')), sorted([self.host.full[gone], self.host.full[dead]]))
        self.assertFalse(self.host.exists(3002))

    def test_container_labelled_in_a_kept_scope_is_only_reported(self):
        # #193: `HEAVY_KEEP=1 heavy ./db-up.sh` labels its container with the kept scope and exits; systemd then
        # drops the empty scope, but the container was kept on purpose
        kept = self.heavy_scope_name('./db-up.sh', keep=True)
        cid = self.host.container('a', 'db1', 3 * 86400, owner=f'uid={UID},scope={kept}')
        self.host.container('b', 'db2', 3 * 86400, running=False, owner=f'uid={UID},scope={kept}')
        young = self.host.container('c', 'db3', 60, owner=f'uid={UID},scope={kept}')
        # a kept scope that is still there: its container is in use, so not reported at all
        live = 'heavy-keep-server-0a1b2c3d.scope'
        self.orphan(3002, 'sleep 1000', unit=self.scope(live))
        self.host.load()['units'][live] = {'ActiveState': 'active'}
        self.host.save()
        in_use = self.host.container('d', 'db4', 3 * 86400, owner=f'uid={UID},scope={live}')
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.nothing_stopped()
        self.assertIn(f'report only: container {cid} db1', out)
        self.assertIn(f'owner {kept} was kept on purpose (HEAVY_KEEP=1)', out)
        self.assertIn('report only: container ' + 'b' * 12 + ' db2', out)
        self.assertNotIn(young, out)
        self.assertNotIn(in_use, out)
        self.assertIn('0 containers removed, 3 reported', out)            # the live scope's process is the 3rd

    def test_young_container_whose_owner_is_gone_waits(self):
        self.host.container('a', 'db1', 60, owner=f'uid={UID},pid=4242,start=77')
        self.run_sweep()
        self.nothing_stopped()

    def test_unlabelled_container_is_only_reported(self):
        cid = self.host.container('a', 'mariadb-test-1', 3 * 86400)
        self.host.container('b', 'young', 60)
        self.host.container('c', 'stopped-one', 3 * 86400, running=False)
        self.host.container('d', 'dev-db', 3 * 86400)
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.nothing_stopped()
        self.assertIn(f'report only: container {cid} mariadb-test-1', out)
        self.assertIn('no owner label', out)
        self.assertEqual(out.count('container '), 1)

    def test_bad_owner_label_is_only_reported(self):
        self.host.container('a', 'db1', 3600, owner='pid=4242')
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertIn("bad owner label 'pid=4242'", out)

    def test_other_users_container_is_untouched(self):
        self.host.container('a', 'db1', 3600, owner=f'uid={UID + 1},pid=4242,start=77')
        code, out, _ = self.run_sweep()
        self.nothing_stopped()
        self.assertNotIn('db1', out)

    def test_exited_labelled_container_is_removed_too(self):
        cid = self.host.container('a', 'db1', 3600, running=False, owner=f'uid={UID},pid=4242,start=77')
        self.run_sweep()
        self.assertEqual(self.host.calls('docker', 'rm'), [['docker', 'rm', '-f', '-v', '--', self.host.full[cid]]])

    def test_container_already_gone_is_fine(self):
        cid = self.host.container('a', 'db1', 3600, owner=f'uid={UID},pid=4242,start=77')
        self.host.container('b', 'db2', 3600, owner=f'uid={UID},pid=4242,start=77', goneBeforeInspect=True)
        self.host.state['vanishOnRm'] = [self.host.full[cid]]
        self.host.save()
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0, out)
        self.assertIn(f'already gone: container {cid}', out)
        self.assertNotIn('db2', out)

    def test_container_is_removed_by_its_full_id_never_by_a_name_or_a_prefix(self):
        # docker reads a reference as a full id, then a name, then an id prefix: another container may be NAMED
        # like this one's 12-character id (#183 security finding 1)
        cid = self.host.container('a', 'db1', 3600, owner=f'uid={UID},pid=4242,start=77')
        self.host.container('b', cid, 3600, owner=f'uid={UID + 1},pid=1,start=1')     # another user's, named cid
        code, out, _ = self.run_sweep()
        self.assertEqual(self.host.calls('docker', 'rm'), [['docker', 'rm', '-f', '-v', '--', self.host.full[cid]]])
        names = [c['Name'] for c in self.host.load()['containers']]
        self.assertEqual(names, ['/' + cid], out)
        self.assertIn(f'removed: container {cid} db1', out)

    def test_container_name_and_label_text_is_cut_and_masked(self):
        self.host.container('a', 'x' * 200, 3600, owner='token=ghp_SECRETVALUE123')
        code, out, _ = self.run_sweep()
        self.assertNotIn('ghp_SECRETVALUE123', out)
        self.assertNotIn('x' * 61, out)

    def test_no_docker_or_docker_down_still_sweeps_processes(self):
        self.orphan(2001, 'python3 -m pytest', cpu=99)
        code, out, _ = self.run_sweep(docker=False)
        self.assertEqual(code, 0)
        self.assertIn('note: docker: not installed; containers not checked', out)
        self.assertEqual(self.signalled(), [2001])
        self.host.load()['dockerDown'] = True
        self.host.save()
        self.orphan(2002, 'python3 -m pytest', cpu=99)
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.assertIn('Cannot connect to the Docker daemon', out)
        self.assertEqual(self.signalled(), [2001, 2002])


    def stray_store(self):
        store = os.path.join(self.shm, '.pnpm-store')
        os.makedirs(os.path.join(store, 'v11', 'files', '00'))
        with open(os.path.join(store, 'v11', 'files', '00', 'pkg'), 'w') as f:
            f.write('x')
        return store

    def test_a_stray_pnpm_store_in_memory_that_nothing_uses_is_removed(self):
        # 12-13: /dev/shm/.pnpm-store (4.1 GB) outlived its worktree and filled swap
        store = self.stray_store()
        code, out, _ = self.run_sweep('--dry-run')
        self.assertIn(f'would remove: {store}', out)
        self.assertTrue(os.path.isdir(store))
        code, out, _ = self.run_sweep()
        self.assertEqual(code, 0)
        self.assertIn(f'removed: {store}', out)
        self.assertIn('1 pnpm stores removed', out)
        self.assertFalse(os.path.lexists(store))
        self.assertTrue(os.path.isdir(self.shm))
        code, out, _ = self.run_sweep()             # again: nothing left to do
        self.assertNotIn(store, out)

    def test_a_pnpm_store_in_use_or_not_this_users_is_kept(self):
        store = self.stray_store()
        d = os.path.join(self.host.proc, '2001')
        self.orphan(2001, 'node /usr/lib/pnpm.cjs install')     # pnpm in a worktree on the tmpfs
        os.symlink(os.path.join(self.shm, 'wt'), os.path.join(d, 'cwd'))
        code, out, _ = self.run_sweep()
        self.assertIn(f'report only: {store}', out)
        self.assertIn('runs pnpm on', out)
        self.assertTrue(os.path.isdir(store))
        self.host.kill(2001)
        self.orphan(2002, 'node build.js')                      # holds a file of the store open (lsof's answer)
        os.makedirs(os.path.join(self.host.proc, '2002', 'fd'))
        os.symlink(os.path.join(store, 'v11', 'files', '00', 'pkg'), os.path.join(self.host.proc, '2002', 'fd', '3'))
        code, out, _ = self.run_sweep()
        self.assertIn('has a file in it', out)
        self.assertTrue(os.path.isdir(store))
        self.host.kill(2002)
        # Flag-attached mount path (--dir=/dev/shm/wt or -C/dev/shm/wt) when pnpm runs from a disk cwd still counts.
        self.orphan(2003, ['node', '/usr/lib/pnpm.cjs', 'install', f'--dir={self.shm}/wt'])
        os.symlink(self.root, os.path.join(self.host.proc, '2003', 'cwd'))
        code, out, _ = self.run_sweep()
        self.assertIn(f'report only: {store}', out)
        self.assertIn('runs pnpm on', out)
        self.assertTrue(os.path.isdir(store))
        self.host.kill(2003)
        # Dumpable same-UID process whose /proc/<pid>/fd is unreadable (EACCES, owned by self.uid) still fails closed.
        self.orphan(2004, 'node build.js')
        fd_2004 = os.path.join(self.host.proc, '2004', 'fd')
        os.makedirs(fd_2004)
        os.chmod(fd_2004, 0o000)
        self.addCleanup(lambda: os.path.isdir(fd_2004) and os.chmod(fd_2004, 0o700))
        code, out, _ = self.run_sweep()
        self.assertIn('could not be read', out)
        self.assertTrue(os.path.isdir(store))
        os.chmod(fd_2004, 0o700)
        self.host.kill(2004)
        # Stacked mount: ext4 mounted on top of tmpfs at self.shm hides tmpfs, so memory_mounts() skips it.
        esc = self.shm.replace(' ', r'\040')
        with open(self.mountinfo, 'a') as f:
            f.write(f'99 1 8:1 / {esc} rw,relatime - ext4 /dev/sda1 rw\n')
        code, out, _ = self.run_sweep()
        self.assertNotIn(store, out)
        self.assertTrue(os.path.isdir(store))
        with open(self.mountinfo, 'w') as f:
            f.write(f'21 1 0:20 / / rw - ext4 /dev/sda1 rw\n'
                    f'30 21 0:30 / {esc} rw,nosuid - tmpfs tmpfs rw\n')
        sweep = self.sweep()
        sweep.uid = UID + 1                                     # another user's store: not even reported
        code, out, _ = self.run_sweep(sweep=sweep)
        self.assertNotIn(store, out)
        self.assertTrue(os.path.isdir(store))

    def test_non_dumpable_same_uid_process_does_not_block_stray_pnpm_store_removal(self):
        # ssh-agent / gpg-agent / sshd have PR_SET_DUMPABLE=0: Linux makes /proc/<pid>/{fd,cwd,root,maps} root-owned
        # (st_uid=0) and returns EACCES to the same UID. Non-pnpm non-dumpable daemons must not keep stray stores stuck
        # report-only, while a non-dumpable pnpm process still fails closed.
        store = self.stray_store()
        self.orphan(2010, 'gpg-agent --daemon')
        fd_2010 = os.path.join(self.host.proc, '2010', 'fd')
        os.makedirs(fd_2010)
        os.chmod(fd_2010, 0o000)
        self.addCleanup(lambda: os.path.isdir(fd_2010) and os.chmod(fd_2010, 0o700))
        real_lstat = os.lstat

        def fake_lstat(path, *a, **kw):
            st = real_lstat(path, *a, **kw)
            if path.startswith(os.path.join(self.host.proc, '2010') + '/') or path.startswith(
                    os.path.join(self.host.proc, '2011') + '/'):
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, 0, 0,
                                       st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
            return st

        # A non-dumpable pnpm process still fails closed (keeps store).
        self.orphan(2011, 'node /usr/lib/pnpm.cjs install')
        fd_2011 = os.path.join(self.host.proc, '2011', 'fd')
        os.makedirs(fd_2011)
        os.chmod(fd_2011, 0o000)
        self.addCleanup(lambda: os.path.isdir(fd_2011) and os.chmod(fd_2011, 0o700))
        with mock.patch.object(os, 'lstat', side_effect=fake_lstat):
            code, out, _ = self.run_sweep()
            self.assertEqual(code, 0)
            self.assertIn(f'report only: {store}', out)
            self.assertTrue(os.path.isdir(store))
            os.chmod(fd_2011, 0o700)
            self.host.kill(2011)
            # Only gpg-agent remains: stray store is removed cleanly.
            code, out, _ = self.run_sweep()
            self.assertEqual(code, 0)
            self.assertIn(f'removed: {store}', out)
            self.assertFalse(os.path.lexists(store))
        os.chmod(fd_2010, 0o700)

    def disk_store(self):
        """A store at the root of a fake ext4 mount: one file a checkout links, one no checkout links (8 KiB)."""
        disk = os.path.join(self.root, 'disk')
        files = os.path.join(disk, '.pnpm-store', 'v11', 'files', '00')
        os.makedirs(files)
        os.makedirs(os.path.join(disk, 'wt', 'node_modules'))
        with open(os.path.join(files, 'linked'), 'w') as f:
            f.write('x')
        os.link(os.path.join(files, 'linked'), os.path.join(disk, 'wt', 'node_modules', 'linked'))
        with open(os.path.join(files, 'unlinked'), 'wb') as f:
            f.write(b'y' * 8192)
        with open(self.mountinfo, 'a') as f:
            f.write(f'40 21 8:2 / {disk} rw - ext4 /dev/sdb1 rw\n')
        pnpm = os.path.join(self.root, 'pnpm')
        with open(pnpm, 'w') as f:      # pnpm's prune: drop the store files no checkout links (link count 1)
            f.write(f"""#!{sys.executable} -I
import os, sys
open({os.path.join(self.root, 'pnpm-calls')!r}, 'a').write(' '.join(sys.argv[1:]) + chr(10))
store = sys.argv[sys.argv.index('--store-dir') + 1] + '/v11'
if sys.argv[1:3] == ['store', 'path']:
    print(store)
elif sys.argv[1:3] == ['store', 'prune']:
    for root, _, names in os.walk(store + '/files'):
        for n in names:
            if os.lstat(os.path.join(root, n)).st_nlink == 1:
                os.unlink(os.path.join(root, n))
""")
        os.chmod(pnpm, 0o755)
        return disk, os.path.join(disk, '.pnpm-store'), files, pnpm

    def pnpm_calls(self):
        with contextlib.suppress(FileNotFoundError), open(os.path.join(self.root, 'pnpm-calls')) as f:
            return [line.split()[1] for line in f]
        return []

    def disk_sweep(self, pnpm):
        s = self.sweep()
        s.pnpm = pnpm
        return s

    def test_a_pnpm_store_on_disk_is_pruned_of_what_no_checkout_links_never_removed(self):
        # 12-27: a worktree image's store held 4.9 GB that no checkout linked, and the image took no more agents
        disk, store, files, pnpm = self.disk_store()
        code, out, _ = self.run_sweep(sweep=self.disk_sweep(pnpm))      # under the default 1024 MiB: not named
        self.assertNotIn(store, out)
        self.cfg['storePruneMiB'] = 0
        self.write_machine()
        code, out, _ = self.run_sweep('--dry-run', sweep=self.disk_sweep(pnpm))
        self.assertIn(f'would prune: {store}', out)
        self.assertEqual(self.pnpm_calls(), [])
        code, out, _ = self.run_sweep(sweep=self.disk_sweep(pnpm))
        self.assertEqual(code, 0, out)
        self.assertIn(f'pruned, ', out)
        self.assertIn('1 pnpm stores pruned', out)
        self.assertEqual(self.pnpm_calls(), ['path', 'prune'])
        self.assertFalse(os.path.exists(os.path.join(files, 'unlinked')))
        self.assertTrue(os.path.exists(os.path.join(files, 'linked')))
        self.assertTrue(os.path.isdir(store))
        code, out, _ = self.run_sweep(sweep=self.disk_sweep(pnpm))      # again: nothing unlinked, nothing to do
        self.assertNotIn(store, out)
        # A second mount point that reaches the same store (a bind mount) names it once.
        with open(os.path.join(files, 'unlinked'), 'wb') as f:
            f.write(b'y' * 8192)
        os.symlink(disk, os.path.join(self.root, 'bind'))
        with open(self.mountinfo, 'a') as f:
            f.write(f'41 21 8:2 / {os.path.join(self.root, "bind")} rw - ext4 /dev/sdb1 rw\n')
        code, out, _ = self.run_sweep('--dry-run', sweep=self.disk_sweep(pnpm))
        self.assertEqual(out.count('would prune'), 1, out)

    def test_a_pnpm_store_on_disk_in_use_or_without_pnpm_is_not_pruned(self):
        disk, store, files, pnpm = self.disk_store()
        self.cfg['storePruneMiB'] = 0
        self.write_machine()
        manager_fd = os.path.join(self.host.proc, str(MANAGER), 'fd')    # the user manager's caps hide its /proc
        os.makedirs(manager_fd, exist_ok=True)
        os.chmod(manager_fd, 0o000)
        self.addCleanup(os.chmod, manager_fd, 0o700)
        self.orphan(2001, 'node /usr/lib/pnpm.cjs install')     # an install in a worktree on that disk
        os.symlink(os.path.join(disk, 'wt'), os.path.join(self.host.proc, '2001', 'cwd'))
        code, out, _ = self.run_sweep(sweep=self.disk_sweep(pnpm))
        self.assertIn(f'report only: {store}', out)
        self.assertIn('runs pnpm on', out)
        self.assertEqual(self.pnpm_calls(), [])
        self.assertTrue(os.path.exists(os.path.join(files, 'unlinked')))
        self.host.kill(2001)
        code, out, _ = self.run_sweep('--dry-run', sweep=self.disk_sweep(pnpm))
        self.assertIn(f'would prune: {store}', out)
        code, out, _ = self.run_sweep(sweep=self.disk_sweep(os.path.join(self.root, 'no-pnpm')))
        self.assertEqual(code, 1)
        self.assertIn('not pruned: no pnpm found', out)
        self.assertTrue(os.path.exists(os.path.join(files, 'unlinked')))
        sweep = self.disk_sweep(pnpm)
        sweep.uid = UID + 1                                     # another user's store: not even named
        code, out, _ = self.run_sweep(sweep=sweep)
        self.assertNotIn(store, out)


class Label(unittest.TestCase):
    def setUp(self):
        old = os.environ.pop('HEAVY_SCOPE', None)
        self.addCleanup(lambda: os.environ.__setitem__('HEAVY_SCOPE', old) if old else os.environ.pop('HEAVY_SCOPE', None))
        self.proc = tempfile.mkdtemp(prefix='heavy-label-test-')
        self.addCleanup(shutil.rmtree, self.proc, True)
        self.fake(os.getppid(), 'python3')
        self.cgroup('/user.slice/app.slice/t3code.service')
        # under heavy, the real `heavy docker-label` below notes this test's scope for the heavy running it; an
        # installed heavy from before the notes would leave it, so a note this test made goes again
        with open('/proc/self/cgroup') as f:
            leaf = REAL.unit_of(''.join(line[3:].strip() for line in f if line.startswith('0::')))
        if REAL.is_heavy_scope(leaf):
            for base in filter(None, REAL.note_bases()):
                note = os.path.join(base, 'heavy', 'labelled', leaf)
                if not os.path.lexists(note):
                    self.addCleanup(lambda note=note: os.path.lexists(note) and os.unlink(note))

    def fake(self, pid, comm, uid=UID, start=4321):
        d = os.path.join(self.proc, str(pid))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'stat'), 'w') as f:
            f.write(f'{pid} ({comm}) S 1 ' + ' '.join(['0'] * 17) + f' {start} ' + ' '.join(['0'] * 20) + '\n')
        with open(os.path.join(d, 'status'), 'w') as f:
            f.write(f'Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n')

    def cgroup(self, path):
        os.makedirs(os.path.join(self.proc, 'self'), exist_ok=True)
        with open(os.path.join(self.proc, 'self', 'cgroup'), 'w') as f:
            f.write(f'0::{path}\n')

    def test_owner_value_heavy_scope_first_then_the_parent_process(self):
        os.environ['HEAVY_SCOPE'] = 'heavy-pytest-0a1b2c3d.scope'
        # in another unit's cgroup (it left heavy's scope): the variable is only inherited, the parent owns it
        self.assertEqual(REAL.owner_value(proc=self.proc), f'uid={UID},pid={os.getppid()},start=4321')
        self.cgroup('/')                # a cgroup namespace's root: the cgroup cannot be told, HEAVY_SCOPE then
        self.assertEqual(REAL.owner_value(proc=self.proc), f'uid={UID},scope=heavy-pytest-0a1b2c3d.scope')
        os.environ['HEAVY_SCOPE'] = 'not-a-heavy-scope; rm -rf'
        self.assertEqual(REAL.owner_value(proc=self.proc), f'uid={UID},pid={os.getppid()},start=4321')
        os.environ.pop('HEAVY_SCOPE')
        self.cgroup('/user.slice/heavy.slice/heavy-gradle-0a1b2c3d.scope')
        self.assertEqual(REAL.owner_value(proc=self.proc), f'uid={UID},scope=heavy-gradle-0a1b2c3d.scope')
        with open(f'/proc/{os.getpid()}/stat') as f:
            stat = f.read()
        start = int(stat[stat.rfind(')') + 2:].split()[19])
        self.assertEqual(REAL.owner_value(pid=os.getpid()), f'uid={UID},pid={os.getpid()},start={start}')

    def test_a_shell_or_script_runner_as_the_owner_is_refused(self):
        # `docker run --label "$(heavy docker-label)"` in a setup script: the shell exits, the test goes on (#183 F2)
        for comm in ('bash', 'sh', 'make', 'npm', 'env'):
            with self.subTest(comm=comm):
                self.fake(os.getppid(), comm)
                with self.assertRaises(REAL.LabelRefused) as cm:
                    REAL.owner_value(proc=self.proc)
                self.assertIn('--owner-pid', str(cm.exception))
        self.fake(4242, 'bash')                 # named on purpose: taken
        self.assertEqual(REAL.owner_value(pid=4242, proc=self.proc), f'uid={UID},pid=4242,start=4321')

    def test_a_process_that_left_heavys_scope_under_a_shell_is_told_to_name_its_owner(self):
        # systemd-run --scope sh -c 'docker run --label "$(heavy docker-label)" ...' from inside a heavy command: the
        # shell exits at once, so it cannot own the container; the message says why (not "run it under heavy", it is)
        os.environ['HEAVY_SCOPE'] = 'heavy-a-0a1b2c3d.scope'
        self.fake(os.getppid(), 'sh')
        self.cgroup('/user.slice/app.slice/run-r0a1b2c3d.scope')
        with self.assertRaises(REAL.LabelRefused) as cm:
            REAL.owner_value(proc=self.proc)
        self.assertIn("left heavy's scope heavy-a-0a1b2c3d.scope (it runs in run-r0a1b2c3d.scope)", str(cm.exception))
        self.assertIn('--owner-pid', str(cm.exception))
        os.environ.pop('HEAVY_SCOPE')       # not under heavy at all: the plain advice
        with self.assertRaises(REAL.LabelRefused) as cm:
            REAL.owner_value(proc=self.proc)
        self.assertIn('run the test under heavy', str(cm.exception))
        # a refusal prints nothing on stdout: `--label "$(heavy docker-label)"` is then empty, and docker run refuses
        # an empty label, so no container starts without an owner
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(REAL, 'owner_value', side_effect=REAL.LabelRefused('x')):
            self.assertEqual(REAL.label_main([], out=out, err=err), 1)
        self.assertEqual(out.getvalue(), '')

    def notes(self):
        """Temporary folders for the notes of note_label: (run folder, state folder) and their HEAVY_MARKS ids."""
        root = tempfile.mkdtemp(prefix='heavy-notes-')
        self.addCleanup(shutil.rmtree, root, True)
        run_base = os.path.join(root, 'run', str(UID))
        os.makedirs(run_base, 0o700)
        for name, value in (('RUNTIME_ROOT', os.path.join(root, 'run')), ('STATE_ROOT', os.path.join(root, 'state'))):
            patcher = mock.patch.object(REAL, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        run, state = (os.path.join(run_base, 'heavy', 'labelled'), os.path.join(root, 'state', 'heavy', 'labelled'))
        for d in (run, state):
            os.makedirs(d, 0o700)
            for x in (d, os.path.dirname(d), os.path.dirname(os.path.dirname(d))):   # makedirs: umask's mode
                os.chmod(x, 0o700)
        ids = {d: f'{os.stat(d).st_dev}:{os.stat(d).st_ino}' for d in (run, state)}
        return run, state, ids

    def test_the_note_goes_where_heavy_reads_it(self):
        # bin/heavy passes HEAVY_MARKS (device:inode of the folders it reads); a note in any other folder is never
        # read, so heavy would skip Docker and leave the container to the sweep (#744 item 8)
        unit = 'heavy-sh-0a1b2c3d.scope'
        value = f'uid={UID},scope={unit}'
        run, state, ids = self.notes()
        both = f'{ids[run]},{ids[state]}'
        self.assertEqual(REAL.note_label(value, both), '')                  # the usual case: /run/user
        self.assertEqual((os.listdir(run), os.listdir(state)), ([unit], []))
        self.assertEqual(REAL.note_label(value, both), '')                  # runs again: the same one note
        self.assertEqual((os.listdir(run), os.listdir(state)), ([unit], []))
        os.unlink(os.path.join(run, unit))
        # the /run/user this process sees is not heavy's (a sandbox's own mount namespace): the state folder then
        self.assertEqual(REAL.note_label(value, ids[state]), '')
        self.assertEqual((os.listdir(run), os.listdir(state)), ([], [unit]))
        os.unlink(os.path.join(state, unit))
        os.chmod(run, 0o777)                                               # /run/user unusable: the same
        self.assertEqual(REAL.note_label(value, both), '')
        self.assertEqual((os.listdir(run), os.listdir(state)), ([], [unit]))
        os.unlink(os.path.join(state, unit))
        # heavy reads neither: no note anywhere, and why (docker-label warns; the sweep removes the container later)
        os.chmod(run, 0o700)
        problem = REAL.note_label(value, '1:1')
        self.assertIn('not the folder heavy reads', problem)
        self.assertEqual((os.listdir(run), os.listdir(state)), ([], []))
        # no HEAVY_MARKS (an older heavy, or one with no such folder: it asks Docker after every run): /run/user only
        self.assertEqual(REAL.note_label(value, ''), '')
        self.assertEqual((os.listdir(run), os.listdir(state)), ([unit], []))
        os.unlink(os.path.join(run, unit))
        os.chmod(run, 0o777)
        self.assertIn('not a folder only this user can write', REAL.note_label(value, ''))
        self.assertEqual(os.listdir(state), [])
        os.chmod(run, 0o700)
        self.assertEqual(REAL.note_label(f'uid={UID},pid=1,start=2', both), '')   # a process owner: no note
        self.assertEqual((os.listdir(run), os.listdir(state)), ([], []))

    def test_no_state_note_under_a_local_folder_others_can_write_or_a_linked_one(self):
        # #771 nit: docker-label checks the state base's parent (~/.local) as bin/heavy own_folder does
        unit = 'heavy-sh-0a1b2c3d.scope'
        value = f'uid={UID},scope={unit}'
        run, state, ids = self.notes()
        local = os.path.dirname(os.path.dirname(os.path.dirname(state)))      # the state base's parent
        os.chmod(local, 0o777)
        self.addCleanup(os.chmod, local, 0o700)
        self.assertIn('not a folder only this user can write', REAL.note_label(value, ids[state]))
        self.assertEqual(os.listdir(state), [])
        os.chmod(local, 0o700)
        self.assertEqual(REAL.note_label(value, ids[state]), '')
        self.assertEqual(os.listdir(state), [unit])
        os.unlink(os.path.join(state, unit))
        linked = os.path.join(local, 'linked')                                  # the parent a link to it
        os.symlink(local, linked)
        with mock.patch.object(REAL, 'STATE_ROOT', os.path.join(linked, 'state')):
            self.assertIn('not a folder only this user can write', REAL.note_label(value, ids[state]))
        self.assertEqual(os.listdir(state), [])

    def test_another_users_owner_pid_is_refused(self):
        # the sweep sees only its own user's processes: it would count the owner as gone and remove the container
        self.fake(4242, 'python3', uid=UID + 1)
        with self.assertRaises(REAL.LabelRefused):
            REAL.owner_value(pid=4242, proc=self.proc)
        self.fake(os.getppid(), 'python3', uid=UID + 1)
        with self.assertRaises(REAL.LabelRefused):
            REAL.owner_value(proc=self.proc)
        if UID != 0:
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(REAL.label_main(['--value', '--pid', '1'], out=out, err=err), 1, out.getvalue())
            self.assertIn('belongs to uid 0', err.getvalue())
            self.assertEqual(out.getvalue(), '')

    def test_cli_and_round_trip_through_the_sweep_rules(self):
        env = dict(os.environ, HEAVY_SCOPE='')
        for flag in ('--owner-pid', '--pid'):
            r = subprocess.run([sys.executable, '-I', '-B', HEAVY, 'docker-label', flag, str(os.getpid())],
                               capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            key, _, value = r.stdout.strip().partition('=')
            self.assertEqual(key, LABEL)
            owner = REAL.parse_owner(value)
            self.assertEqual((owner['uid'], owner['pid']), (UID, os.getpid()))
        # HEAVY_SCOPE names a scope this test is not in: its own cgroup decides (its own heavy scope, else its parent)
        r = subprocess.run([sys.executable, '-I', '-B', HEAVY, 'docker-label', '--value'], capture_output=True,
                           text=True, env=dict(env, HEAVY_SCOPE='heavy-a-0a1b2c3d.scope'), timeout=60)
        with open('/proc/self/cgroup') as f:
            leaf = REAL.unit_of(''.join(line[3:].strip() for line in f if line.startswith('0::')))
        self.assertEqual(r.stdout, f'uid={UID},scope={leaf}\n' if REAL.is_heavy_scope(leaf) else
                         f'uid={UID},pid={os.getpid()},start={REAL.read_owner(os.getpid())[1]}\n', r.stderr)
        r = subprocess.run([sys.executable, '-I', '-B', HEAVY, 'docker-label', '--pid'], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 2)

    def test_label_from_a_setup_script(self):
        """The README's way for a setup script: --owner-pid of the long-lived test process ($PPID here is this test).
        Without it the shell is refused (outside heavy; under heavy the scope is the owner)."""
        env = {k: v for k, v in os.environ.items() if k != 'HEAVY_SCOPE'}
        cmd = f'"{sys.executable}" -I -B "{HEAVY}" docker-label --value'
        r = subprocess.run(['bash', '-c', f'v=$({cmd} --owner-pid "$PPID") && echo "$v"; true'],
                           capture_output=True, text=True, env=env, timeout=60)
        owner = REAL.parse_owner(r.stdout.strip())
        self.assertEqual(owner['pid'], os.getpid(), r.stderr)
        r = subprocess.run(['bash', '-c', f'v=$({cmd}) && echo "$v"; true'], capture_output=True, text=True, env=env,
                           timeout=60)
        owner = REAL.parse_owner(r.stdout.strip())
        if owner is not None and 'scope' in owner:
            self.skipTest('runs inside a heavy scope: the scope is the owner')
        self.assertIsNone(owner, r.stdout)
        self.assertIn('is a shell or a script runner', r.stderr)


class RealSignal(unittest.TestCase):
    """The real pidfd path, on a child process this test starts."""

    def test_signals_exactly_that_process_and_never_a_reused_pid(self):
        s = REAL.Sweep()
        s.stop_grace = 2
        child = subprocess.Popen(['sleep', '60'])
        self.addCleanup(lambda: (child.kill(), child.wait(timeout=60)))
        p = s.read_proc(child.pid)
        self.assertEqual(p.uid, UID)
        wrong = REAL.Proc(**{k: getattr(p, k) for k in p.__slots__})
        wrong.start += 1
        self.assertEqual(s.signal(wrong, signal.SIGTERM), 'reused')
        self.assertIsNone(child.poll())
        self.assertEqual(s.signal(p, 0), 'sent')
        stopped, reused, left = s.stop_procs([p])
        child.wait(timeout=10)
        self.assertEqual((len(stopped), reused), (1, []))


# Each rule broken on purpose in a copy of lib/heavy_sweep.py: (text, broken text, the test that must then fail)
MUTATIONS = {
    'a store in use stays': ('            if used is True:\n', '            if False:\n',
                             'test_a_pnpm_store_in_use_or_not_this_users_is_kept'),
    'pnpm between two store files keeps it': ("return f'pid {p.pid} {p.comm} runs pnpm on {mount}'", 'pass',
                                              'test_a_pnpm_store_in_use_or_not_this_users_is_kept'),
    'a store on disk is pruned only past storePruneMiB': ('if unused < max(floor, 1):', 'if unused < 1:',
        'test_a_pnpm_store_on_disk_is_pruned_of_what_no_checkout_links_never_removed'),
    "the user manager is no store user": ("if p.comm == 'systemd' and p.cgroup.endswith(", 'if False and (',
        'test_a_pnpm_store_on_disk_in_use_or_without_pnpm_is_not_pruned'),
    'a store on disk in use is not pruned': ("'action': 'report' if busy else 'prune'", "'action': 'prune'",
        'test_a_pnpm_store_on_disk_in_use_or_without_pnpm_is_not_pruned'),
    "a live scope's note stays": ('if not is_heavy_scope(name) or name in known:', 'if not is_heavy_scope(name):',
                                  'test_old_notes_of_gone_scopes_are_removed_and_no_other'),
    'a young note stays': ('and st.st_mtime < before:', ':',
                           'test_old_notes_of_gone_scopes_are_removed_and_no_other'),
    'only an empty file': ('if stat.S_ISREG(st.st_mode) and st.st_size == 0 and', 'if',
                           'test_old_notes_of_gone_scopes_are_removed_and_no_other'),
    'only a note-shaped name': ('if not is_heavy_scope(name) or name in known:', 'if name in known:',
                                'test_old_notes_of_gone_scopes_are_removed_and_no_other'),
    'only a folder of heavy\'s': ('if any(not stat.S_ISDIR', 'if False and any(not stat.S_ISDIR',
                                  'test_notes_in_a_folder_others_can_write_or_a_missing_one_are_left'),
    'its parent folders too': ('(folder, os.path.dirname(folder),\n' + ' ' * 48
                               + 'os.path.dirname(os.path.dirname(folder)))', '(folder,)',
                               'test_notes_behind_a_linked_or_open_parent_folder_or_a_link_are_left'),
    'a link is never followed': ('st = os.lstat(path)', 'st = os.stat(path)',
                                 'test_notes_behind_a_linked_or_open_parent_folder_or_a_link_are_left'),
    'notes only when the sweep acts': ('        if act:\n            pruned', '        if True:\n            pruned',
                                       'test_old_notes_of_gone_scopes_are_removed_and_no_other'),
    'owner gone (reparented)': ('if p.pid in mine or p.pid in (1, manager) or p.ppid not in orphan_parents:',
                                'if p.pid in mine or p.pid in (1, manager):',
                                'test_process_with_a_living_parent_is_left_alone'),
    'older than minAgeSeconds': ("if p.age < cfg['minAgeSeconds'] or any(", 'if False or any(',
                                 'test_young_orphan_is_left_alone'),
    'busy or long-lived': ('if not (busy or long_lived):', 'if False:',
                           'test_idle_orphan_that_is_not_long_lived_is_left_alone'),
    'only test-shaped stopped': ('elif test:', 'elif True:', 'test_not_test_shaped_is_only_reported'),
    "a unit's own process": ("if str(p.pid) in (u.get('MainPID'), u.get('ControlPID')):", 'if False:',
                             'test_a_units_own_main_process_is_left_alone'),
    'known units': ("if any(fnmatch.fnmatchcase(p.unit, g) for g in cfg['knownUnits']):", 'if False:',
                    'test_known_unit_is_left_alone'),
    'live heavy scope': ('if any(p.ppid not in orphan_parents and p.ppid not in pids for p in ps) or pids & mine:',
                         'if pids & mine:', 'test_live_heavy_scope_is_left_alone'),
    'kept scope': ('elif is_kept_scope(unit):', 'elif False:', 'test_kept_scope_is_never_stopped_only_reported'),
    'empty scope': ('if unit in members or is_kept_scope(unit):\n                continue',
                    'if True:\n                continue', 'test_empty_heavy_scope_is_stopped'),
    'never itself': ('while pid in procs and pid not in mine:', 'while False:',
                     'test_never_stops_itself_or_what_started_it'),
    'dry run default': ("act = cfg['stop'] and not dry", 'act = True',
                        'test_dry_run_is_the_default_and_stops_nothing'),
    'pid reuse': ("if cur.start != p.start or cur.uid != p.uid:\n                return 'reused'",
                  "if False:\n                return 'reused'", 'test_pid_reused_before_the_stop_is_not_signalled'),
    'lock': ('fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)', 'int(0)',
             'test_two_sweeps_at_once_the_second_does_nothing'),
    'container owner start time': ("gone = p is None or p.start != owner['start']", 'gone = p is None',
                                   'test_container_whose_owner_pid_was_reused_is_removed'),
    'container owner alive': ("if not gone or age < cfg['minAgeSeconds']:", "if age < cfg['minAgeSeconds']:",
                              'test_container_with_a_living_owner_is_kept'),
    'unlabelled only reported': ("return dict(base, action='report', why='no owner label')",
                                 "return dict(base, action='remove', why='no owner label')",
                                 'test_unlabelled_container_is_only_reported'),
    "other user's container": ("if owner['uid'] != self.uid:", 'if False:',
                               'test_other_users_container_is_untouched'),
    'sessions never stopped': ('if is_session(p) or p.pid in heavies:', 'if p.pid in heavies:',
                               'test_session_leaders_and_multiplexers_are_never_stopped'),
    'a live heavy never stopped': ('if is_session(p) or p.pid in heavies:', 'if is_session(p):',
                                   'test_a_detached_heavy_of_a_live_scope_is_never_stopped_whatever_its_age'),
    'own command matched': ('if re.search(r, own)), None)', 'if re.search(r, p.cmdline)), None)',
                            'test_only_the_own_command_is_test_shaped_never_its_arguments'),
    'tree in its own unit': ('if q is not p and (q.unit != p.unit or is_session(q) or q.pid in heavies):',
                             'if False:',
                             'test_a_tree_stops_only_its_own_unit_and_never_a_session_or_a_live_heavy_below_it'),
    'dead scope with a session': ('elif any(is_session(p) for p in ps):', 'elif False:',
                                  'test_scope_whose_heavy_is_gone_but_holds_a_session_is_only_reported'),
    "another user's scope": ('if unit in self.foreign_units:', 'if False:',
                             'test_scope_holding_only_another_users_processes_is_reported_not_stopped'),
    'keep prefix with its dash': ("KEEP_PREFIX = 'heavy-keep-'", "KEEP_PREFIX = 'heavy-keep'",
                                  'test_scope_names_from_heavy_itself_kept_never_stopped_a_command_named_keep_is_not_kept'),
    'removed by full id': ("self.remove_container(item['full_id'])", "self.remove_container(item['id'])",
                           'test_container_is_removed_by_its_full_id_never_by_a_name_or_a_prefix'),
    'report folder checked': ('problem = folder_problem(folder, s.uid)', 'problem = None',
                              'test_report_folder_others_could_change_is_refused'),
    'leftovers: no settings is the defaults': ("machine_file.read_section('heavy', self.machine_path, self.owner_uid, "
                                               "optional=optional)",
                                               "machine_file.read_section('heavy', self.machine_path, self.owner_uid)",
                                               'test_leftovers_without_the_sweep_settings_names_them_by_owner_and_age_and_stops_nothing'),
    'leftovers: one limit, busy or idle': ('cfg = dict(cfg, minAgeSeconds=limit, longLivedSeconds=limit)',
                                           'cfg = dict(cfg, minAgeSeconds=limit)',
                                           'test_leftovers_without_the_sweep_settings_names_them_by_owner_and_age_and_stops_nothing'),
    'leftovers: look only': ('plan, _counts, lines = s.run(cfg, act=False)', 'plan, _counts, lines = s.run(cfg, act=True)',
                             'test_leftovers_without_the_sweep_settings_names_them_by_owner_and_age_and_stops_nothing'),
    'leftovers: a broken file refused': ("    except MachineFileError as e:\n"
                                         "        return refuse(f'{e}; nothing checked', as_json, out, err, 'leftovers')",
                                         "    except MachineFileError as e:\n"
                                         "        cfg = dict(machine_file.fields({}, SPEC, 'x'), path='?', defaults=True)",
                                         'test_leftovers_refuses_a_broken_machine_file'),
    'leftovers: owner in json': ("'owner': item_owner(item)}", "}", 'test_leftovers_json_gives_owner_and_age'),
    'command line masked': ("cmd = redact(' '.join(own)) if own else", "cmd = ' '.join(own) if own else",
                            'test_short_secrets_inside_inline_code_never_reach_the_log_the_report_or_the_journal'),
    'only the own command shown': ("own = own_command(argv, shown=True) if not is_session(self) else argv[:1]",
                                   'own = argv',
                                   'test_secrets_and_other_arguments_never_reach_the_log_the_report_or_the_journal'),
    'inline code cut when shown': ('return argv[:1] + [a, code_text(argv[i], kind)]',
                                   'return argv[:1] + [a] + argv[i:i + 1]',
                                   'test_short_secrets_inside_inline_code_never_reach_the_log_the_report_or_the_journal'),
    'only a program-like first word': ("not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_./+-]*', words[0]):", 'False:',
                                       'test_short_secrets_inside_inline_code_never_reach_the_log_the_report_or_the_journal'),
    'kept-scope container only reported': ("if gone and is_kept_scope(owner['scope']):", 'if False:',
                                           'test_container_labelled_in_a_kept_scope_is_only_reported'),
    'kept-scope rule only once the scope is gone': ("if gone and is_kept_scope(owner['scope']):",
                                                    "if is_kept_scope(owner['scope']):",
                                                    'test_container_labelled_in_a_kept_scope_is_only_reported'),
    'bundled code option cut when shown': ('return argv[:1] + [a, code_text(argv[j], kind)]',
                                           'return argv[:1] + [a] + argv[j:j + 1]',
                                           'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'c anywhere in a shell bundle is -c': ("return ('-c' if 'c' in a else None), a.count('o') + a.count('O')",
                                           "return None, a.count('o') + a.count('O')",
                                           'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    '-o/-O in a shell bundle take a word': ("return ('-c' if 'c' in a else None), a.count('o') + a.count('O')",
                                            "return ('-c' if 'c' in a else None), 0", 'test_own_command'),
    # the display rows stay cut without it (a bundle ending in e or c is cut when shown); the own command is wrong
    'last letter of a bundle is the inline option': ('if last in INLINE[kind]:', 'if False:', 'test_own_command'),
    'attached-value words are one option': ('if attached is not None and attached < len(a) - 1:', 'if False:',
                                            'test_own_command'),
    'perl/ruby/php code is code': ("'other': {'-e', '-E', '-r', '-B', '-R'}}   # php", "'other': set()}   # php",
                                   'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'matching reads the whole text through a wrapper': ('rest = own_command(argv[i:], shown, depth + 1)',
                                                        'rest = own_command(argv[i:], True, depth + 1)',
                                                        'test_inline_code_through_a_wrapper_is_still_matched'),
    # #312
    '-O in a shell bundle takes a word too': (" + a.count('O')", '', 'test_own_command'),
    'no code word, nothing to cut': ('if shown and opt in CODE[kind] and j < len(argv):',
                                     'if shown and opt in CODE[kind]:', 'test_own_command'),
    '-0 and -l take digits': ("a = re.sub(r'(?<=[0l])[0-7]+', '', a)", 'pass',
                              'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'code of one word is only its length': ('len(words) < 2 or', '',
                                            'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'a first word only for a shell': ("kind != 'shell' or", '',
                                      'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "fish's -C takes its code": ("| NAMED_VALUES.get(name, set())", '',
                                 'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "--command is fish's -c": ("'shell': {'-c', '--command'}, 'other'", "'shell': {'-c'}, 'other'",
                               'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'env -S splits its string': ('if split is not None:', 'if False:',
                                 'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "an option's value never starts with '-'": ("j += j < len(argv) and not argv[j].startswith('-')",
                                                'j += j < len(argv)',
                                                'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    # #328 lens
    'env reads its split string itself': ('return own_command(argv[:1] + split, shown, depth + 1)',
                                          'return argv[:1] + own_command(split, shown, depth + 1)',
                                          'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'env -S assignments are not the program when matching': (
        'return own_command(argv[:1] + split, shown, depth + 1)',
        'return argv[:1] + own_command(split, shown, depth + 1)',
                                                             'test_inline_code_through_a_wrapper_is_still_matched'),
    'a script word after a bundle ending in e is cut': (
        "if opt is None and shown and '-' + a[-1] in CODE[kind] and j < len(argv) and not argv[j].startswith('-'):",
        'if False:',
        'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'an option word after it is not that script': ("and j < len(argv) and not argv[j].startswith('-'):",
                                                   'and j < len(argv):', 'test_own_command'),
    "perl's -F takes the rest of its word": ("'other': 'MmIixdDrFC'}", "'other': 'MmIixdDrC'}", 'test_own_command'),
    "perl's -C takes the rest of its word": ("'other': 'MmIixdDrFC'}", "'other': 'MmIixdDrF'}", 'test_own_command'),
    # #328 lens round 2
    "after env's --, NAME=value is still env's": (
        "while name == 'env' and i < len(argv) and '=' in argv[i]:\n            i += 1",
        'pass', 'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "every assignment after env's -- is skipped": (
        "while name == 'env' and i < len(argv) and '=' in argv[i]",
        "if name == 'env' and i < len(argv) and '=' in argv[i]",
        'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "after env -S's --, NAME=value is not the program when matching": (
        "while name == 'env' and i < len(argv) and '=' in argv[i]:\n            i += 1",
        'pass', 'test_inline_code_through_a_wrapper_is_still_matched'),
    # #352
    "a word that starts with = is env's assignment too": (
        "elif a.startswith('-') or (name == 'env' and '=' in a):",
        "elif a.startswith('-') or (name == 'env' and '=' in a and not a.startswith('=')):", 'test_own_command'),
    "after env's --, a word that starts with = too": (
        "while name == 'env' and i < len(argv) and '=' in argv[i]:",
        "while name == 'env' and i < len(argv) and '=' in argv[i] and not argv[i].startswith('='):",
        'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'nesting is capped': ('if depth >= MAX_NESTING:', 'if False:',
                          'test_a_command_line_nested_too_deep_is_not_read_only_reported_the_same_each_run'),
    'the cap is MAX_NESTING deep, not one less': ('if depth >= MAX_NESTING:', 'if depth >= MAX_NESTING - 1:',
                                                  'test_a_command_line_nested_too_deep_is_not_read_only_reported_the_same_each_run'),
    'an env -S string counts as a level': (
        'return own_command(argv[:1] + split, shown, depth + 1)', 'return own_command(argv[:1] + split, shown, depth)',
        'test_a_command_line_nested_too_deep_is_not_read_only_reported_the_same_each_run'),
    'a wrapper counts as a level': ('rest = own_command(argv[i:], shown, depth + 1)',
                                    'rest = own_command(argv[i:], shown, depth)',
                                    'test_a_command_line_nested_too_deep_is_not_read_only_reported_the_same_each_run'),
    'a command line not read says why': ("test, why = None, f'{why}; not read: {e}'", 'test = None',
                                         'test_a_command_line_nested_too_deep_is_not_read_only_reported_the_same_each_run'),
    'a command line not read is shown as its program': ('except Unreadable:\n            own = argv[:1]',
                                                        'except KeyError:\n            own = argv[:1]',
                                                        'test_a_command_line_nested_too_deep_is_not_read_only_reported_the_same_each_run'),
    'the cut rule covers -E and -r': ("and '-' + a[-1] in CODE[kind] and", "and a[-1] == 'e' and",
                                      'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'a # word in env -S is a comment': ('text = text[:comment.start()]', 'pass',
                                        'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'a # word in env -S is a comment when matching': ('text = text[:comment.start()]', 'pass',
                                                      'test_inline_code_through_a_wrapper_is_still_matched'),
    # #352 lens: GNU env's rule, not shlex's
    'an env -S comment runs to the end of the string': (
        'text = text[:comment.start()]', "text = text[:comment.start()] + text[comment.start():].partition('\\n')[2]",
        'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'an env -S comment runs to the end of the string when matching': (
        'text = text[:comment.start()]', "text = text[:comment.start()] + text[comment.start():].partition('\\n')[2]",
        'test_inline_code_through_a_wrapper_is_still_matched'),
    'only a # that starts a word is a comment': (r'(?P<comment>\s#)', r'(?P<comment>[\s\S]#)', 'test_own_command'),
    'only a # that starts a word is a comment when matching': (r'(?P<comment>\s#)', r'(?P<comment>[\s\S]#)',
                                                               'test_inline_code_through_a_wrapper_is_still_matched'),
    'a # in quotes is not a comment': (r'''(?P<comment>\s#)|'[^']*'?|"(?:\\[\s\S]|[^"\\])*"?|''', r'(?P<comment>\s#)|',
                                       'test_own_command'),
    "php's -d, -c and -z take a word": ("'php': {'-d', '-c', '-z'}", "'php': set()",
                                        'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "php's -B and -R are code options": ("'other': {'-e', '-E', '-r', '-B', '-R'}}\n# of those",
                                         "'other': {'-e', '-E', '-r'}}\n# of those",
                                         'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "a shell's -c reads its code after --": ("i += 1 + (kind == 'shell' and argv[i + 1:i + 2] == ['--'])", 'i += 1',
                                             'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "a shell's -c reads its code after -- when matching": (
        "i += 1 + (kind == 'shell' and argv[i + 1:i + 2] == ['--'])", 'i += 1',
        'test_inline_code_through_a_wrapper_is_still_matched'),
    "only a shell's -c reads -- as the end of options": (
        "i += 1 + (kind == 'shell' and argv[i + 1:i + 2] == ['--'])", "i += 1 + (argv[i + 1:i + 2] == ['--'])",
        'test_own_command'),
    "only a shell bundle's c reads -- as the end of options": (
        "j += opt is not None and kind == 'shell' and argv[j:j + 1] == ['--']",
        "j += opt is not None and argv[j:j + 1] == ['--']", 'test_own_command'),
    "a shell bundle's c reads its code after --": (
        "j += opt is not None and kind == 'shell' and argv[j:j + 1] == ['--']", 'pass',
        'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    "python's --check-hash-based-pycs takes a word": ("'-Q', '--check-hash-based-pycs'}", "'-Q'}",
                                                      'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
    'docker-label: own cgroup first': ("if not leaf and is_heavy_scope(scope)", "if is_heavy_scope(scope)",
                                       'test_docker_label_names_the_scope_the_process_is_in'),
    'HEAVY_DOCKER absolute': ("self.docker = path if os.path.isabs(path) else ''", 'self.docker = path',
                              'test_heavy_docker_must_be_an_absolute_path'),
    "node's long options take a word": ("'--env-file', '--env-file-if-exists', '--title',", "'--env-file-if-exists',",
                                        'test_short_option_clusters_and_other_interpreters_never_show_their_inline_code'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        """Each rule's test runs once, on the broken code. That it passes on the real code is SweepTests' own run in
        this file: running it here again doubled this check's time (~19 of the file's ~25 s)."""
        with open(SWEEP) as f:
            source = f.read()
        for rule, (text, broken, test) in MUTATIONS.items():
            with self.subTest(rule=rule):
                self.assertEqual(source.count(text), 1, f'the red check for {rule!r} no longer matches the code')
                self.assertTrue(callable(getattr(SweepTests, test, None)), f'the red check for {rule!r} names '
                                f'{test}, which SweepTests does not have')
                cls = type('Broken', (SweepTests,), {'mod': load_sweep(source.replace(text, broken))})
                result = unittest.TestResult()
                cls(test).run(result)
                self.assertEqual(result.testsRun, 1, f'{test} did not run with the rule {rule!r} broken')
                self.assertEqual(result.skipped, [], f'{test} was skipped with the rule {rule!r} broken')
                self.assertFalse(result.wasSuccessful(), f'{test} still passes with the rule {rule!r} broken')


if __name__ == '__main__':
    unittest.main(verbosity=2)
