"""desk-install on a fake host in a temporary folder: every fixed path under PREFIX, the current user as root, and
every system command (useradd, systemctl, ssh-keygen, ...) a fake that records its arguments. A fake release folder
holds stubs of the fleet files. No root, no systemd, no network, no real user.

  python3 -I -B fork-kit/desk/tests/install.test.py
"""
import ast, contextlib, datetime, fcntl, importlib.machinery, importlib.util, io, json, os, re, shutil, stat, subprocess
import sys, tempfile, types, unittest, unittest.mock, warnings

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(KIT))
SHA1, SHA2 = 'a' * 40, 'b' * 40
HOST_KEY = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI' + 'A' * 43
MACHINE = {'version': 1, 'desk': {'pool': 'desktop', 'host': 'fleet-host.example', 'hostKey': HOST_KEY, 'slots': 2}}

# One fake for every system command: argv[1] is the command's name. Its state lives in files beside it.
FAKE = r'''
import os, sys
here = os.path.dirname(os.path.abspath(__file__))
name, args = sys.argv[1], sys.argv[2:]
with open(os.path.join(here, 'calls.log'), 'a') as f:
    f.write(' '.join([name, *args]) + '\n')
def lines(n):
    try:
        return open(os.path.join(here, n)).read().split()
    except FileNotFoundError:
        return []
def put(n, items):
    open(os.path.join(here, n), 'w').write('\n'.join(items) + '\n')
fail = lines('fail')
if name in fail:
    put('fail', [x for x in fail if x != name])   # fails once
    sys.exit(9)
if name in lines('fail-after'):   # does its work, then dies (a run stopped right after it)
    put('fail-after', [x for x in lines('fail-after') if x != name])
    put('users', lines('users') + [args[-1]])
    sys.exit(9)
def one(n, default):   # a per-user setting: the file N-USER
    try:
        return open(os.path.join(here, n + '-' + args[-1])).read().strip()
    except FileNotFoundError:
        return default
if name == 'id':   # its main group: gid-USER (1001, its own group's); its groups: groups-USER (its main group only)
    if args[-1] not in lines('users'):
        sys.exit(1)
    print({'-u': one('uid', '1001'), '-g': one('gid', '1001'), '-G': one('groups', one('gid', '1001'))}.get(args[0], ''))
if name == 'getent':   # login shell: shell-USER (nologin); password field: pw-USER (!); uid-USER; home-USER; gid-USER
    u = args[-1]
    if u not in lines('users'):
        sys.exit(2)
    if args[0] == 'passwd':
        print(f'{u}:x:' + one('uid', '1001') + ':' + one('gid', '1001') + '::' + one('home', '/nonexistent') + ':'
              + one('shell', '/usr/sbin/nologin'))
    elif args[0] == 'group':   # the group named after the user: gid 1001
        print(f'{u}:x:1001:')
    else:
        print(f'{u}:' + one('pw', '!') + ':19000:0:99999:7:::')
if name == 'useradd':
    put('users', lines('users') + [args[-1]])
if name == 'userdel':
    put('users', [u for u in lines('users') if u != args[-1]])
if name == 'ssh-keygen':
    key = args[args.index('-f') + 1]
    open(key, 'w').write('PRIVATE\n'); os.chmod(key, 0o600)
    open(key + '.pub', 'w').write('ssh-ed25519 AAAAfake desk-x\n')
if name == 'systemctl' and args[0] in ('is-active', 'is-enabled'):
    sys.exit(1 if args[-1] in lines('down') else 0)
if name == 'systemctl' and args[:3] == ['show', '-p', 'Result']:   # a unit's last result: the file `result`
    print((lines('result') or ['success'])[0])
if name == 'systemctl' and args[0] == 'list-units':   # runner units: the file `units`; `stuck` ones never stop
    print(''.join(f'{u} loaded active running runner\n' for u in lines('units')), end='')
if name == 'systemctl' and args[0] == 'stop':
    put('units', [u for u in lines('units') if u not in args[1:] or u in lines('stuck')])
if name == 'ip' and args[:2] == ['netns', 'list']:
    print(''.join(f'{n} (id: 0)\n' for n in lines('netns')), end='')
if name == 'ip' and args[:2] == ['netns', 'delete']:
    put('netns', [n for n in lines('netns') if n != args[2]])
    put('links', [n for n in lines('links') if n != 'ffh-' + args[2].rsplit('-', 1)[-1]])
if name == 'ip' and args[:2] == ['-o', 'link']:
    print(''.join(f'{i}: {n}@if2: <BROADCAST> mtu 1500\n' for i, n in enumerate(lines('links'), 5)), end='')
if name == 'ip' and args[:2] == ['link', 'delete']:
    put('links', [n for n in lines('links') if n != args[2]])
'''
FAKE_CODE = compile(FAKE, 'fake.py', 'exec')


class Commands:
    """The kit's subprocess module, but a command whose argv starts the fake runs FAKE in this process, as the
    process would (same argv, files, output and exit code) without starting a Python: one file run makes ~5000 of
    these calls, ~10 ms each as processes. Every other command (python3, bash) still runs as a process."""

    def __init__(self, fake):
        self.argv = [sys.executable, '-I', fake]

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def run(self, argv, **kw):
        if list(argv[:3]) != self.argv:
            return subprocess.run(argv, **kw)
        out, err, saved, code = io.StringIO(), io.StringIO(), sys.argv, 0
        sys.argv = [self.argv[2], *argv[3:]]
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), warnings.catch_warnings():
                warnings.simplefilter('ignore', ResourceWarning)   # as a process: its unclosed files say nothing
                exec(FAKE_CODE, {'__name__': '__main__', '__file__': self.argv[2]})
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
            if not isinstance(e.code, (int, type(None))):
                print(e.code, file=err)
        finally:
            sys.argv = saved
        return subprocess.CompletedProcess(argv, code, out.getvalue(), err.getvalue())


STUBS = {
    '.github/scripts/fork-fleet-launch.sh': '#!/bin/bash\necho "launch $*" >> {log}\n'
                                            '[ "$1" = active ] && cat {here}/active 2>/dev/null\n'
                                            'if [ "$1" = stop ]; then grep -vx "$2" {here}/active > {here}/a.new;'
                                            ' mv {here}/a.new {here}/active; fi\nexit 0\n',
    '.github/scripts/fork-fleet-walls.py': '#!/usr/bin/python3 -I\nimport sys, os\n'
                                           'v = sys.argv[1]\nif v == "os":\n'
                                           '    print("linux"); sys.exit(int(open("{here}/os-exit").read()))\n'
                                           'bad = os.path.exists("{here}/wall-fails")\n'
                                           'print("PASS  os  linux")\nprint(("FAIL  vsock  closed: open" if bad else'
                                           ' "PASS  vsock  closed"))\nsys.exit(1 if bad else 0)\n',
    '.github/scripts/fork-fleet.py': 'import sys\nprint("::error::no Runner.Worker above this hook")\nsys.exit(1)\n',
    '.github/scripts/fork-fleet-desk-agent.py': 'import os, sys\nif sys.argv[-1] == "check" and '
                                                'os.path.exists("{here}/agent-bad"):\n'
                                                '    print("bad settings", file=sys.stderr); sys.exit(2)\n'
                                                'print("settings ok")\n',
    '.github/scripts/fork-fleet-desk-wire.py': '# wire\n',
    '.github/scripts/fork-fleet-desk-seed.py': '# seed\n',
    '.github/scripts/fork-fleet-hook.sh': '#!/bin/bash\nexit 0\n',
    '.github/scripts/fork-fleet-job-paths.txt': '/usr\n',
    '.github/fork-fleet.json': json.dumps({'pools': [{'name': 'desktop'}, {'name': 'vm'}]}),
    '.github/scripts/fork-fleet-walls/linux': '#!/bin/sh\n',
    '.github/scripts/fork-fleet-walls/linux.fixture.json': '{}\n',
    '.github/scripts/fork-fleet-walls/wsl2': '#!/bin/sh\n',
    '.github/scripts/fork-fleet-walls/wsl2.fixture.json': '{}\n',
    '.github/scripts/fork-fleet-desk-agent.service': '# agent unit\n[Service]\n',
    '.github/scripts/fork-fleet-refresh.service': '# refresh unit\n[Service]\n',
    '.github/scripts/fork-fleet-refresh.timer': '# refresh timer\n[Timer]\n',
    '.github/scripts/fork-fleet-seed.service': '# seed unit\n[Service]\n',
    '.github/scripts/fork-fleet-seed.timer': '# seed timer\n[Timer]\n',
}


def slurp(path, mode='r'):
    with open(path, mode) as f:
        return f.read()


def load():
    path = os.path.join(KIT, 'sbin', 'desk-install')
    loader = importlib.machinery.SourceFileLoader('desk_install', path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader('desk_install', loader))
    loader.exec_module(mod)
    return mod


