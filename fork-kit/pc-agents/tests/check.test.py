"""pc-agents check on a fake WSL2 distro (fake_distro.py): every wall passes on a walled distro, and each one fails
on its own when its part of the wall is taken away; --enforce stops T3.

  python3 -I -B fork-kit/pc-agents/tests/check.test.py
"""
import io, os, shutil, subprocess, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_distro import CONFIG, Case, DRVFS, SHA1, cli, k  # noqa: E402
import pc_in_use  # noqa: E402


class Walls(Case):
    def setUp(self):
        super().setUp()
        self.walled()

    def fails(self, wall, *also):
        """check fails on wall, and on no other wall but those in also (which the same change takes away)."""
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertEqual({line.split()[1] for line in out.splitlines() if line.startswith('FAIL')}, {wall, *also}, out)

    def test_all_hold(self):
        code, out = self.check()
        self.assertEqual(code, 0, out)
        walls = [line.split()[1] for line in out.splitlines()]
        for wall in ('wsl2:interop', 'wsl2:resolv', 'wsl2:windows-path', 'wsl2:networking', 'wsl2:os', 'masks',
                     'record', 'linger', 'user-units', 'drop-ins', 'units', 'agent', 'sudoers', 'restart', 'kit-code',
                     'runtime', 'gpu', 'managed-settings',
                     'automount', 'firewall', 'gateway', 'file:policy.json', 'file:t3code-agents.service',
                     'file:firewall.nft', 'file:wsl.conf', 'file:pc-agents-walls.timer',
                     'file:pc-agents-update.service', 'file:pc-agents-update.timer'):
            self.assertIn(wall, walls)
        for wall in k.UNIT_WALLS:   # the launcher's job units: not T3's unit
            self.assertNotIn('wsl2:' + wall, walls)

    def test_enforce_stops_t3(self):
        os.unlink(self.path('/log/nft-loaded'))
        code, out = self.check('--enforce')
        self.assertEqual(code, 1, out)
        self.assertIn('stop t3code-agents.service', self.log())
        self.assertIn('stop pc-agents-as-agent-*.service', self.log())   # and every `pc-agents as-agent` run
        self.assertFalse(os.path.exists(self.path('/log/units/t3code-agents.service.active')))
        self.assertIn('stopped t3code-agents.service', out)

    def test_enforce_says_when_the_stop_fails(self):
        os.unlink(self.path('/log/nft-loaded'))
        self.write('/log/systemctl-fail', '')
        code, out = self.check('--enforce')
        self.assertEqual(code, 1, out)
        self.assertIn('stopping t3code-agents.service FAILED', out)

    def test_each_wall(self):
        def edit(p, old, new):
            return lambda: self.write(p, self.read(p).replace(old, new))
        cases = {
            'file:policy.json': edit('/etc/t3code/policy.json', '"full-access"', '"auto"'),
            'file:t3code-agents.service': lambda: os.chmod(self.path('/etc/systemd/system/t3code-agents.service'),
                                                           0o666),
            'file:resolv.conf': lambda: os.unlink(self.path('/etc/resolv.conf')),
            'masks': lambda: os.unlink(self.path('/etc/systemd/system/ssh.socket')),
            'drop-ins': lambda: os.makedirs(self.path('/etc/systemd/system/t3code-agents.service.d')),
            'agent': edit('/etc/group', 'sudo:x:27:', 'sudo:x:27:agent'),
            'kit-code': lambda: os.chmod(self.path(f'/opt/pc-agents/{SHA1}/lib/pc_agents.py'), 0o666),
            'automount': lambda: self.write('/proc/self/mountinfo', self.read('/proc/self/mountinfo') + DRVFS),
            'firewall': lambda: os.unlink(self.path('/log/nft-loaded')),
            'gateway': lambda: self.write('/proc/net/route', 'Iface\tDestination\tGateway\nx\t00000000\t08080808\n'),
            'wsl2:interop': lambda: self.write('/proc/sys/fs/binfmt_misc/WSLInterop',
                                               'enabled\ninterpreter /init\nflags: PF\noffset 0\nmagic 4d5a\n'),
            'wsl2:networking': edit('/usr/bin/wslinfo', 'echo nat', 'echo mirrored'),
            'record': lambda: os.chmod(self.path(k.RECORD), 0o666),
            'linger': lambda: self.write('/var/lib/systemd/linger/agent', ''),
            'user-units': lambda: self.write('/home/agent/.config/systemd/user/x.service', '[Service]\n'),
            'units': lambda: self.write('/log/units/t3code-agents.service.dropins', '/run/systemd/system/x.conf'),
            'runtime': lambda: os.chmod(self.path(k.runtime(CONFIG) + '/t3'), 0o777),
            'file:pc-agents-walls.timer': edit('/etc/systemd/system/pc-agents-walls.timer', '2min', '1d'),
            'sudoers': lambda: self.write('/etc/sudoers.d/90-agent', 'agent ALL=(ALL) NOPASSWD: ALL\n'),
        }
        clean = self.same_files()
        for wall, change in cases.items():
            with self.subTest(wall=wall):
                shutil.rmtree(self.root)
                self.setUp()
                self.assertEqual(self.same_files(), clean)
                change()
                self.fails(wall, *(['wsl2:resolv'] if wall == 'file:resolv.conf' else []))

    def again(self, **section):
        """machine.json changed and set up again: the new files, recorded, their firewall loaded."""
        self.machine({**CONFIG, **section})
        self.files()
        self.assertIsNone(k.load_firewall())

    def test_agent_has_no_login_shell(self):
        self.write('/etc/passwd', self.read('/etc/passwd').replace('/home/agent:/usr/sbin/nologin', '/home/agent:/bin/bash'))
        self.fails('agent')

    def test_sudo_rules_that_cover_the_agent(self):
        base = 'Defaults env_reset\nroot ALL=(ALL:ALL) ALL\n%sudo ALL=(ALL:ALL) ALL\n@includedir /etc/sudoers.d\n'
        self.write('/etc/sudoers', base + '# agent ALL=(ALL) ALL is only a comment\n')
        self.write('/etc/sudoers.d/README', '# agent\n')
        self.assertEqual(self.check()[0], 0)
        for rule in ('agent ALL=(ALL) NOPASSWD: ALL', '%agent ALL=(ALL) ALL', '#1100 ALL=(ALL) ALL', 'ALL ALL=(ALL) ALL',
                     'bob,agent ALL=(ALL) ALL', 'User_Alias AGENTS = bob, agent', 'agent \\\n  ALL=(ALL) ALL'):
            with self.subTest(rule=rule):
                self.write('/etc/sudoers.d/x', rule + '\n')
                self.fails('sudoers')
        os.unlink(self.path('/etc/sudoers.d/x'))
        self.write('/etc/sudoers', base + 'agent ALL=(ALL) ALL\n')
        self.fails('sudoers')

    def test_timer_stopped_but_enabled(self):
        for timer in k.TIMERS:
            with self.subTest(timer):
                os.unlink(self.path(f'/log/units/{timer}.active'))
                self.fails('units')
                self.write(f'/log/units/{timer}.active', '')

    def test_agent_user_manager_masked(self):
        os.unlink(self.path('/etc/systemd/system/user@1100.service'))
        self.fails('masks')

    def test_unit_copies_and_prefix_drop_ins(self):
        for p in ('/usr/lib/systemd/system/t3code-agents.service', '/run/systemd/generator.late/pc-agents-walls.timer',
                  '/etc/systemd/system/t3code-.service.d/', '/etc/systemd/system/pc-agents-.timer.d/',
                  '/run/systemd/system.attached/t3code-agents.service.d/', '/etc/systemd/system/service.d/'):
            with self.subTest(path=p):
                self.write(p, '[Service]\n')
                self.fails('drop-ins')
                (os.rmdir if p.endswith('/') else os.unlink)(self.path(p.rstrip('/')))

    def test_units_as_systemd_loaded_them(self):
        for name, change in (('timer disabled', lambda: os.unlink(self.path('/log/units/pc-agents-walls.timer.enabled'))),
                             ('T3 disabled', lambda: os.unlink(self.path('/log/units/t3code-agents.service.enabled'))),
                             ('not reloaded', lambda: self.write('/log/units/reload', '')),
                             ('drop-in', lambda: self.write('/log/units/pc-agents-walls.service.dropins', '/x.conf'))):
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.setUp()
                change()
                self.fails('units')

    def test_firewall_changed_after_it_was_loaded(self):
        self.write('/log/nft-loaded', self.read('/log/nft-loaded').replace('accept', 'accept\n', 1))
        self.fails('firewall')

    def test_firewall_file_newer_than_the_loaded_table(self):
        self.machine({**CONFIG, 'allow': ['192.168.1.0/24']})
        self.files()
        self.fails('firewall')
        self.assertIsNone(k.load_firewall())
        self.assertEqual(self.check()[0], 0)

    def test_allow_or_peers_covering_the_gateway(self):
        for key in ('allow', 'peers'):
            with self.subTest(key):
                self.again(**{key: ['172.16.0.0/12']})
                self.fails('gateway')
        self.again()
        self.assertEqual(self.check()[0], 0)

    def test_runtime_changed_or_missing(self):
        t3 = k.runtime(CONFIG) + '/t3'
        self.write(t3, {'text': '#!/bin/sh\nexec /home/agent/x\n', 'mode': '755'})
        self.fails('runtime')
        os.chmod(self.path('/opt/pc-agents/t3/runtime'), 0o777)
        self.fails('runtime')
        shutil.rmtree(self.path(k.runtime(CONFIG)))   # not installed: T3 cannot start, nothing to wall
        os.chmod(self.path('/opt/pc-agents/t3/runtime'), 0o755)
        code, out = self.check()
        self.assertEqual(code, 0, out)

    def test_kit_code_folders(self):
        os.chmod(self.path('/opt/pc-agents'), 0o775)
        self.fails('kit-code')
        os.chmod(self.path('/opt/pc-agents'), 0o755)
        os.symlink('/etc', self.path(f'/opt/pc-agents/{SHA1}/lib/etc'))
        self.fails('kit-code')

    def test_automount_only_under_usr_lib_wsl(self):
        self.write('/proc/self/mountinfo', self.read('/proc/self/mountinfo') +
                   '45 29 0:45 / /usr/lib/wslfoo rw - 9p drvfs rw\n')
        self.fails('automount')

    def test_no_config_fails(self):
        os.unlink(self.path('/etc/fork-kit/machine.json'))
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn('FAIL  check  ', out)