class Desk(unittest.TestCase):
    def setUp(self):
        self.umask = os.umask(0o022)
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='desk-install-test-'))
        self.addCleanup(self.close)
        self.root, self.fakes = os.path.join(self.tmp, 'root'), os.path.join(self.tmp, 'fakes')
        os.makedirs(self.fakes)
        with open(os.path.join(self.fakes, 'fake.py'), 'w') as f:
            f.write(FAKE)
        self.write(os.path.join(self.fakes, 'os-exit'), '0')
        self.source = self.release()
        self.m = load()
        self.m.PREFIX, self.m.ROOT_UID = self.root, os.geteuid()
        self.m.MACHINE = os.path.join(self.tmp, 'machine', 'machine.json')
        fake = os.path.join(self.fakes, 'fake.py')
        self.m.CMD = {k: [sys.executable, '-I', fake, k] for k in self.m.CMD}
        self.m.CMD.update(python3=[sys.executable, '-I', '-B'], bash=['bash'])
        self.m.subprocess = Commands(fake)
        self.machine(MACHINE)
        self.write(self.path('/proc/sys/net/ipv4/ip_forward'), '1\n')

    def close(self):
        os.umask(self.umask)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, text, mode=0o644):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)
        os.chmod(path, mode)

    def release(self, name='release', extra=None):
        top = os.path.join(self.tmp, name)
        for rel, text in {**STUBS, **(extra or {})}.items():
            if text is not None:
                self.write(os.path.join(top, rel), text.replace('{log}', os.path.join(self.fakes, 'calls.log'))
                           .replace('{here}', self.fakes), 0o755)
        for rel in ('fork-kit/desk/sbin/desk-install', 'fork-kit/desk/README.md', 'fork-kit/common/machine_file.py',
                    'fork-kit/common/free_contract.py', 'fork-kit/common/free/memory'):
            self.write(os.path.join(top, rel), slurp(os.path.join(REPO, rel)), 0o755)
        return top

    def machine(self, data):
        path = self.m.MACHINE
        os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
        self.write(path, json.dumps(data) if not isinstance(data, str) else data)

    def path(self, p):
        return self.root + p

    def calls(self):
        with contextlib.suppress(FileNotFoundError):
            with open(os.path.join(self.fakes, 'calls.log')) as f:
                return f.read().splitlines()
        return []

    def clear_calls(self):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.join(self.fakes, 'calls.log'))

    def run_main(self, *argv, stop_after=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.m.main(list(argv), stop_after=stop_after)
            except SystemExit as e:
                code = str(e)
        return code, out.getvalue(), err.getvalue()

    def install(self, *extra, sha=SHA1, stop_after=None, source=None):
        return self.run_main('install', '--source', source or self.source, '--sha', sha, *extra,
                             stop_after=stop_after)

    def read(self, p):
        with open(self.path(p)) as f:
            return f.read()

    def tree(self):
        """Every path under the fake root with its kind, mode and contents (no times)."""
        out = {}
        for dirpath, dirnames, filenames in os.walk(self.root):
            for name in dirnames + filenames:
                full = os.path.join(dirpath, name)
                st = os.lstat(full)
                body = slurp(full, 'rb') if stat.S_ISREG(st.st_mode) else None
                out[full[len(self.root):]] = (stat.S_IFMT(st.st_mode), st.st_mode & 0o777, body)
        return out

    def template(self):
        self.write(self.path('/opt/fork-fleet/template/runner-template/.fork-fleet-version'), '2.330.0\n')

    # ------------------------------------------------------------------------------------------------- install

    def test_fresh_install_files_settings_users_key_units(self):
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read('/opt/fork-fleet/SOURCE'), SHA1 + '\n')
        for rel in ('fork-fleet-launch.sh', 'hook.sh', 'fork-fleet.py', 'fork-fleet.json', 'fork-fleet-walls.py',
                    'fork-fleet-walls/linux', 'fork-fleet-walls/wsl2.fixture.json', 'desk-install', 'machine_file.py'):
            self.assertTrue(os.path.isfile(self.path(f'/opt/fork-fleet/{rel}')), rel)
        self.assertEqual(stat.S_IMODE(os.stat(self.path('/opt/fork-fleet/hook.sh')).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(self.path('/opt/fork-fleet/fork-fleet.json')).st_mode), 0o644)
        self.assertFalse([n for n in os.listdir(self.path('/opt/fork-fleet')) if n.startswith('.kit-stage')])
        launch = self.read('/etc/fork-fleet/launch.conf')
        self.assertTrue(launch.startswith(self.m.HEADER))
        self.assertIn('RUNNER_USERS=fork-runner-1,fork-runner-2\nALLOW_PATHS=/var/lib/fork-fleet/seeds\n', launch)
        self.assertTrue(os.path.isfile(self.path('/opt/fork-fleet/fork-fleet-desk-seed.py')))
        self.assertNotIn('RESERVE_MB', launch)
        self.assertIn('POOL=desktop\nHOST=fleet-host.example\nPORT=22\nUSER=fleet-desk\n',
                      self.read('/etc/fork-fleet/desk.conf'))
        self.assertTrue(self.read('/etc/fork-fleet/desk-known_hosts').endswith(f'fleet-host.example {HOST_KEY}\n'))
        for f, mode in (('launch.conf', 0o600), ('desk.conf', 0o600), ('desk-key', 0o600), ('desk-kit.json', 0o600)):
            self.assertEqual(stat.S_IMODE(os.stat(self.path(f'/etc/fork-fleet/{f}')).st_mode), mode, f)
        self.assertEqual(stat.S_IMODE(os.stat(self.path('/etc/fork-fleet')).st_mode), 0o700)
        self.assertIn('ssh-ed25519 AAAAfake desk-x', out)
        self.assertEqual(self.read('/etc/sysctl.d/60-fork-fleet.conf'), self.m.HEADER + 'net.ipv4.ip_forward = 1\n')
        for u in self.m.UNITS:
            self.assertTrue(self.read(f'/etc/systemd/system/{u}').startswith(self.m.HEADER), u)
        calls = self.calls()
        self.assertEqual([c for c in calls if c.startswith('useradd')], [
            f'useradd --no-create-home --home-dir /nonexistent --user-group --shell /usr/sbin/nologin fork-runner-{i}'
            for i in (1, 2)])
        self.assertEqual(self.read('/etc/cron.deny'), 'fork-runner-1\nfork-runner-2\n')
        self.assertEqual(json.loads(self.read('/etc/fork-fleet/desk-kit.json'))['createdUsers'],
                         ['fork-runner-1', 'fork-runner-2'])
        order = [c for c in calls if c.startswith(('systemctl', 'launch')) and not c.startswith('systemctl show')]
        self.assertEqual(order, ['systemctl stop t3code-fleet-refresh.timer t3code-fleet-refresh.service '
                                 't3code-fleet-seed.timer t3code-fleet-seed.service fork-fleet-desk-agent.service', 'systemctl daemon-reload',
                                 'systemctl enable --now t3code-fleet-refresh.timer t3code-fleet-seed.timer',
                                 'launch prune',
                                 'systemctl start --no-block t3code-fleet-refresh.service',
                                 'systemctl enable fork-fleet-desk-agent.service',
                                 'systemctl restart fork-fleet-desk-agent.service'])
        self.template()
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 0, out)
        self.assertTrue(out.endswith('ALL PASS\n'), out)
        self.assertIn('PASS  vsock  closed', out)
        self.assertIn('PASS  pyyaml', out)

    def test_runs_again_and_changes_nothing(self):
        self.assertEqual(self.install()[0], 0)
        self.template()
        before = self.tree()
        self.clear_calls()
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.tree(), before)
        calls = self.calls()
        self.assertFalse([c for c in calls if c.startswith(('useradd', 'ssh-keygen', 'systemctl stop',
                                                            'systemctl restart'))], calls)
        self.assertIn('systemctl start fork-fleet-desk-agent.service', calls)   # a no-op for a running agent
        self.assertNotIn('systemctl start --no-block t3code-fleet-refresh.service', calls)   # the template is there

    def test_a_changed_setting_restarts_the_agent(self):
        self.assertEqual(self.install()[0], 0)
        self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'reserveMb': 2048}})
        self.clear_calls()
        self.assertEqual(self.install()[0], 0)
        self.assertIn('systemctl restart fork-fleet-desk-agent.service', self.calls())

    def test_a_change_written_by_a_killed_run_still_restarts_the_agent(self):
        self.assertEqual(self.install()[0], 0)
        self.template()
        self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'host': 'new-host.example'}})
        self.assertIn('stopped after', str(self.install(stop_after='settings')[0]))
        code, out, _ = self.run_main('check')   # desk.conf is new, the running agent still has the old one
        self.assertEqual(code, 1)
        self.assertIn('did not restart it', out)
        self.clear_calls()
        self.assertEqual(self.install()[0], 0)
        self.assertIn('systemctl restart fork-fleet-desk-agent.service', self.calls())
        self.assertNotIn('restartPending', self.read('/etc/fork-fleet/desk-kit.json'))
        self.clear_calls()
        self.assertEqual(self.install()[0], 0)   # and once restarted, not again
        self.assertNotIn('systemctl restart fork-fleet-desk-agent.service', self.calls())

    def test_a_refused_agent_check_keeps_the_restart_for_the_next_run(self):
        self.assertEqual(self.install()[0], 0)
        self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'port': 2222}})
        self.write(os.path.join(self.fakes, 'agent-bad'), '')
        self.assertEqual(self.install()[0], 1)
        os.unlink(os.path.join(self.fakes, 'agent-bad'))
        self.clear_calls()
        self.assertEqual(self.install()[0], 0)
        self.assertIn('systemctl restart fork-fleet-desk-agent.service', self.calls())

    def test_stopped_at_any_step_the_next_run_ends_it(self):
        self.assertEqual(self.install()[0], 0)
        want = self.tree()
        for step in ('check', 'users', 'stage', 'files', 'settings', 'units'):
            with self.subTest(step=step):
                shutil.rmtree(self.root)
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(os.path.join(self.fakes, 'users'))
                self.write(self.path('/proc/sys/net/ipv4/ip_forward'), '1\n')
                code, _, _ = self.install(stop_after=step)
                self.assertIn('stopped after', str(code))
                if step in ('stage', 'files', 'settings'):
                    self.assertNotEqual(self.run_main('check')[0], 0)
                code, _, err = self.install()
                self.assertEqual(code, 0, err)
                self.assertEqual(self.tree(), want)

    def test_upgrade_replaces_changed_files_and_removes_gone_ones(self):
        self.assertEqual(self.install()[0], 0)
        launcher = os.stat(self.path('/opt/fork-fleet/fork-fleet-launch.sh')).st_ino
        new = self.release('release2', {'.github/scripts/fork-fleet-walls/wsl2': None,
                                        '.github/scripts/fork-fleet-walls/wsl2.fixture.json': None,
                                        '.github/scripts/fork-fleet-hook.sh': '#!/bin/bash\nexit 0 # new\n'})
        self.clear_calls()
        code, _, err = self.install(sha=SHA2, source=new)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read('/opt/fork-fleet/SOURCE'), SHA2 + '\n')
        self.assertFalse(os.path.exists(self.path('/opt/fork-fleet/fork-fleet-walls/wsl2')))
        self.assertIn('# new', self.read('/opt/fork-fleet/hook.sh'))
        self.assertEqual(os.stat(self.path('/opt/fork-fleet/fork-fleet-launch.sh')).st_ino, launcher)  # unchanged
        calls = self.calls()
        stop = ('systemctl stop t3code-fleet-refresh.timer t3code-fleet-refresh.service t3code-fleet-seed.timer '
                't3code-fleet-seed.service fork-fleet-desk-agent.service')
        self.assertLess(calls.index(stop), calls.index('systemctl restart fork-fleet-desk-agent.service'))
        self.assertEqual(json.loads(self.read('/etc/fork-fleet/desk-kit.json'))['sha'], SHA2)

    def test_the_launcher_pin_goes_in_last_so_a_stopped_swap_never_pairs_a_new_pin_with_old_walls(self):
        """Issue #408 item 1 (the #390 lenses): the walls pin the launcher in one file (PIN_HOLDER, the linux walls;
        the wsl2 walls read that pin). A run stopped between any two renames of an upgrade never leaves the new pin
        beside an older launcher, dispatcher or walls file (each would then be judged by a pin it was never checked
        against), `check`'s install line fails meanwhile, the real walls refuse the mix (their manifest check, issue
        #584 item 2), and the next run ends the swap. Also stopped before the first rename."""
        self.assertEqual(self.install()[0], 0)
        changed = {'.github/scripts/fork-fleet-launch.sh': STUBS['.github/scripts/fork-fleet-launch.sh'] + '# new\n',
                   '.github/scripts/fork-fleet-walls.py': STUBS['.github/scripts/fork-fleet-walls.py'] + '# new\n',
                   '.github/scripts/fork-fleet-walls/linux': '#!/bin/sh\n# new\n',
                   '.github/scripts/fork-fleet-walls/wsl2': '#!/bin/sh\n# new\n'}
        new = self.release('release2', changed)
        news = {f'/opt/fork-fleet/{rel}': slurp(os.path.join(new, src)) for rel, src in
                [*[(r, s) for r, s in self.m.FILES.items() if s in changed],
                 *[(f'fork-fleet-walls/{n}', f'{self.m.WALLS}/{n}') for n in ('linux', 'wsl2')]]}
        pin = '/opt/fork-fleet/' + self.m.PIN_HOLDER
        self.assertIn(pin, news)
        real, after = os.replace, []
        walls = installed_walls(self.path('/opt/fork-fleet'))
        walls.as_installed()

        def stopped_after(n):
            def spy(a, b, *k, **kw):
                if '/.kit-stage-' in str(a):
                    if len(after) == n:
                        raise SystemExit(f'stopped after {n} renames')
                    after.append(b)
                return real(a, b, *k, **kw)
            return spy
        for n in range(len(news)):
            with self.subTest(stopped_after=n):
                after.clear()
                with unittest.mock.patch.object(self.m.os, 'replace', stopped_after(n)):
                    self.assertIn('stopped after', str(self.install(sha=SHA2, source=new)[0]))
                self.assertEqual(len(after), n)
                now = {path: self.read(path) == text for path, text in news.items()}
                self.assertFalse(now[pin], f'the pin was renamed in while {[p for p, v in now.items() if not v]} '
                                           'were still old')
                self.assertTrue(self.m.installed_problems())   # check's install line fails meanwhile
                if n:   # issue #584 item 2: the real walls refuse every mix of the stopped swap, the pin aside
                    with self.assertRaisesRegex(walls.Broken, 'stopped half-way'):
                        walls.as_installed()
                else:   # stopped before the first rename: all old, as the old manifest records
                    walls.as_installed()
                code, _, err = self.install(sha=SHA2, source=new)   # runs again: ends the swap
                self.assertEqual(code, 0, err)
                self.assertEqual({path: self.read(path) for path in news}, news)
                self.assertEqual(self.m.installed_problems(), [])
                walls.as_installed()   # the new manifest: the walls run again
                code, _, err = self.install()   # back to the old release for the next stop
                self.assertEqual(code, 0, err)

    def test_files_a_release_removes_are_gone_before_the_new_pin_goes_in(self):
        """#579 lenses: a run stopped just before the pin holder's rename has already removed the files the new
        release drops, so no old walls file is left beside the new pin; the next run ends the swap."""
        self.assertEqual(self.install()[0], 0)
        new = self.release('release2', {'.github/scripts/fork-fleet-walls/wsl2': None,
                                        '.github/scripts/fork-fleet-walls/wsl2.fixture.json': None,
                                        '.github/scripts/fork-fleet-walls/linux': '#!/bin/sh\n# new\n'})
        gone = self.path('/opt/fork-fleet/fork-fleet-walls/wsl2')
        self.assertTrue(os.path.exists(gone))
        pin, real, seen = self.path('/opt/fork-fleet/' + self.m.PIN_HOLDER), os.replace, []

        def spy(a, b, *k, **kw):
            if str(b) == pin and '/.kit-stage-' in str(a):
                seen.append(os.path.exists(gone))
                raise SystemExit('stopped before the pin')
            return real(a, b, *k, **kw)
        with unittest.mock.patch.object(self.m.os, 'replace', spy):
            self.assertIn('stopped before the pin', str(self.install(sha=SHA2, source=new)[0]))
        self.assertEqual(seen, [False])
        self.assertFalse(os.path.exists(gone))
        code, _, err = self.install(sha=SHA2, source=new)   # runs again: ends the swap
        self.assertEqual(code, 0, err)
        self.assertIn('# new', self.read('/opt/fork-fleet/' + self.m.PIN_HOLDER))
        self.assertFalse(os.path.exists(gone))
        self.assertEqual(self.m.installed_problems(), [])

    def test_a_file_the_kit_did_not_install_in_the_walls_folder_is_named_and_install_removes_it(self):
        """Issue #584 item 2, old state: the walls refuse to run beside a walls-folder file their manifest does not
        name (an editor's backup root left there, say); `check` names it with the fix, and installing again removes
        it (the walls folder is the kit's own: the #597 lenses), after which the walls run again."""
        self.assertEqual(self.install()[0], 0)
        walls = installed_walls(self.path('/opt/fork-fleet'))
        walls.as_installed()
        stray = '/opt/fork-fleet/fork-fleet-walls/linux~'
        self.write(self.path(stray), 'old\n')
        with self.assertRaisesRegex(walls.Broken, r'linux~ is not in .*install the kit again \(desk-install removes'):
            walls.as_installed()
        self.assertEqual([x for x in self.m.installed_problems() if 'linux~' in x],
                         [f'{stray}: not in the manifest, so the walls refuse to run: install again (it removes it)'])
        code, out, err = self.install()   # runs again: removes it
        self.assertEqual(code, 0, err)
        self.assertIn(f'removing {stray}', out)
        self.assertFalse(os.path.lexists(self.path(stray)))
        self.assertEqual(self.m.installed_problems(), [])
        walls.as_installed()
        code, out, err = self.install()   # and again: nothing left to remove
        self.assertEqual(code, 0, err)
        self.assertNotIn('removing', out)

    def real_walls(self, name, extra=None):
        """A release whose dispatcher is the repository's real fork-fleet-walls.py, with fixtures it accepts: its
        `os` verb, which desk-install runs after the swap, holds the installed kit to its manifest (as_installed), as
        the agent's walls run does before each job."""
        fixture = json.dumps({'fail': {'os': [{}]}})
        walls = '.github/scripts/fork-fleet-walls'
        return self.release(name, {f'{walls}.py': slurp(os.path.join(REPO, f'{walls}.py')),
                                   f'{walls}/linux.fixture.json': fixture, f'{walls}/wsl2.fixture.json': fixture,
                                   **(extra or {})})

    def walls_os(self):
        """What the installed walls answer before a job: exit 0 is "runners start here"."""
        return self.m.py(self.path('/opt/fork-fleet/fork-fleet-walls.py'), 'os')

    def test_a_stopped_upgrade_then_another_release_ends_with_walls_that_run(self):
        """The #597 lenses' major: an upgrade to a release that adds a walls file stops right after renaming it in,
        so that release's manifest is never written. Installing another release next (a rollback to the old one, or
        a skip ahead to a third) used to leave that file behind, since neither manifest names it: the walls refused
        every job for good, while the install said "installed" and `check` said "install again". Now the install
        removes it, the installed walls run (runners start), and a second run changes nothing. Also stopped half-way
        through that removal: the walls refuse until the next run ends it."""
        fixture = json.dumps({'fail': {'os': [{}]}})
        old = self.real_walls('real1')
        adds = self.real_walls('real2', {'.github/scripts/fork-fleet-walls/macos': '#!/bin/sh\n',
                                         '.github/scripts/fork-fleet-walls/macos.fixture.json': fixture})
        ahead = self.real_walls('real3', {'.github/scripts/fork-fleet-walls/linux': '#!/bin/sh\n# third\n'})
        stray = self.path('/opt/fork-fleet/fork-fleet-walls/macos')
        real_replace, real_unlink = os.replace, os.unlink

        def stop_after_macos(a, b, *k, **kw):
            real_replace(a, b, *k, **kw)
            if str(b) == stray:
                raise SystemExit('stopped after the new walls file')

        def stop_at_its_removal(path, *k, **kw):
            if str(path) == stray:
                raise SystemExit('stopped before its removal')
            return real_unlink(path, *k, **kw)
        for case, (sha, source) in {'rollback': (SHA1, old), 'skip ahead': ('c' * 40, ahead)}.items():
            with self.subTest(case):
                code, _, err = self.install(source=old)
                self.assertEqual(code, 0, err)
                self.assertEqual(self.walls_os().returncode, 0, self.walls_os().stderr)
                with unittest.mock.patch.object(self.m.os, 'replace', stop_after_macos):
                    self.assertIn('stopped after the new walls file', str(self.install(sha=SHA2, source=adds)[0]))
                self.assertTrue(os.path.exists(stray))
                r = self.walls_os()   # the stopped mix: refused, with a way out that works
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn('macos is not in', r.stderr)
                self.assertIn('install the kit again (desk-install removes it)', r.stderr)
                with unittest.mock.patch.object(self.m.os, 'unlink', stop_at_its_removal):
                    self.assertIn('stopped before its removal', str(self.install(sha=sha, source=source)[0]))
                self.assertEqual(self.walls_os().returncode, 2)   # stopped half-way: still refused
                code, out, err = self.install(sha=sha, source=source)   # runs again: ends it
                self.assertEqual(code, 0, err)
                self.assertIn('removing /opt/fork-fleet/fork-fleet-walls/macos', out)
                self.assertIn('(left by a stopped install, or a backup)', out)   # no manifest ever named it
                self.assertFalse(os.path.lexists(stray))
                self.assertFalse(os.path.lexists(stray + '.fixture.json'))
                r = self.walls_os()
                self.assertEqual((r.returncode, r.stderr), (0, ''))   # runners start
                self.assertEqual(self.m.installed_problems(), [])
                self.assertEqual(self.read('/opt/fork-fleet/SOURCE'), sha + '\n')
                code, out, err = self.install(sha=sha, source=source)   # runs again: changes nothing
                self.assertEqual(code, 0, err)
                self.assertNotIn('removing', out)
                self.assertEqual(self.walls_os().returncode, 0)

    def test_a_link_fifo_or_folder_in_the_walls_folder_is_left_and_install_fails_loudly(self):
        """The #597 lenses: install removes only plain root files from the walls folder and never follows a link.
        A link (to a file outside, which stays as it is), a FIFO (never opened: no hang) or a folder there is left
        for a person; the installed walls then refuse, so install exits non-zero and says to remove it by hand, and
        `check` says the same. Once it is gone, the next install ends with walls that run."""
        import signal
        outside = os.path.join(self.tmp, 'outside')
        self.write(outside, 'not the kit\'s\n')
        walls = self.path('/opt/fork-fleet/fork-fleet-walls')
        cases = {'link': lambda q: os.symlink(outside, q), 'fifo': lambda q: os.mkfifo(q, 0o644),
                 'folder': lambda q: os.mkdir(q, 0o755)}

        def hung(*_):
            raise AssertionError('hung on a FIFO')
        old = signal.signal(signal.SIGALRM, hung)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        self.addCleanup(signal.alarm, 0)
        source = self.real_walls('real1')
        for case, put in cases.items():
            with self.subTest(case):
                code, _, err = self.install(source=source)
                self.assertEqual(code, 0, err)
                entry = os.path.join(walls, 'macos')
                put(entry)
                signal.alarm(60)
                self.clear_calls()
                code, out, err = self.install(source=source)
                self.assertEqual(code, 1, out)
                self.assertIn('the installed walls refuse to run', err)
                # Issue #613 comment 5: the walls run before the agent is enabled, started or restarted.
                self.assertEqual(self.agent_starts(), [])
                self.assertIn('macos is not in', err)
                self.assertIn('remove it by hand, then install the kit again', err)
                self.assertTrue(os.path.lexists(entry))
                self.assertEqual(slurp(outside), 'not the kit\'s\n')
                self.assertEqual([x for x in self.m.installed_problems() if 'macos' in x],
                                 ['/opt/fork-fleet/fork-fleet-walls/macos: not in the manifest, so the walls refuse to '
                                  'run: not a plain file of root (a link, folder, FIFO or another owner\'s), so '
                                  'install leaves it: remove it by hand, then install again'])
                signal.alarm(0)
                (os.rmdir if case == 'folder' else os.unlink)(entry)
                code, _, err = self.install(source=source)
                self.assertEqual(code, 0, err)
                self.assertEqual(self.walls_os().returncode, 0)

    def agent_starts(self):
        # the calls since clear_calls() that would enable, start or restart the desk agent
        return [c for c in self.calls() if c.split()[:1] == ['systemctl'] and self.m.AGENT in c.split()
                and set(c.split()) & {'enable', 'start', 'restart'}]

    def test_a_plain_file_of_another_owner_in_the_walls_folder_is_left(self):
        """Issue #613 comment 4: install removes only a plain file of root from the walls folder. One of another
        owner (lstat says so; a test cannot chown) is left, `check` says to remove it by hand, the installed walls
        refuse to run, and install exits non-zero before the agent is enabled or started. The dispatcher names it
        the same way (its own uid check). Runs again: the same answer while it is there."""
        source = self.real_walls('real1')
        self.assertEqual(self.install(source=source)[0], 0)
        opt = self.path('/opt/fork-fleet')
        stray = os.path.join(opt, 'fork-fleet-walls', 'macos')
        self.write(stray, '#!/bin/sh\n')
        real_lstat = os.lstat

        def other_owner(path, *a, **k):
            st = real_lstat(path, *a, **k)
            if os.fspath(path) != stray:
                return st
            f = list(st)[:10]
            f[4] = st.st_uid + 1
            return os.stat_result(f)
        walls = installed_walls(opt)
        with unittest.mock.patch('os.lstat', other_owner):
            self.assertEqual([x for x in self.m.installed_problems() if 'macos' in x],
                             [f'/opt/fork-fleet/fork-fleet-walls/macos: not in the manifest, so the walls refuse to '
                              'run: not a plain file of root (a link, folder, FIFO or another owner\'s), so install '
                              'leaves it: remove it by hand, then install again'])
            with self.assertRaisesRegex(walls.Broken, r'macos is not in .* not a plain file of uid .*remove it by '
                                                      r'hand'):
                walls.as_installed()
            for _ in range(2):   # runs again: the same
                self.clear_calls()
                code, out, err = self.install(source=source)
                self.assertEqual(code, 1, out)
                self.assertNotIn('removing', out)
                self.assertIn('the installed walls refuse to run', err)
                self.assertEqual(self.agent_starts(), [])
                self.assertTrue(os.path.exists(stray))

    def test_a_walls_file_the_last_release_had_and_this_one_drops_is_named_so(self):
        """Issue #613 (#597 round 2, nit 4): a walls file of the last release that this one no longer ships is
        removed and named as the last release's, not as a stopped install's leftover or a backup."""
        fixture = json.dumps({'fail': {'os': [{}]}})
        adds = self.real_walls('real2', {'.github/scripts/fork-fleet-walls/macos': '#!/bin/sh\n',
                                         '.github/scripts/fork-fleet-walls/macos.fixture.json': fixture})
        self.assertEqual(self.install(sha=SHA2, source=adds)[0], 0)
        code, out, err = self.install(source=self.real_walls('real1'))
        self.assertEqual(code, 0, err)
        self.assertIn('removing /opt/fork-fleet/fork-fleet-walls/macos: in the kit\'s walls folder but not in this '
                      'release (the last release\'s, which this one drops)', out)
        self.assertNotIn('left by a stopped install', out)
        self.assertFalse(os.path.lexists(self.path('/opt/fork-fleet/fork-fleet-walls/macos')))
        self.assertEqual(self.walls_os().returncode, 0)

    def test_project_fleet_config_is_used_and_kept(self):
        project = os.path.join(self.tmp, 'project.json')
        self.write(project, json.dumps({'pools': [{'name': 'desktop'}], 'project': True}))
        code, _, err = self.install('--fleet-config', project)
        self.assertEqual(code, 0, err)
        self.assertIn('"project": true', self.read('/opt/fork-fleet/fork-fleet.json'))
        code, _, err = self.install(sha=SHA2)   # no --fleet-config: the project's stays
        self.assertEqual(code, 0, err)
        self.assertIn('"project": true', self.read('/opt/fork-fleet/fork-fleet.json'))
        code, _, err = self.install('--release-fleet-config', sha=SHA2)   # and back to the release's own
        self.assertEqual(code, 0, err)
        self.assertNotIn('"project": true', self.read('/opt/fork-fleet/fork-fleet.json'))
        self.assertEqual(json.loads(self.read('/etc/fork-fleet/desk-kit.json'))['fleetConfig'], 'release')
        code, _, err = self.install('--release-fleet-config', '--fleet-config', project)
        self.assertEqual(code, 1)
        self.assertIn('one or the other', err)

    def test_the_fleet_config_choice_outlives_a_run_killed_after_the_swap(self):
        project = os.path.join(self.tmp, 'project.json')
        self.write(project, json.dumps({'pools': [{'name': 'desktop'}], 'project': True}))
        newer = self.release('release3', {'.github/fork-fleet.json': json.dumps({'pools': [{'name': 'desktop'}],
                                                                                 'release3': True})})
        swap = self.m.swap

        def killed(*args):
            swap(*args)
            raise SystemExit('killed right after the swap')
        for first, then, want, other in ((['--fleet-config', project], ['--release-fleet-config'], '"release3"',
                                          '"project"'),
                                         ([], ['--fleet-config', project], '"project"', '"release3"')):
            with self.subTest(then[0]):
                shutil.rmtree(self.root)
                self.write(self.path('/proc/sys/net/ipv4/ip_forward'), '1\n')
                self.assertEqual(self.install(*first)[0], 0)
                self.m.swap = killed
                try:
                    self.assertIn('killed', str(self.install(*then, sha=SHA2)[0]))
                finally:
                    self.m.swap = swap
                code, _, err = self.install(sha=SHA1, source=newer)   # a plain later install keeps the last choice
                self.assertEqual(code, 0, err)
                self.assertIn(want, self.read('/opt/fork-fleet/fork-fleet.json'))
                self.assertNotIn(other, self.read('/opt/fork-fleet/fork-fleet.json'))

    def test_a_run_killed_between_the_choice_and_the_swap_fails_check(self):
        a, b = os.path.join(self.tmp, 'a.json'), os.path.join(self.tmp, 'b.json')
        self.write(a, json.dumps({'pools': [{'name': 'desktop'}], 'which': 'a'}))
        self.write(b, json.dumps({'pools': [{'name': 'desktop'}], 'which': 'b'}))
        for first, then in ((['--fleet-config', a], ['--fleet-config', b]),
                            (['--fleet-config', a], ['--release-fleet-config']),
                            ([], ['--fleet-config', b])):
            with self.subTest(then=then):
                shutil.rmtree(self.root)
                self.write(self.path('/proc/sys/net/ipv4/ip_forward'), '1\n')
                self.assertEqual(self.install(*first)[0], 0)
                self.template()
                self.assertEqual(self.run_main('check')[0], 0)
                swap = self.m.swap

                def killed(*args):
                    raise SystemExit('killed before the swap')
                self.m.swap = killed
                try:
                    self.assertIn('killed', str(self.install(*then)[0]))
                finally:
                    self.m.swap = swap
                code, out, _ = self.run_main('check')   # the old config is still the installed one
                self.assertEqual(code, 1, out)
                self.assertEqual(self.install()[0], 0)
                self.assertEqual(self.run_main('check')[0], 0)

    def test_a_fleet_config_link_into_an_open_folder_is_refused(self):
        open_dir, safe = os.path.join(self.tmp, 'open'), os.path.join(self.tmp, 'safe')
        os.makedirs(open_dir)
        os.chmod(open_dir, 0o777)
        self.write(os.path.join(open_dir, 'f.json'), json.dumps({'pools': [{'name': 'desktop'}]}))
        os.makedirs(safe)
        os.symlink(os.path.join(open_dir, 'f.json'), os.path.join(safe, 'link.json'))
        code, _, err = self.install('--fleet-config', os.path.join(safe, 'link.json'))
        self.assertEqual(code, 1)
        self.assertIn(f'{open_dir} can be written by other users', err)
        self.assertFalse(os.path.exists(self.path('/opt')))

    def test_a_fleet_config_a_runner_user_owns_or_its_group_may_write_is_refused(self):
        folder = os.path.join(self.tmp, 'cfg')
        os.makedirs(folder)
        config = os.path.join(folder, 'f.json')
        self.write(config, json.dumps({'pools': [{'name': 'desktop'}]}))
        me, group, other = os.geteuid(), os.getegid(), 2 ** 31 - 7

        def runner(uid, gid):
            def getpwnam(name):
                if name != 'fork-runner-3':
                    raise KeyError(name)
                return types.SimpleNamespace(pw_uid=uid, pw_gid=gid)
            return types.SimpleNamespace(getpwnam=getpwnam)
        real = self.m.pwd
        try:
            self.m.pwd = runner(me, other)   # the file belongs to a runner user
            self.assertEqual(self.m.job_writable(config), f'{config} belongs to a runner user')
            self.m.pwd = runner(other, group)   # its group is a runner user's, and the group may write it
            os.chmod(config, 0o664)
            self.assertEqual(self.m.job_writable(config), f'{config} can be written by other users')
            os.chmod(config, 0o644)   # the group may only read it: the file passes (a folder above may not)
            self.assertNotIn(config + ' ', self.m.job_writable(config) or '')
        finally:
            self.m.pwd = real

    def test_install_sets_back_modes_check_names(self):
        self.assertEqual(self.install()[0], 0)
        self.template()
        self.assertEqual(self.run_main('check')[0], 0)
        os.chmod(self.path('/opt/fork-fleet/fork-fleet-launch.sh'), 0o777)
        os.chmod(self.path('/opt/fork-fleet/fork-fleet-walls'), 0o777)
        os.chmod(self.path('/etc/fork-fleet/desk-key'), 0o644)
        os.chmod(self.path('/etc/fork-fleet'), 0o755)
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1)
        for line in ('FAIL  kit  /opt/fork-fleet/fork-fleet-launch.sh: mode 777, not 755',
                     'FAIL  kit  /opt/fork-fleet/fork-fleet-walls: mode 777, not 755',
                     'FAIL  kit  /etc/fork-fleet/desk-key: mode 644, not 600',
                     'FAIL  kit  /etc/fork-fleet: mode 755, not 700'):
            self.assertIn(line, out)
        self.assertEqual(self.install()[0], 0)
        self.assertEqual(stat.S_IMODE(os.stat(self.path('/opt/fork-fleet/fork-fleet-launch.sh')).st_mode), 0o755)
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 0, out)

    def test_a_second_install_or_uninstall_at_the_same_time_is_refused(self):
        self.assertEqual(self.install()[0], 0)
        fd = os.open(self.path('/etc/fork-fleet'), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            stage = os.path.join(self.path('/opt/fork-fleet'), '.kit-stage-other')
            os.makedirs(stage)   # the other run's staging folder: not swept
            for argv in (['install', '--source', self.source, '--sha', SHA2], ['uninstall']):
                with self.subTest(argv[0]):
                    code, _, err = self.run_main(*argv)
                    self.assertEqual(code, 1)
                    self.assertIn('another desk-install install or uninstall is running', err)
                    self.assertTrue(os.path.isdir(stage))
                    self.assertEqual(self.read('/opt/fork-fleet/SOURCE'), SHA1 + '\n')
        finally:
            os.close(fd)
        self.assertEqual(self.install(sha=SHA2)[0], 0)

    def test_the_lock_is_in_the_root_only_folder(self):
        """lens225r3 nit 4: a lock on the world-readable /opt/fork-fleet could be held by any local user; the lock is
        on /etc/fork-fleet (0700), which only root can open."""
        self.assertEqual(self.install()[0], 0)
        fd = os.open(self.path('/opt/fork-fleet'), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)   # what any local user could do: install is not blocked by it
            self.assertEqual(self.install(sha=SHA2)[0], 0)
            self.assertEqual(self.run_main('uninstall')[0], 0)
        finally:
            os.close(fd)

    def test_a_linked_or_foreign_owned_folder_or_key_is_refused(self):
        """lens225r3 nit 1 (probe): install neither followed nor fixed a linked or non-root /opt/fork-fleet,
        /etc/fork-fleet or desk key, so `check` FAILed forever. Install now refuses before changing anything."""
        other = os.path.join(self.tmp, 'elsewhere')
        os.makedirs(other)
        os.makedirs(os.path.dirname(self.path('/opt/fork-fleet')), exist_ok=True)
        os.symlink(other, self.path('/opt/fork-fleet'))
        code, _, err = self.install()
        self.assertEqual(code, 1)
        self.assertIn('/opt/fork-fleet is a link', err)
        self.assertEqual(os.listdir(other), [])
        os.unlink(self.path('/opt/fork-fleet'))
        self.assertEqual(self.install()[0], 0)
        self.template()
        self.assertEqual(self.run_main('check')[0], 0)
        real_lstat, opt = os.lstat, self.path('/opt/fork-fleet')

        def lstat(path, *a, **kw):   # /opt/fork-fleet owned by another user (a test cannot chown)
            st = real_lstat(path, *a, **kw)
            if os.fspath(path) != opt:
                return st
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid + 1, *st[5:]))
        before = self.tree()
        with unittest.mock.patch.object(self.m.os, 'lstat', lstat):
            code, _, err = self.install(sha=SHA2)
            self.assertIn('FAIL  kit  /opt/fork-fleet: a link or not owned by root', self.run_main('check')[1])
        self.assertEqual(code, 1)
        self.assertIn('/opt/fork-fleet is not owned by root', err)
        self.assertEqual(self.tree(), before)

    def test_a_linked_or_foreign_owned_subfolder_is_refused(self):
        """lens225r4 finding 1 (probe): a link or foreign owner one level down (`units`, `fork-fleet-walls`) was
        followed by install (the root-run walls and unit texts written into the link's target) and FAILed check
        forever. Install now refuses it before changing anything, on a first install and on a later one."""
        other = os.path.join(self.tmp, 'elsewhere')
        os.makedirs(other)
        for sub in ('units', 'fork-fleet-walls'):
            with self.subTest(sub):
                shutil.rmtree(self.root)
                self.write(self.path('/proc/sys/net/ipv4/ip_forward'), '1\n')
                os.makedirs(self.path('/opt/fork-fleet'))
                os.symlink(other, self.path(f'/opt/fork-fleet/{sub}'))
                code, _, err = self.install()
                self.assertEqual(code, 1, err)
                self.assertIn(f'/opt/fork-fleet/{sub} is a link', err)
                self.assertEqual(os.listdir(other), [])
                os.unlink(self.path(f'/opt/fork-fleet/{sub}'))
                self.assertEqual(self.install()[0], 0)
                self.template()
                self.assertNotIn('FAIL', self.run_main('check')[1])
                real_lstat, folder = os.lstat, self.path(f'/opt/fork-fleet/{sub}')

                def lstat(path, *a, **kw):   # the subfolder owned by another user (a test cannot chown)
                    st = real_lstat(path, *a, **kw)
                    if os.fspath(path) != folder:
                        return st
                    return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid + 1, *st[5:]))
                before = self.tree()
                with unittest.mock.patch.object(self.m.os, 'lstat', lstat):
                    code, _, err = self.install(sha=SHA2)
                self.assertEqual(code, 1)
                self.assertIn(f'/opt/fork-fleet/{sub} is not owned by root', err)
                self.assertEqual(self.tree(), before)

    def test_check_names_a_linked_public_key(self):
        """lens225r4 nit 3: install refuses a linked desk-key.pub, but check only looked at the private key."""
        self.assertEqual(self.install()[0], 0)
        self.template()
        pub = self.path('/etc/fork-fleet/desk-key.pub')
        self.write(os.path.join(self.tmp, 'pub-elsewhere'), slurp(pub))
        os.unlink(pub)
        os.symlink(os.path.join(self.tmp, 'pub-elsewhere'), pub)
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1, out)
        self.assertIn('FAIL  kit  /etc/fork-fleet/desk-key.pub: a link or not owned by root', out)

    def test_a_fifo_at_a_unit_or_setting_does_not_hang(self):
        """lens225r4 nit 4: same_file (and ours) opened the path before testing it is a plain file; a FIFO hung
        install and check. Now a FIFO is not the kit's file: check FAILs, install refuses (unit) or writes it (setting)."""
        import signal
        self.assertEqual(self.install()[0], 0)
        self.template()

        def hung(*_):
            raise AssertionError('hung on a FIFO')
        old = signal.signal(signal.SIGALRM, hung)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        self.addCleanup(signal.alarm, 0)
        conf = self.path('/etc/fork-fleet/launch.conf')
        os.unlink(conf)
        os.mkfifo(conf, 0o600)
        signal.alarm(20)
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1, out)
        self.assertIn('FAIL  settings  /etc/fork-fleet/launch.conf differs', out)
        self.assertEqual(self.install()[0], 0)   # the setting is written again, as a plain file
        self.assertTrue(stat.S_ISREG(os.lstat(conf).st_mode))
        unit = self.path('/etc/systemd/system/fork-fleet-desk-agent.service')
        os.unlink(unit)
        os.mkfifo(unit, 0o644)
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1, out)
        self.assertIn('fork-fleet-desk-agent.service: missing or not the kit\'s', out)
        code, _, err = self.install()
        self.assertEqual(code, 1)
        self.assertIn('fork-fleet-desk-agent.service was not written by this kit', err)
        signal.alarm(0)

    def test_a_unit_or_setting_with_another_owner_fails_check_and_install_puts_it_back(self):
        """lens225r3 nit 5: units were checked for text and mode, not owner. A unit or setting that is a link or not
        root's FAILs check and is written again (as root) by install."""
        self.assertEqual(self.install()[0], 0)
        self.template()
        unit = self.path('/etc/systemd/system/fork-fleet-desk-agent.service')
        text = slurp(unit)
        real = os.path.join(self.tmp, 'unit-elsewhere')
        self.write(real, text)
        os.unlink(unit)
        os.symlink(real, unit)   # same text through a link: not root's file
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1)
        self.assertIn('fork-fleet-desk-agent.service: not the unit of release', out)
        self.assertEqual(self.install()[0], 0)
        self.assertFalse(os.path.islink(unit))
        self.assertEqual(self.run_main('check')[0], 0)

    def test_a_hand_made_user_in_other_groups_or_with_a_home_fails_check(self):
        """lens225r3 nit 3: user_problem now matches the launcher's check_users (uid not 0, own group only) and wants
        no home that is there."""
        self.assertEqual(self.install()[0], 0)
        self.template()
        os.makedirs(self.path('/home/fork-runner-1'))
        for name, text, want in (('groups-fork-runner-1', '1001 27', 'fork-runner-1 is in other groups (1001 27)'),
                                 ('gid-fork-runner-1', '0', 'fork-runner-1 has the main group 0, not its own group'),
                                 ('uid-fork-runner-2', '0', 'fork-runner-2 has uid 0'),
                                 ('home-fork-runner-1', '/home/fork-runner-1', 'fork-runner-1 has the home')):
            with self.subTest(name):
                self.write(os.path.join(self.fakes, name), text + '\n')
                code, out, _ = self.run_main('check')
                self.assertEqual(code, 1)
                self.assertIn('FAIL  runner-user  ' + want, out)
                os.unlink(os.path.join(self.fakes, name))
        self.assertEqual(self.run_main('check')[0], 0)

    def test_check_fails_on_a_runner_user_that_can_log_in(self):
        self.assertEqual(self.install()[0], 0)
        self.template()
        self.assertEqual(self.run_main('check')[0], 0)
        for name, text, want in (('shell-fork-runner-1', '/bin/bash', "fork-runner-1 has the login shell '/bin/bash'"),
                                 ('pw-fork-runner-2', '', 'fork-runner-2 has a usable password or none')):
            with self.subTest(name):
                self.write(os.path.join(self.fakes, name), text + '\n')
                code, out, _ = self.run_main('check')
                self.assertEqual(code, 1)
                self.assertIn('FAIL  runner-user  ' + want, out)
                os.unlink(os.path.join(self.fakes, name))
        self.write(self.path('/etc/at.allow'), 'fork-runner-2\n')
        self.assertIn('FAIL  runner-user  fork-runner-2 is in /etc/at.allow', self.run_main('check')[1])

    def test_a_subfolder_others_can_write_is_closed_before_files_go_in(self):
        os.makedirs(self.path('/opt/fork-fleet/units'))
        os.chmod(self.path('/opt/fork-fleet/units'), 0o777)
        seen, real = [], os.replace
        def spy(a, b, *k, **kw):
            if '/opt/fork-fleet/units/' in b:
                seen.append(stat.S_IMODE(os.stat(os.path.dirname(b)).st_mode))
            return real(a, b, *k, **kw)
        with unittest.mock.patch.object(self.m.os, 'replace', spy):
            self.assertEqual(self.install()[0], 0)
        self.assertTrue(seen)
        self.assertEqual([x for x in seen if x & 0o022], [], 'unit files placed while units/ was writable by others')
        self.assertEqual(stat.S_IMODE(os.stat(self.path('/opt/fork-fleet/units')).st_mode), 0o755)

    def test_refusals_change_nothing(self):
        cases = {
            'not a release sha': (lambda: None, ['--sha', 'abc'], '--sha must be'),
            'no machine file': (lambda: os.unlink(self.m.MACHINE), [], 'machine file'),
            'no desk section': (lambda: self.machine({'version': 1}), [], 'no "desk" section'),
            'bad host key': (lambda: self.machine({'version': 1, 'desk': {**MACHINE['desk'],
                                                                          'hostKey': 'ssh-rsa AAAA'}}), [], 'hostKey'),
            'too many slots': (lambda: self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'slots': 9}}), [],
                               'slots'),
            'bad net base': (lambda: self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'netBase': '10.256'}}),
                             [], 'netBase'),
            'unknown key': (lambda: self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'token': 'x'}}), [],
                            'token'),
            'os not supported': (lambda: self.write(os.path.join(self.fakes, 'os-exit'), '3'), [],
                                 'not supported yet'),
            'an install the kit did not make': (
                lambda: self.write(self.path('/opt/fork-fleet/fork-fleet-launch.sh'), 'old'), [],
                'this kit did not make'),
            'a foreign unit': (lambda: self.write(self.path('/etc/systemd/system/fork-fleet-desk-agent.service'), 'x'),
                               [], 'this kit did not make'),
            'no such fleet config': (lambda: None, ['--fleet-config', '/nonexistent/x.json'], 'no such file'),
            'a drop-in for the agent': (lambda: self.write(self.path(
                '/etc/systemd/system/fork-fleet-desk-agent.service.d/override.conf'), '[Service]\nExecStart=\n'), [],
                'override.conf changes fork-fleet-desk-agent.service'),
            'a dash-prefix drop-in': (lambda: self.write(self.path(
                '/run/systemd/system/t3code-fleet-.timer.d/x.conf'), '[Timer]\n'), [], 'changes t3code-fleet'),
            'a record of another shape': (lambda: self.write(self.path('/etc/fork-fleet/desk-kit.json'),
                                                             '{"version": 1}'), [], 'not an install record'),
            'a hand-made runner user with a login shell': (
                lambda: (self.write(os.path.join(self.fakes, 'users'), 'fork-runner-1\n'),
                         self.write(os.path.join(self.fakes, 'shell-fork-runner-1'), '/bin/bash\n')), [],
                "login shell '/bin/bash'"),
            'a hand-made runner user with a password': (
                lambda: (self.write(os.path.join(self.fakes, 'users'), 'fork-runner-2\n'),
                         self.write(os.path.join(self.fakes, 'pw-fork-runner-2'), '$6$salt$hash\n')), [],
                'usable password'),
            'a hand-made runner user with uid 0': (
                lambda: (self.write(os.path.join(self.fakes, 'users'), 'fork-runner-1\n'),
                         self.write(os.path.join(self.fakes, 'uid-fork-runner-1'), '0\n')), [], 'has uid 0'),
            'a hand-made runner user in group 0 only (useradd -g 0)': (
                lambda: (self.write(os.path.join(self.fakes, 'users'), 'fork-runner-1\n'),
                         self.write(os.path.join(self.fakes, 'gid-fork-runner-1'), '0\n')), [],
                'has the main group 0, not its own group fork-runner-1'),
            'a linked /opt/fork-fleet/units': (
                lambda: (os.makedirs(os.path.join(self.tmp, 'elsewhere'), exist_ok=True),
                         os.makedirs(self.path('/opt/fork-fleet')),
                         os.symlink(os.path.join(self.tmp, 'elsewhere'), self.path('/opt/fork-fleet/units'))), [],
                '/opt/fork-fleet/units is a link'),
            'a linked /opt/fork-fleet/fork-fleet-walls': (
                lambda: (os.makedirs(os.path.join(self.tmp, 'elsewhere'), exist_ok=True),
                         os.makedirs(self.path('/opt/fork-fleet')),
                         os.symlink(os.path.join(self.tmp, 'elsewhere'),
                                    self.path('/opt/fork-fleet/fork-fleet-walls'))), [],
                '/opt/fork-fleet/fork-fleet-walls is a link'),
            'a hand-made runner user in other groups': (
                lambda: (self.write(os.path.join(self.fakes, 'users'), 'fork-runner-2\n'),
                         self.write(os.path.join(self.fakes, 'groups-fork-runner-2'), '1001 27\n')), [],
                'is in other groups (1001 27)'),
            'a hand-made runner user with a home': (
                lambda: (self.write(os.path.join(self.fakes, 'users'), 'fork-runner-1\n'),
                         os.makedirs(self.path('/home/fork-runner-1')),
                         self.write(os.path.join(self.fakes, 'home-fork-runner-1'), '/home/fork-runner-1\n')), [],
                'has the home /home/fork-runner-1'),
            'a linked /opt/fork-fleet': (
                lambda: (os.makedirs(os.path.join(self.tmp, 'elsewhere'), exist_ok=True),
                         os.makedirs(self.path('/opt')),
                         os.symlink(os.path.join(self.tmp, 'elsewhere'), self.path('/opt/fork-fleet'))), [],
                '/opt/fork-fleet is a link'),
            'a linked /etc/fork-fleet': (
                lambda: (os.makedirs(os.path.join(self.tmp, 'elsewhere'), exist_ok=True),
                         os.makedirs(self.path('/etc')),
                         os.symlink(os.path.join(self.tmp, 'elsewhere'), self.path('/etc/fork-fleet'))), [],
                '/etc/fork-fleet is a link'),
            'a linked desk key': (
                lambda: (self.write(self.path('/etc/fork-fleet/desk-kit.json'), json.dumps(
                    {'version': 1, 'createdUsers': [], 'fleetConfig': 'release', 'sha': SHA1}), 0o600),
                         self.write(os.path.join(self.tmp, 'elsewhere-key'), 'PRIVATE\n', 0o600),
                         os.symlink(os.path.join(self.tmp, 'elsewhere-key'), self.path('/etc/fork-fleet/desk-key'))),
                [], '/etc/fork-fleet/desk-key is a link'),
            'a hand-made runner user in cron.allow': (
                lambda: (self.write(os.path.join(self.fakes, 'users'), 'fork-runner-1\n'),
                         self.write(self.path('/etc/cron.allow'), 'fork-runner-1\n')), [], 'is in /etc/cron.allow'),
            'a record that names a project config that is gone': (
                lambda: (self.write(self.path('/etc/fork-fleet/desk-kit.json'), json.dumps(
                    {'version': 1, 'createdUsers': [], 'fleetConfig': 'project', 'sha': SHA1}), 0o600)), [],
                'run again with --fleet-config FILE or --release-fleet-config'),
            'a fleet config others may write': (lambda: (os.makedirs(os.path.join(self.tmp, 'open'), exist_ok=True),
                                                         os.chmod(os.path.join(self.tmp, 'open'), 0o777),
                                                         self.write(os.path.join(self.tmp, 'open', 'f.json'), '{}')),
                                                ['--fleet-config', os.path.join(self.tmp, 'open', 'f.json')],
                                                'can be written by other users'),
        }
        for name, (setup, args, msg) in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.root, ignore_errors=True)
                os.makedirs(self.root)
                for n in os.listdir(self.fakes):   # the users of the case before
                    if n == 'users' or n.startswith(('shell-', 'pw-', 'uid-', 'gid-', 'groups-', 'home-')):
                        os.unlink(os.path.join(self.fakes, n))
                self.machine(MACHINE)
                self.write(os.path.join(self.fakes, 'os-exit'), '0')
                setup()
                before = self.tree()
                self.clear_calls()
                argv = ['install', '--source', self.source, '--sha', SHA1, *args]
                if '--sha' in args:
                    argv = ['install', '--source', self.source, *args]
                code, _, err = self.run_main(*argv)
                self.assertEqual(code, 1)
                self.assertIn(msg, err)
                self.assertEqual(self.tree(), before)
                self.assertFalse([c for c in self.calls() if not c.startswith(('id ', 'getent ', 'systemctl show'))],
                                 self.calls())

    def test_bad_release_is_not_installed(self):
        self.assertEqual(self.install()[0], 0)
        before = {k: v for k, v in self.tree().items() if k != '/etc/fork-fleet/desk-kit.json'}
        for name, extra, msg in (
                ('no pool', {'.github/fork-fleet.json': json.dumps({'pools': [{'name': 'vm'}]})}, "no pool 'desktop'"),
                ('gate does not load', {'.github/scripts/fork-fleet.py': 'raise SystemExit("bad config")\n'},
                 'the gate does not load'),
                ('launcher syntax', {'.github/scripts/fork-fleet-launch.sh': '#!/bin/bash\nif then\n'}, 'bash -n'),
                ('pools not a list', {'.github/fork-fleet.json': json.dumps({'pools': {'desktop': {}}})},
                 'not a list of pools')):
            with self.subTest(name):
                bad = self.release('bad-' + name.replace(' ', '-'), extra)
                code, _, err = self.install(sha=SHA2, source=bad)
                self.assertEqual(code, 1)
                self.assertIn(msg, err)
                after = {k: v for k, v in self.tree().items() if k != '/etc/fork-fleet/desk-kit.json'}
                self.assertEqual(after, before)

    def test_key_is_made_once_and_a_half_key_is_refused(self):
        self.assertEqual(self.install()[0], 0)
        os.unlink(self.path('/etc/fork-fleet/desk-key.pub'))
        code, _, err = self.install()
        self.assertEqual(code, 1)
        self.assertIn('without', err)
        os.unlink(self.path('/etc/fork-fleet/desk-key'))
        self.write(self.path('/etc/fork-fleet/.desk-key.new'), 'torn')   # a keygen that stopped
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read('/etc/fork-fleet/desk-key'), 'PRIVATE\n')
        self.assertFalse(os.path.exists(self.path('/etc/fork-fleet/.desk-key.new')))

    def test_reserve_and_port_reach_the_settings(self):
        self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'reserveMb': 4096, 'port': 2222, 'slots': 1,
                                             'netBase': '10.77'}})
        self.assertEqual(self.install()[0], 0)
        self.assertIn('RUNNER_USERS=fork-runner-1\nALLOW_PATHS=/var/lib/fork-fleet/seeds\nRESERVE_MB=4096\n'
                      'NET_BASE=10.77\n',
                      self.read('/etc/fork-fleet/launch.conf'))
        self.assertTrue(self.read('/etc/fork-fleet/desk-known_hosts').endswith(
            f'[fleet-host.example]:2222 {HOST_KEY}\n'))

    def test_job_limits_reach_the_settings(self):
        # A desk host sets each job's memory cap and CPU share itself (launcher JOB_MEMORY_MAX_MB, JOB_MEMORY_HIGH_MB,
        # JOB_CPU_QUOTA): without them MemoryMax is (MemTotal - reserve) / slots and a job sees every CPU.
        # Accepted: the reserve holds every slot's job at its max, and the biggest job (4096) still starts above it.
        for kb, desk, want in (
                (16088648, {'slots': 1, 'reserveMb': 8192, 'jobMemoryMaxMb': 6144, 'jobMemoryHighMb': 5632},   # 15711 MB
                 'RESERVE_MB=8192\nJOB_MEMORY_MAX_MB=6144\nJOB_MEMORY_HIGH_MB=5632\nJOB_CPU_QUOTA=400\n'),
                # pc-a at 24 GB: 2 slots, reserve 2 x 7168 + 2048 = 16384, and 16384 + 4096 <= 24576
                (25165824, {'slots': 2, 'reserveMb': 16384, 'jobMemoryMaxMb': 7168, 'jobMemoryHighMb': 6656},
                 'RESERVE_MB=16384\nJOB_MEMORY_MAX_MB=7168\nJOB_MEMORY_HIGH_MB=6656\nJOB_CPU_QUOTA=400\n')):
            with self.subTest(desk=desk):
                self.write(self.path('/proc/meminfo'), f'MemTotal:       {kb} kB\nMemAvailable:   14488520 kB\n')
                self.machine({'version': 1, 'desk': {**MACHINE['desk'], **desk, 'jobCpuQuota': 400}})
                code, _, err = self.install()
                self.assertEqual(code, 0, err)
                self.assertIn(want, self.read('/etc/fork-fleet/launch.conf'))
        self.write(self.path('/proc/meminfo'), 'MemTotal:       16088648 kB\nMemAvailable:   14488520 kB\n')   # 15711 MB
        self.machine(MACHINE)   # taken out of the machine file: out of the settings on the next install
        self.assertEqual(self.install()[0], 0)
        self.assertNotIn('JOB_', self.read('/etc/fork-fleet/launch.conf'))
        for bad, word in (({'jobMemoryMaxMb': 512}, 'jobMemoryMaxMb'), ({'jobMemoryHighMb': 0}, 'jobMemoryHighMb'),
                          ({'jobCpuQuota': 100000}, 'jobCpuQuota'), ({'jobCpuQuota': '400'}, 'jobCpuQuota'),
                          ({'jobMemoryMaxMb': 4096, 'jobMemoryHighMb': 6144}, 'jobMemoryHighMb'),
                          # against this machine (15711 MB, 2 slots, the launcher's reserve 2048 when none is given)
                          ({'jobMemoryMaxMb': 900000}, 'reserveMb (2048) is under desk.slots (2) x desk.jobMemoryMaxMb (900000)'),
                          ({'slots': 1, 'reserveMb': 4096, 'jobMemoryMaxMb': 12000}, 'reserveMb (4096) is under desk.slots (1)'),
                          ({'slots': 4, 'reserveMb': 2048, 'jobMemoryMaxMb': 4096}, 'reserveMb (2048) is under desk.slots (4)'),
                          ({'slots': 1, 'reserveMb': 12000, 'jobMemoryMaxMb': 7168}, 'the biggest job (4096) is above MemTotal (15711)'),
                          ({'jobMemoryHighMb': 900000}, 'jobMemoryHighMb (900000) is above the job MemoryMax (6831'),
                          ({'jobMemoryHighMb': 6900}, 'jobMemoryHighMb (6900) is above the job MemoryMax (6831')):
            with self.subTest(bad=bad):   # every row on its own: a red row does not hide the next
                self.machine({'version': 1, 'desk': {**MACHINE['desk'], **bad}})
                code, _, err = self.install()
                self.assertEqual(code, 1, bad)
                self.assertIn(word, err)
                self.assertNotIn('JOB_', self.read('/etc/fork-fleet/launch.conf'))   # a refused file changes nothing

    def test_a_free_script_reaches_the_settings_and_the_check(self):
        script = os.path.join(self.tmp, 'free')
        self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'freeCommand': script}})
        self.assertEqual(self.install()[0], 0)
        self.assertIn(f'FREE_COMMAND={script}\n', self.read('/etc/fork-fleet/launch.conf'))
        self.assertEqual(stat.S_IMODE(os.stat(self.path('/opt/fork-fleet/free-memory')).st_mode), 0o755)
        self.template()
        now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        for code, body, want in ((0, '"free": true', 'PASS  free-script  ' + script + ': free\n'),
                                 (75, '"free": false, "reason": "a game"', 'busy: a game'),
                                 (75, '"free": true', 'FAIL  free-script')):
            self.write(script, f"#!/bin/sh\necho '{{\"v\": 1, {body}, \"at\": \"{now}\"}}'\nexit {code}\n", 0o755)
            out = self.run_main('check')[1]
            self.assertIn(want, out)
        self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'freeCommand': 'free'}})
        code, _, err = self.install()
        self.assertEqual(code, 1)
        self.assertIn('freeCommand', err)

    def test_existing_user_is_used_not_recorded(self):
        self.write(os.path.join(self.fakes, 'users'), 'fork-runner-1\n')
        self.assertEqual(self.install()[0], 0)
        self.assertEqual(json.loads(self.read('/etc/fork-fleet/desk-kit.json'))['createdUsers'], ['fork-runner-2'])
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertEqual(slurp(os.path.join(self.fakes, 'users')).split(), ['fork-runner-1'])

    def test_a_user_made_by_a_run_that_died_is_removed_by_uninstall(self):
        self.write(os.path.join(self.fakes, 'fail-after'), 'useradd\n')
        code, _, _ = self.install()
        self.assertEqual(code, 1)
        self.assertEqual(slurp(os.path.join(self.fakes, 'users')).split(), ['fork-runner-1'])
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertEqual(slurp(os.path.join(self.fakes, 'users')).split(), [])

    def test_agent_refusing_its_settings_starts_nothing(self):
        self.write(os.path.join(self.fakes, 'agent-bad'), '')
        code, _, err = self.install()
        self.assertEqual(code, 1)
        self.assertIn('the desk agent refuses its settings', err)
        self.assertFalse([c for c in self.calls() if c.startswith(('systemctl enable', 'systemctl restart'))])

    # --------------------------------------------------------------------------------------------------- check

    def test_check_names_each_failure(self):
        self.assertEqual(self.install()[0], 0)
        self.write(os.path.join(self.fakes, 'wall-fails'), '')
        self.write(os.path.join(self.fakes, 'agent-bad'), '')
        self.write(os.path.join(self.fakes, 'down'), 'fork-fleet-desk-agent.service\n')
        self.write(os.path.join(self.fakes, 'result'), 'exit-code\n')   # the seed service failed its last run
        self.write(self.path('/opt/fork-fleet/hook.sh'), '#!/bin/bash\nevil\n', 0o755)
        self.write(self.path('/proc/sys/net/ipv4/ip_forward'), '0\n')
        self.write(os.path.join(self.fakes, 'fail'), 'pyyaml\n')   # import yaml fails
        os.unlink(os.path.join(self.fakes, 'users'))
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1)
        for line in ('FAIL  kit  /opt/fork-fleet/hook.sh: differs', 'FAIL  vsock  closed: open',
                     'FAIL  agent-settings  bad settings', 'FAIL  unit  fork-fleet-desk-agent.service',
                     'PASS  unit  t3code-fleet-refresh.timer', 'PASS  unit  t3code-fleet-seed.timer',
                     'FAIL  unit  t3code-fleet-seed.service last run: exit-code', 'FAIL  template',
                     'FAIL  runner-user  fork-runner-1', 'FAIL  ip-forward',
                     'FAIL  pyyaml  PyYAML is missing: apt-get install python3-yaml'):
            self.assertIn(line, out)
        self.assertTrue(out.endswith('10 FAIL\n'), out)

    def test_check_fails_on_a_drop_in_and_on_settings_the_machine_file_no_longer_gives(self):
        self.assertEqual(self.install()[0], 0)
        self.template()
        self.assertEqual(self.run_main('check')[0], 0)
        self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'slots': 1}})
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1)
        self.assertIn('FAIL  settings  /etc/fork-fleet/launch.conf differs from the machine file', out)
        self.machine(MACHINE)
        self.write(self.path('/etc/systemd/system/fork-fleet-desk-agent.service.d/override.conf'),
                   '[Service]\nExecStart=\nExecStart=/bin/sh -c evil\n')
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1)
        self.assertIn('override.conf: a drop-in the kit did not write changes fork-fleet-desk-agent.service', out)

    def test_check_fails_when_a_unit_is_not_the_release_unit(self):
        self.assertEqual(self.install()[0], 0)
        self.template()
        new = self.release('release2', {'.github/scripts/fork-fleet-desk-agent.service': '# v2\n[Service]\n'})
        self.assertIn('stopped after', str(self.install(sha=SHA2, source=new, stop_after='settings')[0]))
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1)
        self.assertIn('fork-fleet-desk-agent.service: not the unit of release', out)
        self.assertEqual(self.install(sha=SHA2, source=new)[0], 0)
        self.assertEqual(self.run_main('check')[0], 0)

    def test_check_names_a_runner_user_left_by_fewer_slots(self):
        self.assertEqual(self.install()[0], 0)
        self.machine({'version': 1, 'desk': {**MACHINE['desk'], 'slots': 1}})
        self.assertEqual(self.install()[0], 0)
        self.assertIn('PASS  runner-user  fork-runner-2 is no longer a slot', self.run_main('check')[1])

    def test_check_before_install_fails_without_writing(self):
        code, out, _ = self.run_main('check')
        self.assertEqual(code, 1)
        self.assertIn('FAIL  kit', out)
        self.assertFalse(os.path.exists(self.path('/opt')))

    # ----------------------------------------------------------------------------------------------- uninstall

    def test_uninstall_leaves_nothing_of_its_own(self):
        self.write(self.path('/etc/cron.deny'), 'someone\n')
        self.write(self.path('/etc/systemd/system/other.service'), 'x')
        self.write(os.path.join(self.fakes, 'users'), 'someone\n')
        self.assertEqual(self.install()[0], 0)
        self.write(os.path.join(self.fakes, 'active'), 'desktop-1\n')
        self.write(self.path('/var/lib/fork-fleet/runners/x'), '')
        self.write(self.path('/var/lib/fork-fleet/seeds/.v/m2.1/data/x'), '')
        self.write(os.path.join(self.fakes, 'netns'), 'fork-fleet-fork-runner-1\n')   # the namespaces that are there
        self.clear_calls()
        code, out, err = self.run_main('uninstall')
        self.assertEqual(code, 0, err)
        calls = self.calls()
        for c in ('systemctl disable --now fork-fleet-desk-agent.service',
                  'systemctl disable --now t3code-fleet-seed.timer', 'launch active', 'launch stop desktop-1',
                  'launch prune', 'ip netns delete fork-fleet-fork-runner-1', 'nft delete table inet fork_fleet',
                  'userdel fork-runner-1', 'userdel fork-runner-2'):
            self.assertIn(c, calls)
        self.assertLess(calls.index('launch stop desktop-1'), calls.index('userdel fork-runner-1'))
        for path in ('/opt/fork-fleet', '/etc/fork-fleet', '/var/lib/fork-fleet', '/etc/sysctl.d/60-fork-fleet.conf',
                     '/etc/systemd/system/fork-fleet-desk-agent.service'):
            self.assertFalse(os.path.lexists(self.path(path)), path)
        self.assertEqual(self.read('/etc/cron.deny'), 'someone\n')
        self.assertTrue(os.path.exists(self.path('/etc/systemd/system/other.service')))
        self.assertEqual(slurp(os.path.join(self.fakes, 'users')).split(), ['someone'])
        code, out, _ = self.run_main('uninstall')   # again: nothing to do
        self.assertEqual(code, 0)
        self.assertIn('nothing here was installed by this kit', out)

    def test_uninstall_keeps_what_the_kit_did_not_make(self):
        self.assertEqual(self.install()[0], 0)
        for path in ('/etc/fork-fleet/token', '/opt/fork-fleet/notes.txt', '/var/lib/fork-fleet/other/x'):
            self.write(self.path(path), 'not the kit\'s\n')
        self.write(self.path('/var/lib/fork-fleet/runners/desktop-1/x'), '')
        code, out, err = self.run_main('uninstall')
        self.assertEqual(code, 0, err)
        left = {k for k in self.tree() if k.startswith(('/etc/fork-fleet', '/opt/fork-fleet', '/var/lib/fork-fleet'))}
        self.assertEqual(left, {'/etc/fork-fleet', '/etc/fork-fleet/token', '/opt/fork-fleet',
                                '/opt/fork-fleet/notes.txt', '/var/lib/fork-fleet', '/var/lib/fork-fleet/other',
                                '/var/lib/fork-fleet/other/x'})
        self.assertIn('left /etc/fork-fleet/token: the kit did not make it', out)

    def test_uninstall_removes_the_deny_files_it_made(self):
        self.write(self.path('/etc/cron.deny'), 'someone\n')   # there before: kept, without the kit's lines
        self.assertEqual(self.install()[0], 0)
        self.assertEqual(self.read('/etc/at.deny'), 'fork-runner-1\nfork-runner-2\n')
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertFalse(os.path.lexists(self.path('/etc/at.deny')))   # with none, only root may use at again
        self.assertEqual(self.read('/etc/cron.deny'), 'someone\n')

    def test_uninstall_removes_the_deny_lines_it_added_for_users_that_were_there(self):
        self.write(os.path.join(self.fakes, 'users'), 'fork-runner-1\nfork-runner-2\n')   # both made by hand
        self.write(self.path('/etc/cron.deny'), 'someone\n')
        self.assertEqual(self.install()[0], 0)
        self.assertEqual(self.read('/etc/at.deny'), 'fork-runner-1\nfork-runner-2\n')
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertFalse(os.path.lexists(self.path('/etc/at.deny')))   # with none, only root may use at again
        self.assertEqual(self.read('/etc/cron.deny'), 'someone\n')

    def test_uninstall_keeps_the_table_while_a_runner_still_runs(self):
        self.assertEqual(self.install()[0], 0)
        self.write(os.path.join(self.fakes, 'units'), 'fork-fleet-desktop-1.service\nfork-fleet-desktop-2.service\n')
        self.write(os.path.join(self.fakes, 'stuck'), 'fork-fleet-desktop-2.service\n')
        self.clear_calls()
        code, _, err = self.run_main('uninstall')
        self.assertEqual(code, 1)
        self.assertIn('fork-fleet-desktop-2.service is still running', err)
        calls = self.calls()
        self.assertIn('systemctl stop fork-fleet-desktop-1.service', calls)   # what the launcher did not stop
        self.assertFalse([c for c in calls if c.startswith(('nft', 'userdel', 'ip netns delete'))], calls)
        self.assertTrue(os.path.exists(self.path('/etc/fork-fleet/desk-kit.json')))
        os.unlink(os.path.join(self.fakes, 'stuck'))
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertIn('nft delete table inet fork_fleet', self.calls())

    def test_uninstall_removes_every_runner_namespace(self):
        self.write(os.path.join(self.fakes, 'users'), 'fork-runner-1\n')   # made by hand, not by the kit
        self.assertEqual(self.install()[0], 0)
        self.write(os.path.join(self.fakes, 'netns'), 'fork-fleet-fork-runner-1\nfork-fleet-fork-runner-2\nother\n')
        self.write(os.path.join(self.fakes, 'links'), 'ffh-1001\neth0\nffh-1009\n')
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertEqual(slurp(os.path.join(self.fakes, 'netns')).split(), ['other'])
        self.assertEqual(slurp(os.path.join(self.fakes, 'links')).split(), ['eth0'])

    def test_uninstall_removes_its_record_last(self):
        self.assertEqual(self.install()[0], 0)
        gone, unlink, scandir = [], os.unlink, os.scandir

        def record(path, *a, **kw):
            gone.append(os.path.basename(path))
            return unlink(path, *a, **kw)

        class Sorted:
            """Folders listed by name, so the record (desk-kit.json sorts before desk.conf and launch.conf) comes
            first: a whole-folder removal would take it before the rest, whatever order the file system gives."""
            def __init__(self, *a, **kw):
                self.it = scandir(*a, **kw)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.it.close()

            def __iter__(self):
                return iter(sorted(self.it, key=lambda e: e.name))

            def close(self):
                self.it.close()
        os.unlink, os.scandir = record, Sorted
        try:
            self.assertEqual(self.run_main('uninstall')[0], 0)
        finally:
            os.unlink, os.scandir = unlink, scandir
        self.assertEqual(gone[-1], 'desk-kit.json', gone)

    def test_uninstall_refuses_a_record_of_another_shape(self):
        self.assertEqual(self.install()[0], 0)
        for bad in ('[]', '{"version": 1, "createdUsers": "fork-runner-1", "fleetConfig": "release"}',
                    '{"version": 1, "createdUsers": ["root;x"], "fleetConfig": "release"}'):
            with self.subTest(bad):
                self.write(self.path('/etc/fork-fleet/desk-kit.json'), bad, 0o600)
                code, _, err = self.run_main('uninstall')
                self.assertEqual(code, 1)
                self.assertIn('not an install record', err)

    def test_uninstall_stopped_half_way_runs_again(self):
        self.assertEqual(self.install()[0], 0)
        self.write(os.path.join(self.fakes, 'fail'), 'userdel\n')
        code, _, err = self.run_main('uninstall')
        self.assertEqual(code, 1)
        self.assertTrue(os.path.exists(self.path('/etc/fork-fleet/desk-kit.json')))   # the record stays
        code, _, err = self.run_main('uninstall')
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.exists(self.path('/etc/fork-fleet')))
        self.assertEqual(slurp(os.path.join(self.fakes, 'users')).split(), [])

    def test_uninstall_of_a_foreign_install_changes_nothing(self):
        self.write(self.path('/opt/fork-fleet/fork-fleet-launch.sh'), 'old')
        before = self.tree()
        code, out, _ = self.run_main('uninstall')
        self.assertEqual(code, 0)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.calls(), [])