class Holes(Case):
    """Ways the agent could run code outside T3's walled unit, or the walls be changed under systemd."""
    def setUp(self):
        super().setUp()
        self.walled()

    def test_agent_user_unit(self):
        self.write('/home/agent/.config/systemd/user/x.service', '[Service]\nExecStart=/home/agent/x\n')
        os.makedirs(self.path('/home/agent/.config/systemd/user/default.target.wants'))
        os.symlink('../x.service', self.path('/home/agent/.config/systemd/user/default.target.wants/x.service'))
        self.write('/var/lib/systemd/linger/agent', '')
        self.assertEqual(self.check()[0], 1)

    def test_system_control_drop_in(self):
        self.write('/etc/systemd/system.control/t3code-agents.service.d/50-x.conf', '[Service]\nRestrictAddressFamilies=\n')
        self.assertEqual(self.check()[0], 1)

    def test_timer_drop_in(self):
        self.write('/etc/systemd/system/pc-agents-walls.timer.d/off.conf', '[Timer]\nOnCalendar=\n')
        self.assertEqual(self.check()[0], 1)

    def test_prefix_drop_in(self):
        self.write('/etc/systemd/system/t3code-.service.d/x.conf', '[Service]\nUser=root\n')
        self.assertEqual(self.check()[0], 1)