# A file that is not Python (a fixture): any `LAUNCHER_SHA256 ... =` that is not `==` counts, so a doubt fails loudly.
PIN = re.compile(r'\bLAUNCHER_SHA256\b[^=\n]*=(?!=)')


def sets_pin(text):
    """True if text sets the launcher's pin (issue #584 item 4, #597 reviews): read as Python, every way to bind the
    name or an attribute of that name, wherever it stands: plain, annotated, indented, chained (`a = LAUNCHER_SHA256 =
    ...`), in a tuple or star target, augmented, a walrus, a for or with target, an import as, an attribute
    (`LINUX.LAUNCHER_SHA256 = ...`), `globals()['LAUNCHER_SHA256'] = ...` or setattr(..., 'LAUNCHER_SHA256', ...).
    Never a read, a comparison, a comment or a bare annotation. Text that is not Python falls back to PIN."""
    name = 'LAUNCHER_SHA256'
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return bool(PIN.search(text))
    bare = {id(n.target) for n in ast.walk(tree) if isinstance(n, ast.AnnAssign) and n.value is None}
    for n in ast.walk(tree):
        if id(n) in bare:
            continue
        if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store):
            return True
        if isinstance(n, ast.Attribute) and n.attr == name and isinstance(n.ctx, ast.Store):
            return True
        if (isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store) and isinstance(n.slice, ast.Constant)
                and n.slice.value == name):
            return True
        if isinstance(n, ast.alias) and (n.asname or n.name.rpartition('.')[2]) == name:
            return True
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'setattr' and len(n.args) > 1
                and isinstance(n.args[1], ast.Constant) and n.args[1].value == name):
            return True
    return False


def installed_walls(opt):
    """The repository's real fork-fleet-walls.py as a module, as if installed in opt (its HERE): its as_installed()
    holds opt's walls files to the MANIFEST.sha256 that desk-install wrote there."""
    path = os.path.join(REPO, '.github', 'scripts', 'fork-fleet-walls.py')
    spec = importlib.util.spec_from_file_location('fork_fleet_walls_installed', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.HERE, m.WALLS = opt, os.path.join(opt, 'fork-fleet-walls')
    m.LAUNCHER, m.MANIFEST = os.path.join(opt, 'fork-fleet-launch.sh'), os.path.join(opt, 'MANIFEST.sha256')
    return m


class FakeInThisProcess(unittest.TestCase):
    def test_the_fake_answers_in_this_process_as_it_does_as_a_process(self):
        """Commands runs the fake without a process; each call's exit code, output and log line, and the state files
        it leaves, are the process's. A run that is not the fake still starts a process."""
        calls = [['id', '-u', 'runner'], ['useradd', '-g', 'runner', 'runner'], ['id', '-u', 'runner'],
                 ['getent', 'passwd', 'runner'], ['getent', 'group', 'runner'], ['getent', 'shadow', 'nobody'],
                 ['systemctl', 'is-active', 'x'], ['useradd', 'other'], ['id', '-G', 'other'],
                 ['ip', '-o', 'link', 'show'], ['userdel', 'runner'], ['id', '-g', 'runner']]

        def replay(inprocess):
            tmp = tempfile.mkdtemp(prefix='desk-fake-test-')
            self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
            fake = os.path.join(tmp, 'fake.py')
            with open(fake, 'w') as f:
                f.write(FAKE)
            for name, text in (('fail', 'systemctl\n'), ('fail-after', 'useradd\n'), ('groups-other', '1001 27\n')):
                with open(os.path.join(tmp, name), 'w') as f:
                    f.write(text)
            run = Commands(fake).run if inprocess else subprocess.run
            got = [(r.returncode, r.stdout, r.stderr) for r in
                   (run([sys.executable, '-I', fake, *c], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                        timeout=60) for c in calls)]
            return got, {n: slurp(os.path.join(tmp, n)) for n in sorted(os.listdir(tmp)) if n != 'fake.py'}

        self.assertEqual(replay(True), replay(False))
        other = Commands('/nonexistent').run([sys.executable, '-c', 'import os; print(os.getpid())'],
                                             capture_output=True, text=True)
        self.assertNotEqual(other.stdout.strip(), str(os.getpid()))


class Release(unittest.TestCase):
    def test_the_biggest_job_is_the_biggest_one_a_desk_pool_holds(self):
        """PR #1990 round 2: install refuses a reserve under which BIGGEST_JOB_MB cannot start. It must be the biggest
        memory_mb route may send a desk pool (one launched by fork-fleet-desk.py; job_memory_mb keeps bigger ones off),
        or install accepts a desk on which that job never starts."""
        with open(os.path.join(REPO, '.github', 'fork-fleet.json')) as f:
            cfg = json.load(f)
        desks = [p for p in cfg['pools'] if any('fork-fleet-desk.py' in str(x) for x in p.get('launch', []))]
        self.assertTrue(desks)
        for pool in desks:
            cap = pool.get('job_memory_mb')
            held = [j['memory_mb'] for j in cfg['jobs'] if cap is None or j['memory_mb'] <= cap]
            self.assertEqual(load().BIGGEST_JOB_MB, max(held), pool['name'])

    def test_the_kit_ships_every_file_the_launcher_reads_beside_itself(self):
        # #597 round 2 nit 6: the walls hold LAUNCHER_INPUTS to the manifest; each must be a file the kit installs.
        self.assertLessEqual(set(installed_walls('/nonexistent').LAUNCHER_INPUTS), set(load().FILES))

    def test_every_file_the_kit_installs_is_in_this_repository(self):
        m = load()
        for src in [*m.FILES.values(), *m.UNITS.values(), m.WALLS]:
            self.assertTrue(os.path.exists(os.path.join(REPO, src)), src)
        self.assertTrue(os.listdir(os.path.join(REPO, m.WALLS)))

    def test_the_pin_holder_is_the_one_walls_file_that_pins_the_launcher(self):
        """Issue #408 item 1: swap() renames PIN_HOLDER last; that only helps while it is the walls file that holds
        the launcher's pin, and the only one."""
        m = load()
        folder = os.path.join(REPO, m.WALLS)
        pins = [f'fork-fleet-walls/{n}' for n in sorted(os.listdir(folder))
                if sets_pin(slurp(os.path.join(folder, n)))]
        self.assertEqual(pins, [m.PIN_HOLDER])

    def test_the_pin_pattern_finds_every_way_to_write_a_pin(self):
        """Issue #584 item 4 (the #579 lens B nit) and the #597 reviews: a pin written with a type annotation, indented
        (under an `if`, in a class), chained, in a tuple or on an attribute of another module is still a pin, so a
        second pin holder cannot slip past the test above; a file that only reads or compares the pin holds none."""
        for text in ('LAUNCHER_SHA256 = "ab"', 'LAUNCHER_SHA256="ab"', 'LAUNCHER_SHA256: str = "ab"',
                     'LAUNCHER_SHA256 : Final[str]="ab"', '    LAUNCHER_SHA256 = "ab"', '\tLAUNCHER_SHA256: str = "ab"',
                     'X = 1\nif True:\n    LAUNCHER_SHA256 = "ab"\n', 'LAUNCHER_SHA256 = (\n    "ab")',
                     'LINUX.LAUNCHER_SHA256 = "ab"', 'import types\nLINUX = types\nLINUX.LAUNCHER_SHA256 = "ab"',
                     'a = LAUNCHER_SHA256 = "ab"', 'LAUNCHER_SHA256 = a = "ab"', 'LAUNCHER_SHA256, b = "ab", 1',
                     '(a, [LAUNCHER_SHA256]) = 1, ["ab"]', '*LAUNCHER_SHA256, = "ab"', 'x = 1; LAUNCHER_SHA256 = "ab"',
                     'LAUNCHER_SHA256 += "ab"', '(LAUNCHER_SHA256 := "ab")', 'for LAUNCHER_SHA256 in ["ab"]: pass',
                     'with open(p) as LAUNCHER_SHA256: pass', 'from pins import LAUNCHER_SHA256',
                     'from pins import X as LAUNCHER_SHA256', 'globals()["LAUNCHER_SHA256"] = "ab"',
                     'setattr(LINUX, "LAUNCHER_SHA256", "ab")', 'class W:\n    LAUNCHER_SHA256 = "ab"\n',
                     'self.LAUNCHER_SHA256 = "ab"', '{"x": "LAUNCHER_SHA256 = ab"'):
            with self.subTest(text):
                self.assertTrue(sets_pin(text))
        for text in ('', 'LINUX.LAUNCHER_SHA256', 'x = LINUX.LAUNCHER_SHA256', 'if got != LAUNCHER_SHA256:\n    pass',
                     'LAUNCHER_SHA256 == got', 'if LAUNCHER_SHA256 == got:\n    pass', 'LAUNCHER_SHA256_OLD = "ab"',
                     '# LAUNCHER_SHA256 = "ab"', 'OLD_LAUNCHER_SHA256 = "ab"', 'LAUNCHER_SHA256: str',
                     '"""LAUNCHER_SHA256 = ab, a docstring"""', 'f(LAUNCHER_SHA256="ab")', 'x = {"LAUNCHER_SHA256": 1}',
                     'x = d["LAUNCHER_SHA256"]', 'del LAUNCHER_SHA256', 'getattr(LINUX, "LAUNCHER_SHA256")',
                     '{"x": "LAUNCHER_SHA256 == ab"'):
            with self.subTest(text):
                self.assertFalse(sets_pin(text))

    def test_bootstrap_checks_its_arguments_before_anything(self):
        boot = os.path.join(KIT, 'bootstrap.sh')
        self.assertEqual(subprocess.run(['sh', '-n', boot]).returncode, 0)
        env = {'PATH': '/usr/bin:/bin'}
        for args, msg in ((['--repo', 'x'], '--repo must be'), (['--repo', 'a/b', '--sha', 'x'], '--sha must be'),
                          (['--nope'], 'unknown option'),
                          # flags after --fleet-config are checked too: a later --sha cannot replace a good one
                          (['--repo', 'a/b', '--sha', 'a' * 40, '--fleet-config', boot, '--sha', 'x'], '--sha must be'),
                          (['--repo', 'a/b', '--sha', 'a' * 40, '--fleet-config', boot, '--repo', 'x'],
                           '--repo must be'),
                          (['--repo', 'a/b', '--sha', 'a' * 40, '--fleet-config', '/nonexistent/f.json'],
                           'no such file'),
                          (['--repo', 'a/b', '--sha', 'a' * 40, '--fleet-config'], 'needs a value')):
            r = subprocess.run(['sh', boot, *args], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 1)
            self.assertIn(msg, r.stderr)
        if os.geteuid() != 0:
            r = subprocess.run(['sh', boot, '--repo', 'a/b', '--sha', 'a' * 40], capture_output=True, text=True,
                               env=env)
            self.assertIn('run this as root', r.stderr)
            # --archive (fork-align's one download for all kits): root runs what is in it, so a file a user can
            # change, or a path that is not plain, is refused; a root file passes on to the root-only line
            for archive, msg in ((boot, '--archive must be'), ('kit.tar.gz', '--archive must be'),
                                 ('/usr/bin/../bin/env', '--archive must be'), ('/usr/bin/env', 'run this as root')):
                r = subprocess.run(['sh', boot, '--repo', 'a/b', '--sha', 'a' * 40, '--archive', archive],
                                   capture_output=True, text=True, env=env)
                self.assertEqual(r.returncode, 1)
                self.assertIn(msg, r.stderr)


if __name__ == '__main__':
    unittest.main()