class Crash(Case):
    """A check that cannot run, or crashes, still stops T3 (the walls service's ExecStopPost)."""
    def setUp(self):
        super().setUp()
        self.walled()

    def stop_post(self, result):
        line = next(x for x in k.render(k.config())['/etc/systemd/system/pc-agents-walls.service'][0].splitlines()
                    if x.startswith('ExecStopPost='))
        cmd = line.split('=', 1)[1].replace('$$', '$').replace('/usr/bin/systemctl', self.path('/usr/bin/systemctl'))
        subprocess.run(cmd, shell=True, check=True, env={'SERVICE_RESULT': result, 'PATH': '/usr/bin:/bin'})

    def test_missing_lib_stops_t3(self):
        os.unlink(self.path(f'/opt/pc-agents/{SHA1}/lib/pc_agents.py'))
        p = subprocess.run([sys.executable, '-I', self.path(f'/opt/pc-agents/{SHA1}/sbin/pc-agents'), 'check',
                            '--enforce'], env={'PC_AGENTS_ROOT': self.root, 'PATH': '/usr/bin:/bin'},
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn('stop t3code-agents.service', self.log())   # the check itself could not stop T3
        self.stop_post('exit-code')
        self.assertIn('stop t3code-agents.service pc-agents-as-agent-*.service', self.log())
        self.assertFalse(os.path.exists(self.path('/log/units/t3code-agents.service.active')))

    def test_success_does_not_stop_t3(self):
        self.stop_post('success')
        self.assertEqual(self.log(), [])


class Restart(Case):
    """The restart wall: while setup's marker is there, a T3 that started before it runs stale files."""
    def setUp(self):
        super().setUp()
        self.walled()

    def mark(self, text=None):
        self.write(k.PENDING, k.marker() if text is None else text)

    def restart_fails(self, why):
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertEqual({line.split()[1] for line in out.splitlines() if line.startswith('FAIL')}, {'restart'}, out)
        self.assertIn(why, out)

    def test_t3_started_before_the_marker_fails_and_enforce_stops_it(self):
        self.mark()
        self.restart_fails('T3 runs as started before setup\'s last change')
        code, out = self.check('--enforce')
        self.assertEqual(code, 1, out)
        self.assertIn('stop t3code-agents.service', self.log())
        self.assertIn('stop pc-agents-as-agent-*.service', self.log())
        self.assertEqual(self.check()[0], 0)   # T3 stopped: nothing stale runs; the next setup starts it

    def test_t3_started_after_the_marker_passes(self):   # setup's own restart, before it removes the marker
        self.mark()
        k.run(['/usr/bin/systemctl', 'restart', k.UNIT])
        code, out = self.check()
        self.assertEqual(code, 0, out)

    def test_marker_of_an_earlier_boot_passes(self):   # every T3 now started after it
        self.mark('boot_id=00000000-0000-0000-0000-000000000000 monotonic_us=999999999999999\n')
        code, out = self.check()
        self.assertEqual(code, 0, out)

    def test_marker_of_an_older_kit_fails(self):   # it had no time in it
        self.mark('setup changed what T3 runs with; the next good run restarts T3 and removes this\n')
        self.restart_fails('cannot be read')

    def test_no_start_time_fails(self):
        self.mark()
        os.unlink(self.path('/log/units/t3code-agents.service.start'))
        self.restart_fails('cannot be read')

    def test_unreadable_marker_fails(self):
        if os.geteuid() == 0:
            self.skipTest('root reads any file')
        self.mark()
        os.chmod(self.path(k.PENDING), 0)
        self.restart_fails('cannot read')

    def test_systemctl_show_fails(self):
        self.mark()
        self.write('/log/systemctl-fail', '')
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn('FAIL  restart', out)

    def test_skipped_before_the_first_enable(self):   # setup's own check, while its marker is there by design
        self.mark()
        code, out = self.call(cli.check, False, True)
        self.assertNotIn('restart', [line.split()[1] for line in out.splitlines() if line.startswith(('PASS', 'FAIL'))])


class Gpu(Case):
    """The `gpu` wall (#1024): it says whether the machine file turns GPU access on, and fails when the unit on disk
    says otherwise (the unit's own file wall fails with it: it differs from what the kit writes)."""
    GPU = 'DeviceAllow=/dev/dxg rw'
    UNIT = '/etc/systemd/system/t3code-agents.service'

    def gpu_line(self, out):
        return next(line for line in out.splitlines() if line.split()[1:2] == ['gpu'])

    def test_off_by_default(self):
        self.walled()
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertTrue(self.gpu_line(out).startswith('PASS  gpu  GPU access is off'), out)
        self.assertNotIn(self.GPU, self.read(self.UNIT))

    def test_on(self):
        self.machine({**CONFIG, 'gpu': True})
        self.walled()
        code, out = self.check()
        self.assertEqual(code, 0, out)
        line = self.gpu_line(out)
        self.assertTrue(line.startswith('PASS  gpu  GPU access is on'), out)
        for path in ('/dev/dxg', '/usr/lib/wsl/lib', '/usr/lib/wsl/drivers'):
            self.assertIn(path, line)
        # The fake distro has none of the three: each is named, a note, not a failure (T3 still runs, "-" skips it)
        for path in ('/dev/dxg', '/usr/lib/wsl/lib', '/usr/lib/wsl/drivers'):
            self.assertIn('no ' + path, line)
        self.write('/dev/dxg', '')
        self.write('/usr/lib/wsl/lib/', '')
        code, out = self.check()
        self.assertEqual(code, 0, out)
        line = self.gpu_line(out)
        self.assertNotIn('no /dev/dxg', line)
        self.assertNotIn('no /usr/lib/wsl/lib', line)
        self.assertIn('no /usr/lib/wsl/drivers', line)   # e.g. a WSL update moved the driver store
        self.write('/usr/lib/wsl/drivers/', '')
        self.assertNotIn('this distro has no', self.gpu_line(self.check()[1]))

    def test_unit_differs_from_the_setting(self):
        for written, now in ((False, True), (True, False)):
            with self.subTest(unit_written_with=written, machine_file_says=now):
                shutil.rmtree(self.root)
                self.setUp()
                self.machine({**CONFIG, 'gpu': written})
                self.walled()
                self.machine({**CONFIG, 'gpu': now})   # changed, setup not run again
                code, out = self.check()
                self.assertEqual(code, 1, out)
                self.assertEqual({line.split()[1] for line in out.splitlines() if line.startswith('FAIL')},
                                 {'gpu', 'file:t3code-agents.service'}, out)
                self.assertIn(f'the unit has GPU access {"on" if written else "off"}', self.gpu_line(out))
                self.assertIn('pc-agents setup', self.gpu_line(out))

    def test_half_a_gpu_unit_fails(self):
        """A unit with only some of the GPU lines (an edit) is neither: it fails, with the setting on or off. So does
        the default unit without its InaccessiblePaths= line (/usr/lib/wsl no longer hidden), and the GPU unit with
        that default line added back."""
        edits = (('gpu unit without BindPaths', True, lambda t: t.replace('BindPaths=-/dev/dxg\n', '')),
                 ('default unit without the hidden line', False, lambda t: t.replace(k.HIDDEN + '\n', '')),
                 ('default unit with that line changed', False,
                  lambda t: t.replace(k.HIDDEN, k.HIDDEN.replace('-/run/WSL ', ''))),
                 ('gpu unit with the hidden line added', True, lambda t: t.replace(k.GPU[0], k.HIDDEN + '\n' + k.GPU[0])))
        for (name, written, edit), setting in [(e, s) for e in edits for s in (True, False)]:
            with self.subTest(name, gpu=setting):
                shutil.rmtree(self.root)
                self.setUp()
                self.machine({**CONFIG, 'gpu': written})
                self.walled()
                text = self.read(self.UNIT)
                self.assertTrue(edit(text) != text, name)   # the edit applies
                self.write(self.UNIT, edit(text))
                self.machine({**CONFIG, 'gpu': setting})
                code, out = self.check()
                self.assertEqual(code, 1, out)
                self.assertIn('FAIL  gpu', out)
                self.assertIn('only some of the GPU lines', self.gpu_line(out))

    def test_unreadable_unit_fails(self):
        self.walled()
        os.unlink(self.path(self.UNIT))
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn('FAIL  gpu', out)


class ManagedSettings(Case):
    """The `managed-settings` wall (#1771): Claude Code in T3's unit finds no Windows policy folder ("no such file", not
    "permission denied") and can read /etc/claude-code; without either it runs with no guard hook."""
    DROPIN = '/etc/claude-code/managed-settings.d/guards.json'

    def setUp(self):
        super().setUp()
        self.walled()
        pid = self.read('/log/units/t3code-agents.service.pid').strip()
        self.inside = f'/proc/{pid}/root'   # the running T3's own view
        self.write(self.inside + '/', '')

    def line(self, code):
        got, out = self.check()
        self.assertEqual(got, code, out)
        self.assertEqual([x.split()[1] for x in out.splitlines() if x.startswith('FAIL')],
                         ['managed-settings'] if code else [], out)
        return next(x for x in out.splitlines() if x.split()[1:2] == ['managed-settings'])

    def locked(self, path, mode=0):
        os.chmod(self.path(path), mode)
        self.addCleanup(lambda: os.path.exists(self.path(path)) and os.chmod(self.path(path), 0o755))

    def test_windows_policy_folder(self):
        self.write(self.inside + '/mnt/', '')   # the empty tmpfs; no /etc/claude-code: nothing to load, no failure
        self.assertNotIn('once T3 runs', self.line(0))
        self.locked(self.inside + '/mnt')   # what InaccessiblePaths= leaves
        self.assertIn('gives "Permission denied"', self.line(1))
        os.chmod(self.path(self.inside + '/mnt'), 0o755)
        self.write(self.inside + '/mnt/c/Program Files/ClaudeCode/', '')
        self.assertIn('Windows\' files are not hidden', self.line(1))

    def test_settings_must_be_readable(self):
        """Seen from inside the running T3, and from outside when none runs (its start runs the check first)."""
        for base in (self.inside, ''):
            with self.subTest(base=base or 'no T3 runs'):
                if not base:
                    shutil.rmtree(self.path(self.inside))
                main = base + '/etc/claude-code/managed-settings.json'
                self.write(base + '/etc/claude-code/', '')   # an empty folder is fine
                self.line(0)
                self.write(main, '{}')
                self.write(base + self.DROPIN, '{}')
                self.write(base + '/etc/claude-code/managed-settings.d/guards.json.new', {'text': '', 'mode': '0'})
                self.assertEqual('once T3 runs' in self.line(0), not base)
                for path, mode in ((main, 0), (base + self.DROPIN, 0), (os.path.dirname(base + self.DROPIN), 0),
                                   (base + '/etc/claude-code', 0), (base + '/etc/claude-code', 0o644)):
                    was = os.stat(self.path(path)).st_mode & 0o777
                    self.locked(path, mode)
                    self.assertIn('agent cannot read /etc/claude-code', self.line(1))
                    os.chmod(self.path(path), was)
                os.unlink(self.path(base + self.DROPIN))
                os.symlink('/nowhere/guards.json', self.path(base + self.DROPIN))   # or a folder the unit hides
                self.assertIn(f'agent cannot read {self.DROPIN}', self.line(1))


class Unit(Case):
    """What the kit's files say: things no wall can see from outside the unit."""
    def test_unit(self):
        files = k.render(k.config())
        unit = files['/etc/systemd/system/t3code-agents.service'][0]
        self.assertIn('\nExecStart=/opt/pc-agents/t3/runtime/versions/1.2.3/t3 serve\n', unit)
        self.assertIn(' -/run/tailscale', unit)
        deny = next(x for x in unit.splitlines() if x.startswith('IPAddressDeny=')).split('=', 1)[1].split()
        self.assertEqual(set(deny), set(k.BLOCKED4 + k.BLOCKED6))
        self.assertIn('\nIPAddressAllow=100.101.102.103/32 169.254.211.1/32\nNetworkNamespacePath=/run/netns/pc-agents\n', unit)
        self.assertIn('\nWants=pc-agents-network.service\n', unit)   # systemd opens the namespace at the start
        self.assertIn('\nExecStartPre=+/usr/bin/nsenter --net=/proc/1/ns/net -- /opt/pc-agents/current/sbin/pc-agents '
                      'load-firewall\n', unit)
        network = files['/etc/systemd/system/pc-agents-network.service'][0]
        self.assertIn('\nExecStart=/opt/pc-agents/current/sbin/pc-agents load-firewall\n', network)
        self.assertNotIn('RemainAfterExit', network)   # inactive once done: every start and restart of T3 runs it again
        last = [x for x in unit.splitlines() if x.startswith('ExecStartPre=')][-1]   # systemd joined it as the start began
        self.assertEqual(last.split(' ||')[0], 'ExecStartPre=/bin/sh -c \'[ "$$(/usr/bin/stat -Lc %%d:%%i /proc/self/ns/net)" = '
                         '"$$(/usr/bin/stat -Lc %%d:%%i /run/netns/pc-agents)" ]')
        self.assertIn('\nStartLimitBurst=5\n', unit)
        self.assertIn('\nRestartPreventExitStatus=77\n', unit)   # a policy T3 cannot apply is not retried
        self.assertIn('\nSuccessExitStatus=130\n', unit)   # T3's exit on SIGTERM: a stop is not a failure
        self.assertIn('\nRestartForceExitStatus=130\n', unit)   # but a SIGTERM that is not systemd's stop restarts
        self.assertIn('\nRestart=on-failure\n', unit)
        self.assertIn('\n[user]\ndefault=root\n', files['/etc/wsl.conf'][0])
        self.assertIn('\nOnUnitActiveSec=2min\n', files['/etc/systemd/system/pc-agents-walls.timer'][0])
        self.assertIn(' SHELL=/bin/bash\n', unit)   # the agent's login shell is nologin; T3's shells are bash
        walls = files['/etc/systemd/system/pc-agents-walls.service'][0]
        for line in ('After=t3code-agents.service', 'TimeoutStartSec=5min', 'Type=oneshot'):
            self.assertIn('\n' + line + '\n', walls)

    def test_loopback(self):
        """The agent's localhost is its own network namespace's (any port: builds, test servers), so other distros'
        and the host's localhost servers are out of reach. T3's port alone is forwarded in, from peers and allow alone
        (T3 sees a masqueraded peer as the host's end, so it binds by name: its LAN check would close every connection
        on the link-local veth); what the namespace sends out keeps the walls; nothing it starts reaches the host."""
        files = k.render(k.config())
        unit = files['/etc/systemd/system/t3code-agents.service'][0]
        nft = files['/etc/pc-agents/firewall.nft'][0]
        self.assertNotIn('SocketBind', unit)
        self.assertIn(' T3CODE_HOST=0.0.0.0\n', unit)
        self.assertNotIn('T3CODE_LAN=', unit)
        for rule in ('iifname "pca-host" ip daddr { 0.0.0.0/8, ', 'iifname "pca-host" meta nfproto ipv4 accept\n'
                     '\t\tiifname "pca-host" drop\n',
                     'oifname "pca-host" ct status dnat ip saddr { 100.101.102.103/32 } tcp dport 3800 accept\n'
                     '\t\toifname "pca-host" drop\n',
                     'chain agent_in {\n\t\ttype filter hook input priority filter; policy accept;\n'
                     '\t\tiifname "pca-host" ct state established,related accept\n\t\tiifname "pca-host" drop\n',
                     # DNAT in a table ip of its own: WSL2's kernel has nft_fib_ipv4 but not nft_fib_inet
                     'table ip pc_agents_nat {\n\tchain agent_dnat {\n\t\ttype nat hook prerouting priority dstnat; '
                     'policy accept;\n\t\tiifname != "pca-host" fib daddr type local tcp dport 3800 dnat to 169.254.211.2\n',
                     'ip daddr != 127.0.0.0/8 fib daddr type local tcp dport 3800 dnat to 169.254.211.2',
                     'ip saddr 169.254.211.2 oifname != "pca-host" masquerade', '\t\toifname "lo" drop\n'):
            self.assertIn(rule, nft)
        self.assertNotIn('4100-4199', nft)   # devPorts: only for the agent's user manager (keepUserManager)
        self.assertLess(nft.index('iifname "pca-host" ip daddr { 0.0.0.0/8'), nft.index('iifname "pca-host" meta nfproto'))
        self.machine({**CONFIG, 'allow': ['10.1.0.0/16']})   # an allowed network: reached, and may reach T3
        nft = k.render(k.config())['/etc/pc-agents/firewall.nft'][0]
        self.assertLess(nft.index('iifname "pca-host" ip daddr { 10.1.0.0/16 } accept'), nft.index('iifname "pca-host" ip daddr { 0.0.0.0/8'))
        self.assertIn('ip saddr { 100.101.102.103/32, 10.1.0.0/16 } tcp dport 3800 accept', nft)
        self.machine({**CONFIG, 'allow': ['100.64.0.0/10']})   # a peer inside an allowed net: nft refuses overlaps
        nft = k.render(k.config())['/etc/pc-agents/firewall.nft'][0]
        self.assertIn('ip saddr { 100.64.0.0/10 } tcp dport 3800 accept', nft)
        self.machine({**CONFIG, 'allow': ['10.0.0.0/8', '10.1.0.0/16', 'fd00::/8', 'fd00:1::/32']})
        nft = k.render(k.config())['/etc/pc-agents/firewall.nft'][0]
        self.assertIn('ip daddr { 10.0.0.0/8 } accept', nft)
        self.assertIn('ip6 daddr { fd00::/8 } accept', nft)
        for bad in ('80-90', '5000-4000', '4100', '4100-70000', ' 4100-4199', 4100):
            with self.subTest(devPorts=bad):
                self.machine({**CONFIG, 'devPorts': bad})
                code, out = self.check()
                self.assertEqual(code, 1, out)
                self.assertIn('devPorts', out)

    def test_loopback_rules_are_checked(self):
        self.walled()
        for name, change, wall in (
                ('unit', lambda: self.write('/etc/systemd/system/t3code-agents.service', self.read(
                    '/etc/systemd/system/t3code-agents.service').replace('NetworkNamespacePath=/run/netns/pc-agents\n', '')),
                 'file:t3code-agents.service'),
                ('loaded table', lambda: self.write('/log/nft-loaded', self.read('/log/nft-loaded').replace(
                    '\t\tiifname "pca-host" drop\n', '')), 'firewall'),
                ('no namespace', lambda: os.unlink(self.path('/run/netns/pc-agents')), 'network'),
                ('the host\'s namespace', lambda: os.link(self.path('/proc/1/ns/net'),
                                                          self.path('/run/netns/pc-agents.x')) or os.replace(
                    self.path('/run/netns/pc-agents.x'), self.path('/run/netns/pc-agents')), 'network'),
                ('T3 elsewhere', lambda: [self.write('/run/netns/pc-agents.x', ''), os.replace(
                    self.path('/run/netns/pc-agents.x'), self.path('/run/netns/pc-agents'))], 'network')):
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.setUp()
                self.walled()
                self.assertIn('PASS  network', self.check()[1])
                change()
                code, out = self.check()
                self.assertEqual(code, 1, out)
                self.assertIn('FAIL  ' + wall, out)

    def test_network_notes(self):
        """An agent with no network fails no wall (offline is no hole), but the check says why it may have none:
        no link out, or another forward chain that drops by default (rootful Docker, ufw, another WSL distro's)."""
        self.walled()
        self.assertNotIn('(note:', self.check()[1])
        self.write('/proc/sys/net/ipv4/ip_forward', '0\n')
        self.write('/log/nft-loaded', self.read('/log/nft-loaded') + ''.join(
            f'table {t} {{\n\tchain FORWARD {{\n\t\ttype filter hook forward priority filter; policy drop;\n\t}}\n}}\n'
            for t in ('ip filter', 'bridge filter')))   # a bridge's forward chain sees no routed IPv4
        out = self.check()[1]
        self.assertIn('no link out (pca-host gone or IPv4 forwarding off)', out)
        self.assertIn('a forward chain drops by default (ip filter FORWARD):', out)

    def test_config(self):
        # The kit passes these; T3 itself tells a complete object from a partial one and does not start on a partial.
        ok = {'agentSlots': {'maxPerMachine': 2}, 'providerInstances.codex-work': {'driver': 'codex'},
              'agentSlots.maxPerMachine': 2, 'providerInstances': {}, 'automaticUpdates': False}
        self.assertEqual([p for p, v in ok.items() if k.locked_problem(p, v)], [])
        bad = {'providerInstances.codex-work.enabled': True, 'agentSlots.a.b': {'x': 1}, 'linkedEnvironmentsEnabled': False,
               'linkedEnvironmentsEnabled.x': 1, 'Agent': 1, 'a..b': 1}
        self.assertEqual([p for p, v in bad.items() if not k.locked_problem(p, v)], [])
        for section in ({**CONFIG, 'organization': '   '}, {**CONFIG, 'peers': []}, {**CONFIG, 'peers': ['fd7a::1']},
                        {key: v for key, v in CONFIG.items() if key != 'peers'}):
            with self.subTest(section=section):
                self.machine(section)
                code, out = self.check()
                self.assertEqual(code, 1, out)
                self.assertIn('FAIL  check  ', out)


class GiveWay(Case):
    """giveWay: T3's unit is capped while the PC's people use it (fork-kit/pc-in-use), with a faked reporter."""
    CPU = '/sys/fs/cgroup/%s/cpu.max'

    def setUp(self):
        super().setUp()
        self.machine({**CONFIG, 'giveWay': {'cpuQuota': '50%'}})
        self.walled()
        # T3, and an as-agent unit that an older kit started before the update
        self.units = (k.SLICE + '/' + k.UNIT, 'system.slice/' + k.AS_AGENT + '-7.service')
        for unit in self.units:
            self.write(self.CPU % unit, '400000 100000\n')

    def caps(self):
        return [self.read(self.CPU % unit).split()[0] for unit in self.units]

    def report(self, *states, turn_off=False):
        """What T3's cap was after each state the reporter sends, and after its connection ended."""
        seen, real = [], k.give_way

        def give_way(c):
            why = real(c)
            seen.append(self.caps())
            if turn_off and len(seen) == 1:
                self.machine(CONFIG)
            return why
        lines = ''.join(f'{{"v":1,"state":"{s}","up":{int(pc_in_use.boot_clock() * 1000)}}}\n' for s in states)
        with mock.patch.object(k, 'give_way', give_way), \
                mock.patch.object(pc_in_use.Receiver.__init__, '__defaults__', (0, 60, time.time, pc_in_use.boot_clock,
                                                                              pc_in_use.boot_id)), \
                mock.patch.object(cli.sys, 'stdin', mock.Mock(buffer=io.BytesIO(lines.encode()))):
            code, out = self.call(cli.main, ['give-way'])
        self.assertEqual((code, out), (0, ''))
        return seen

    def test_capped_in_use_given_back_when_free_and_nothing_stopped(self):
        full, low = ['400000'] * 2, ['50000'] * 2
        self.assertEqual(self.report('in use', 'free', 'unknown', 'free'), [low, full, low, full, low])   # the end: unknown
        self.assertEqual([x for x in self.log() if x.startswith(('stop', 'restart'))], [])
        self.assertEqual(self.check()[0], 0)                 # the walls still hold: no drop-in, the unit is the kit's

    def test_no_cap_and_a_word_of_it_while_no_reporter_ever_connected(self):
        self.write(self.CPU % self.units[0], '50000 100000\n')         # an older kit capped it then
        self.assertIn('no reporter has connected', self.check('--enforce')[1])
        self.assertEqual(self.caps(), ['400000'] * 2)

    def test_the_two_minute_check_caps_a_t3_started_since_and_undoes_it_when_turned_off(self):
        self.assertEqual(self.report('in use', 'in use', 'free', turn_off=True), [['50000'] * 2, ['400000'] * 2])
        self.assertFalse(os.path.exists(self.path(k.IN_USE)))
        self.machine({**CONFIG, 'giveWay': {'cpuQuota': '50%'}})
        self.report('in use')                                # and its connection ends: unknown
        for unit in self.units:
            self.write(self.CPU % unit, '400000 100000\n')
        self.check('--enforce')
        self.assertEqual(self.caps(), ['50000'] * 2)
        self.machine(CONFIG)
        self.check('--enforce')
        self.assertEqual(self.caps(), ['400000'] * 2)
        self.assertFalse(os.path.exists(self.path(k.IN_USE)))
        self.write(self.CPU % self.units[0], 'max 100000\n')   # another distro's systemd took CPUQuota away
        self.check('--enforce')
        self.assertEqual(self.caps()[0], '400000')
        self.assertEqual(self.call(cli.main, ['give-way'])[0], 1)

    def test_a_cap_that_is_no_cap_is_refused(self):
        for bad in ({'cpuQuota': '400%'}, {'cpuQuota': '0%'}, {'cpuQuota': '50%', 'memory': '1G'}):
            with self.subTest(bad):
                self.machine({**CONFIG, 'giveWay': bad})
                self.assertRaises(k.machine_file.MachineFileError, k.config)


class CacheBack(Case):
    def test_the_file_cache_goes_back_to_windows_only_while_make_room_holds_t3(self):
        self.walled()
        drop, drain = '/proc/sys/vm/drop_caches', k.HOME + k.ROOM
        held = '{"by":"slot-filler make-room","trigger":"owner","since":"2026-12-27T00:00:00Z"}'
        for drained, want in ((None, ''), ('{"by":"owner"}', ''), ('[' * 4000, ''), (held, '1')):
            with self.subTest(drained):
                self.write(drop, '')
                if drained:
                    self.write(drain, drained)
                self.assertEqual(self.check('--enforce')[0], 0)
                self.assertEqual(self.read(drop).strip(), want)
        self.write(drop, '')
        self.assertEqual((self.check()[0], self.read(drop).strip()), (0, ''))    # a look changes nothing


class Run(Case):
    def test_timeout_kills_the_whole_group(self):
        self.write('/x', {'text': f'#!/bin/sh\nsleep 60 &\necho $! >{self.root}/pid\nwait\n', 'mode': '755'})
        r = k.run(['/x'], timeout=1)
        self.assertEqual(r.returncode, 124)
        self.assertIn('took more than 1 s', r.stderr)
        pid = int(self.read('/pid'))
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail(f'sleep {pid} still runs')


if __name__ == '__main__':
    unittest.main()
