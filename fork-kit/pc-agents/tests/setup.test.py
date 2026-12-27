"""pc-agents setup on a fake WSL2 distro (fake_distro.py): every file and mode, T3 enabled only after every wall
holds, a second run changes nothing, a run stopped at any write or a failed T3 install finishes on the next and
restarts T3, the firewall is loaded before T3 is downloaded, the owner steps run as the agent only under the unit's
walls, and a distro that is not fresh is refused with nothing changed.

  python3 -I -B fork-kit/pc-agents/tests/setup.test.py
"""
import json, os, re, shutil, signal, stat, subprocess, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_distro import CONFIG, KIT, REPO, SHA1, SHA2, Case, before_host_bind, before_netns, blob, cli, k  # noqa: E402

DPKG = '--force-confdef --force-confold --configure -a'   # how setup runs dpkg: no config-file question
# apt-get's options: no config-file question, and a wait for dpkg's lock (apt-get's own locks are retried by setup)
APT = 'Dpkg::Options::=--force-confdef Dpkg::Options::=--force-confold DPkg::Lock::Timeout=300'


class Setup(Case):
    def test_fresh_distro_serves_only_after_the_walls_hold(self):
        code, out = self.setup_run()
        self.assertEqual(code, 3, out)
        self.assertIn('FAIL  automount', out)
        self.assertIn('wsl --terminate', out)
        self.assertFalse([line for line in self.log() if line.startswith('enable')])
        self.assertIn('disable --now t3code-agents.service pc-agents-walls.timer pc-agents-update.timer', self.log())
        self.terminate()
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertNotIn('FAIL', out)
        self.assertIn('enable --now t3code-agents.service pc-agents-walls.timer pc-agents-update.timer', self.log())
        self.assertIn('tailscale up --advertise-tags=tag:pc-agents --accept-dns=false', out)
        self.assertFalse(os.path.lexists(self.path(k.PENDING)))
        self.assertIn('versions/1.2.3/t3 serve', self.read('/log/units/t3code-agents.service.active'))

    def test_every_file_and_permission(self):
        self.ready()
        c = k.config()
        record = k.record()
        for p, (text, mode) in k.render(c).items():
            st = os.lstat(self.path(p))
            self.assertTrue(stat.S_ISREG(st.st_mode), p)
            self.assertEqual((stat.S_IMODE(st.st_mode), st.st_uid), (mode, os.geteuid()), p)
            self.assertEqual(self.read(p), text, p)
            self.assertEqual(record[p], {k.sha(text)}, p)
        for p in k.masks(c):
            self.assertEqual(os.readlink(self.path(p)), '/dev/null', p)
        self.assertEqual(os.readlink(self.path('/opt/pc-agents/current')), SHA1)
        for src, (dst, mode) in k.CODE.items():
            p = self.path(f'/opt/pc-agents/{SHA1}/{dst}')
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), mode, dst)
            self.assertEqual(blob(p), blob(os.path.join(REPO, src)), dst)
        self.assertIn('agent:x:1100:1100::/home/agent:/usr/sbin/nologin', self.read('/etc/passwd'))
        self.assertIn('/etc/systemd/system/user@1100.service', k.masks(c))
        t3 = self.path('/opt/pc-agents/t3/runtime/versions/1.2.3/t3')
        self.assertEqual(os.stat(t3).st_uid, os.geteuid())
        self.assertEqual(record['/opt/pc-agents/t3/runtime/versions/1.2.3/t3'], {k.file_sha(t3[len(self.root):])})
        self.assertFalse(os.path.lexists(self.path('/home/agent/.t3')))
        # root downloads the release archive and its SHA256SUMS over HTTPS only, checks and unpacks it, and runs
        # nothing it downloaded (the fake t3 notes a run in /log/t3-ran)
        self.assertEqual(self.log('install'), [f'1.2.3 {k.arch()}'])
        fetched = [line.split()[-1] for line in self.log('curl') if 'https://example.com/' in line]
        self.assertEqual(fetched, ['https://example.com/releases/v1.2.3/SHA256SUMS',
                                   f'https://example.com/releases/v1.2.3/t3-1.2.3-linux-{k.arch()}.tar.gz'])
        self.assertTrue(all('--proto =https --proto-redir =https' in line for line in self.log('curl')
                            if 'https://' in line))
        self.assertFalse(os.path.exists(self.path('/log/t3-ran')))
        self.assertEqual(self.read('/opt/pc-agents/t3/runtime/versions/1.2.3/.install-complete'), '1.2.3\n')

    def test_what_the_files_say(self):
        self.ready()
        policy = json.loads(self.read('/etc/t3code/policy.json'))
        self.assertEqual(policy['settings'], {'agentSlots.maxPerMachine': {'value': 2, 'locked': True},
                                              'linkedEnvironmentsEnabled': {'value': True, 'locked': True}})
        self.assertEqual(policy['limits']['maxRuntimeMode'], 'full-access')
        self.assertEqual((policy['limits']['connect'], policy['limits']['webhookTasks']), (False, False))
        self.assertEqual(policy['limits']['updates'], {'mode': 'off'})   # the only thing keeping updates off
        wsl = self.read('/etc/wsl.conf')
        for line in ('[automount]\nenabled=false\nmountFsTab=false', '[interop]\nenabled=false\nappendWindowsPath=false',
                     '[boot]\nsystemd=true', 'generateResolvConf=false', '[user]\ndefault=root'):
            self.assertIn(line, wsl)
        self.assertNotIn('default=agent', wsl)
        unit = self.read('/etc/systemd/system/t3code-agents.service')
        for line in ('User=agent', 'ExecStartPre=+/usr/bin/nsenter --net=/proc/1/ns/net -- /opt/pc-agents/current/sbin/pc-agents check', 'ProtectSystem=strict',
                     'TemporaryFileSystem=/mnt:ro', 'InaccessiblePaths=-/run/WSL -/tmp/.X11-unix', 'MemoryMax=8G',
                     'CPUQuota=400%', 'Slice=pcagents.slice', 'ProtectControlGroups=yes',
                     'Delegate=memory', 'DelegateSubgroup=heavy-agents',
                     'ReadWritePaths=/sys/fs/cgroup/pcagents.slice/t3code-agents.service',
                     '-/run/tailscale', 'IPAddressAllow=100.101.102.103/32 169.254.211.1/32',
                     'ExecStart=/opt/pc-agents/t3/runtime/versions/1.2.3/t3 serve', 'T3CODE_PORT=3800',
                     'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK', 'SystemCallFilter=~io_uring_setup'):
            self.assertIn(line, unit)
        self.assertNotIn('AF_VSOCK', unit)
        nft = self.read('/etc/pc-agents/firewall.nft')
        for line in ('meta skuid != 1100 accept', '172.16.0.0/12', '10.0.0.0/8', '192.168.0.0/16', '100.64.0.0/10',
                     'fc00::/7'):
            self.assertIn(line, nft)
        self.assertEqual(self.read('/etc/resolv.conf').splitlines()[1:], ['nameserver 1.1.1.1', 'nameserver 9.9.9.9'])

    def test_second_run_changes_nothing(self):
        self.ready()
        before = self.snapshot()
        self.write('/log/units/pc-agents-update.service.limit', '')   # an earlier timer lost the setup lock
        os.unlink(self.path('/log/systemctl'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(self.path('/log/units/pc-agents-update.service.limit')))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse([line for line in self.log() if line.startswith('restart')])
        self.assertEqual(len(self.log('install')), 1)   # T3 downloaded once

    def test_vm_memory_settings_are_set_on_every_run_without_a_t3_restart(self):   # wsl.exe timed out (order-7 blocks)
        self.ready()
        self.assertEqual(self.read(k.VM_SYSCTL).splitlines()[-2:],
                         ['vm.watermark_scale_factor = 200', 'vm.compaction_proactiveness = 50'])
        vm = ('/proc/sys/vm/watermark_scale_factor', '/proc/sys/vm/compaction_proactiveness')
        self.assertEqual([self.read(p) for p in vm], ['200\n', '50\n'])
        # a value put back since (another distro's root) and the file gone (a run of a kit without it): set again
        self.write(vm[0], '10\n')
        os.unlink(self.path(k.VM_SYSCTL))
        os.unlink(self.path('/log/systemctl'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual([self.read(p) for p in vm], ['200\n', '50\n'])
        self.assertTrue(os.path.exists(self.path(k.VM_SYSCTL)))
        self.assertFalse([line for line in self.log() if line.startswith('restart')])

    def test_new_release_or_config_restarts_t3(self):
        self.ready()
        os.unlink(self.path('/log/systemctl'))
        self.assertEqual(self.setup_run(SHA2)[0], 0)
        self.assertEqual(os.readlink(self.path('/opt/pc-agents/current')), SHA2)
        self.assertIn('restart t3code-agents.service', self.log())
        os.unlink(self.path('/log/systemctl'))
        self.machine({**CONFIG, 'memoryMax': '4G'})
        self.assertEqual(self.setup_run(SHA2)[0], 0)
        self.assertIn('MemoryMax=4G', self.read('/etc/systemd/system/t3code-agents.service'))
        self.assertIn('restart t3code-agents.service', self.log())

    def test_stopped_half_way_then_run_again(self):
        self.no_watch()
        self.terminate()
        self.same_fleet_walls()   # all pass, as `wsl --terminate` left them: this test is about the writes
        self.assertEqual(self.setup_run()[0], 0)
        whole = self.same_files()
        real_put, writes = cli.put, []

        def counting(*a, **kw):
            writes.append(a[0])
            return real_put(*a, **kw)
        cli.put = counting
        self.addCleanup(setattr, cli, 'put', real_put)
        shutil.rmtree(self.root)
        self.setUp()
        self.terminate()
        self.setup_run()
        total = len(writes)
        self.assertGreater(total, 20)
        for stop in range(1, total + 1):
            shutil.rmtree(self.root)
            self.setUp()
            self.terminate()

            def stopping(*a, n=[0], **kw):
                n[0] += 1
                if n[0] == stop:
                    raise KeyboardInterrupt
                return real_put(*a, **kw)
            cli.put = stopping
            with self.assertRaises(KeyboardInterrupt):
                self.setup_run()
            cli.put = real_put
            if stop < total:   # the last write is the marker right before the restart, after the enable
                self.assertFalse([line for line in self.log() if line.startswith('enable')], f'stopped at write {stop}')
            code, out = self.setup_run()
            self.assertEqual(code, 0, f'stopped at write {stop} ({writes[stop - 1]}): {out}')
            self.assertEqual(self.same_files(), whole, f'stopped at write {stop}')
            self.assertIn('enable --now t3code-agents.service pc-agents-walls.timer pc-agents-update.timer', self.log())

    def test_t3_install_fails_then_works(self):
        self.terminate()
        self.write('/log/install-fail', '')
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('T3 install failed', out)
        self.assertFalse([line for line in self.log() if line.startswith('enable')])
        os.unlink(self.path('/log/install-fail'))
        self.assertEqual(self.setup_run()[0], 0)

    def test_t3_installed_loose_is_made_roots_alone(self):   # tar keeps the archive's modes; mktemp -d is 0700
        self.terminate()
        self.write('/log/install-loose', '')
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        d = self.path('/opt/pc-agents/t3/runtime/versions/' + CONFIG['t3Version'])
        self.assertEqual(stat.S_IMODE(os.lstat(d).st_mode), 0o755)
        for p in (d + '/lib', d + '/lib/x'):
            self.assertEqual(stat.S_IMODE(os.lstat(p).st_mode), 0o755, p)
        self.assertEqual(stat.S_IMODE(os.lstat(d + '/lib/x/m.js').st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(os.lstat(d + '/lib/s').st_mode), 0o755)   # no setuid left
        self.assertEqual(os.readlink(d + '/lib/y'), 'x')
        self.assertEqual(len(self.log('install')), 1)

    def test_t3_with_a_link_out_is_refused_and_the_target_untouched(self):
        self.terminate()
        self.write('/log/install-link-out', '')
        self.write('/log/outside', 'o\n')
        os.chmod(self.path('/log/outside'), 0o664)
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn(f'T3 1.2.3 refused: t3-1.2.3-linux-{k.arch()}/out links to {self.root}/log/outside, out of '
                      'the folder', out)
        self.assertEqual(stat.S_IMODE(os.stat(self.path('/log/outside')).st_mode), 0o664)
        self.assertEqual(os.listdir(self.path('/opt/pc-agents/t3/runtime/versions')), [])   # nothing left
        self.assertFalse([line for line in self.log() if line.startswith('enable')])

    def test_a_release_archive_that_is_not_the_one_named_or_unpacks_out_is_refused(self):
        for marker, said in (
                ('sums-bad', f't3-1.2.3-linux-{k.arch()}.tar.gz has SHA-256 '),
                ('tar-outside', f't3-1.2.3-linux-{k.arch()}/../evil is not under t3-1.2.3-linux-{k.arch()}/'),
                ('tar-through-link', f't3-1.2.3-linux-{k.arch()}/l/f is unpacked through or over a link'),
                ('tar-hardlink-out', f't3-1.2.3-linux-{k.arch()}/h links to /etc/passwd, not a file before it')):
            with self.subTest(marker):
                kept = self.keep()
                self.terminate()
                self.write('/log/' + marker, '')
                code, out = self.setup_run()
                self.assertEqual(code, 1, out)
                self.assertIn('T3 1.2.3 refused: ' + said, out)
                self.assertEqual(os.listdir(self.path('/opt/pc-agents/t3/runtime/versions')), [])
                self.assertFalse([p for p in self.snapshot() if p.endswith(('/evil', '/f', '/h'))])
                self.assertFalse([line for line in self.log() if line.startswith('enable')])
                self.restore(kept)

    def test_setuid_in_the_runtime_fails_the_runtime_wall(self):
        self.ready()
        d = self.path('/opt/pc-agents/t3/runtime/versions/' + CONFIG['t3Version'])
        self.write(d[len(self.root):] + '/x', '')
        os.chmod(d + '/x', 0o4755)
        self.assertIn('is setuid or setgid', cli.tree(d[len(self.root):], d[len(self.root):]) or '')

    def test_runtime_closed_or_half_removed_is_installed_again(self):
        self.ready()
        v = '/opt/pc-agents/t3/runtime/versions/'
        d = self.path(v + CONFIG['t3Version'])
        os.chmod(d, 0o700)   # stopped before root_alone opened it: the agent could not run t3
        self.write(v + '.removing-1/lib/a', '')   # a removal stopped half-way
        os.unlink(self.path('/log/systemctl'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertIn('is not mode 0755: removing it', out)
        self.assertIn('stop t3code-agents.service', self.log())
        self.assertIn('restart t3code-agents.service', self.log())
        self.assertEqual(stat.S_IMODE(os.lstat(d).st_mode), 0o755)
        self.assertEqual(sorted(os.listdir(self.path(v))), [CONFIG['t3Version']])
        self.assertEqual(len(self.log('install')), 2)

    def test_loose_t3_from_an_older_setup_is_installed_again(self):
        self.terminate()
        self.write('/log/install-loose', '')
        self.assertEqual(self.setup_run()[0], 0)
        d = self.path('/opt/pc-agents/t3/runtime/versions/' + CONFIG['t3Version'])
        os.chmod(d + '/lib', 0o775)   # as an older kit's install left it (upstream's tar kept the archive's modes)
        self.assertEqual(self.check()[0], 1)   # the runtime wall fails, as on the PC
        os.unlink(self.path('/log/install-loose'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertIn(': removing it to install T3', out)
        self.assertEqual(len(self.log('install')), 2)
        d = self.path('/opt/pc-agents/t3/runtime/versions/' + CONFIG['t3Version'])
        self.assertFalse(os.path.lexists(d + '/lib'))
        before = self.snapshot()
        self.assertEqual(self.setup_run()[0], 0)
        self.assertEqual(len(self.log('install')), 2)
        self.assertEqual(self.snapshot(), before)

    def test_stopped_while_removing_a_loose_runtime_then_run_again(self):
        self.ready()
        v = '/opt/pc-agents/t3/runtime/versions/'
        d = self.path(v + CONFIG['t3Version'])
        os.chmod(d, 0o700)
        real = cli.shutil.rmtree

        def stopped(path, *a, **kw):
            os.unlink(os.path.join(path, 't3'))   # part removed, then stopped
            raise KeyboardInterrupt
        cli.shutil.rmtree = stopped
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.setup_run()
        finally:
            cli.shutil.rmtree = real
        self.assertNotIn(v + CONFIG['t3Version'] + '/t3', k.record())   # no old hash for the new t3 to match
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(os.listdir(self.path(v))), [CONFIG['t3Version']])
        self.assertEqual(stat.S_IMODE(os.lstat(d).st_mode), 0o755)

    def test_failed_t3_install_on_upgrade_still_restarts_t3_on_the_next_run(self):
        self.ready()
        os.unlink(self.path('/log/systemctl'))
        self.machine({**CONFIG, 't3Version': '1.2.4'})
        self.write('/log/install-fail', '')
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('T3 restarts once it succeeds', out)
        self.assertTrue(os.path.isfile(self.path(k.PENDING)))
        os.unlink(self.path('/log/install-fail'))
        self.assertEqual(self.setup_run()[0], 0)
        self.assertIn('restart t3code-agents.service', self.log())
        self.assertIn('versions/1.2.4/t3 serve', self.read('/log/units/t3code-agents.service.active'))
        self.assertFalse(os.path.lexists(self.path(k.PENDING)))

    def stop_after(self, path, before=False):
        """Run setup, stopped (as by a kill) right after path is written, or right before."""
        real_put = cli.put

        def stopping(p, *a, **kw):
            if p == path and before:
                raise KeyboardInterrupt
            changed = real_put(p, *a, **kw)
            if p == path:
                raise KeyboardInterrupt
            return changed
        cli.put = stopping
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.setup_run()
        finally:
            cli.put = real_put

    def test_killed_after_the_policy_is_written_still_restarts_t3(self):
        self.ready()
        os.unlink(self.path('/log/systemctl'))
        self.machine({**CONFIG, 'maxRuntimeMode': 'approval-required'})
        self.stop_after('/etc/t3code/policy.json')
        running = '/log/units/t3code-agents.service.active'
        self.assertNotIn('approval-required', self.read(running))   # the old T3 still runs with the old policy
        self.assertIn('approval-required', self.read('/etc/t3code/policy.json'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertIn('restart t3code-agents.service', self.log())
        self.assertIn('approval-required', self.read(running))
        os.unlink(self.path('/log/systemctl'))
        self.assertEqual(self.setup_run()[0], 0)   # and only once
        self.assertFalse([line for line in self.log() if line.startswith('restart')])

    def test_killed_at_a_write_then_the_machine_file_edited(self):
        unit = '/etc/systemd/system/t3code-agents.service'
        for before in (True, False):   # the record already names the new file, which is or is not written yet
            with self.subTest(before=before):
                self.ready()
                self.machine({**CONFIG, 'memoryMax': '4G'})
                self.stop_after(unit, before)
                self.machine({**CONFIG, 'memoryMax': '2G'})   # the owner changes their mind before running again
                code, out = self.setup_run()
                self.assertEqual(code, 0, out)
                self.assertIn('MemoryMax=2G', self.read(unit))
                self.assertEqual(k.record()[unit], {k.file_sha(unit)})
                shutil.rmtree(self.root)
                self.setUp()

    def test_nftables_installed_after_a_package_list_update(self):
        os.replace(self.path('/usr/sbin/nft'), self.path('/log/nft-package'))
        os.unlink(self.path('/log/packages/nftables'))
        self.terminate()
        self.write('/log/apt-fail', '')
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('apt-get update && apt-get install -y nftables libatomic1 unzip', out)
        os.unlink(self.path('/log/apt-fail'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.log('apt-get'), ['update', 'update', 'install -y nftables libatomic1 unzip'])

    def test_libatomic1_and_unzip_are_installed_once(self):
        """Node (the agents' tool) does not start without libatomic.so.1 and the agent has no sudo; unzip is for
        postinstall steps. A fresh Ubuntu has neither (#269)."""
        self.ready()
        self.assertEqual(self.log('apt-get'), ['update', 'install -y libatomic1 unzip'])
        for p in ('libatomic1', 'unzip'):
            self.assertEqual(self.read('/log/packages/' + p), 'install ok installed\n')
        for log in ('apt-get', 'dpkg', 'systemctl'):
            os.unlink(self.path('/log/' + log))
        self.assertEqual(self.setup_run()[0], 0)   # runs again: nothing to install
        self.assertEqual(self.log('apt-get'), [])
        self.assertEqual(self.log('dpkg'), [])
        self.write('/log/packages/unzip', 'install ok unpacked')   # an apt-get stopped half-way
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.log('dpkg'), ['--audit', DPKG])   # first: apt-get refuses while dpkg was interrupted
        self.assertEqual(self.log('apt-get'), ['update', 'install -y unzip'])
        self.assertFalse([line for line in self.log() if line.startswith('restart')])   # no T3 restart for a package

    def test_a_held_package_counts_as_installed(self):
        """`apt-mark hold` makes the status `hold ok installed`: installed, so no apt-get on every run (#296)."""
        self.ready()
        for log in ('apt-get', 'dpkg'):
            os.unlink(self.path('/log/' + log))
        self.write('/log/packages/unzip', 'hold ok installed')
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.log('apt-get'), [])
        self.assertEqual(self.log('dpkg'), [])

    def test_packages_are_installed_after_the_kits_own_resolv_conf(self):
        """A distro of an older kit (no libatomic1) whose machine file's nameservers broke DNS: the corrected
        nameservers reach resolv.conf before apt-get needs them, and a run stopped at apt-get goes on (#296)."""
        self.ready()
        os.unlink(self.path('/log/packages/libatomic1'))
        self.write('/log/dns', 'nameserver 8.8.8.8')   # the mirror resolves only through the corrected nameserver
        self.machine({**CONFIG, 'nameservers': ['8.8.8.8']})
        self.write('/log/apt-fail', '')   # and the network is down for this run
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('nameserver 8.8.8.8\n', self.read('/etc/resolv.conf'))   # written before apt-get
        self.assertEqual(self.check()[0], 1)   # between the two runs: the files changed, T3 did not restart (#321)
        os.unlink(self.path('/log/apt-fail'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read('/log/packages/libatomic1'), 'install ok installed\n')
        self.assertEqual(self.check()[0], 0)

    def test_dpkg_and_apt_get_ask_nothing(self):
        """stdin is /dev/null: a config-file question (an upgrade stopped half-way over an edited file) or a debconf
        one takes its default instead of failing at end of file (#296)."""
        self.write('/log/questions', '')
        self.ready()
        self.assertEqual(self.read('/log/packages/unzip'), 'install ok installed\n')
        self.write('/log/packages/unzip', 'install ok unpacked')
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read('/log/packages/unzip'), 'install ok installed\n')
        self.assertEqual(set(self.log('apt-get-options')), {APT})   # every apt-get run, every option (#321)

    def test_dpkg_configure_runs_only_when_something_is_half_installed(self):
        """`dpkg --configure -a` takes dpkg's lock without waiting: on a fresh distro with nothing half-installed
        it is not run, so unattended-upgrades holding that lock is left to apt-get's own wait (#321). A journal file
        whose name is not all digits (the whole name: not 0003.new) is one apt-get does not look at either, and a
        distro without that folder, or with it empty, has no journal (#349)."""
        fresh = self.keep()
        self.assertFalse(os.path.lexists(self.path('/var/lib/dpkg')))
        for p in (None, '/var/lib/dpkg/updates/', '/var/lib/dpkg/updates/tmp.i', '/var/lib/dpkg/updates/0003.new'):
            with self.subTest(p):
                self.restore(fresh)
                if p:
                    self.write(p, '')
                self.ready()
                self.assertEqual(self.log('dpkg'), ['--audit'])
                self.assertEqual(self.log('apt-get'), ['update', 'install -y libatomic1 unzip'])

    def test_an_updates_folder_it_cannot_read_counts_as_interrupted(self):
        """apt skips a /var/lib/dpkg/updates it cannot read; setup runs `dpkg --configure -a` then, which costs one
        dpkg run that waits for its lock and finds nothing to do (#349)."""
        fresh = self.keep()
        full = self.path('/var/lib/dpkg/updates')
        self.addCleanup(lambda: os.path.isdir(full) and os.chmod(full, 0o755))
        for how in ('a file', 'mode 000'):   # ENOTDIR, EACCES (the tests never run as root)
            with self.subTest(how):
                self.restore(fresh)
                if how == 'a file':
                    self.write('/var/lib/dpkg/updates', '')
                else:
                    self.write('/var/lib/dpkg/updates/', '')
                    os.chmod(full, 0)
                self.ready()
                self.assertEqual(self.log('dpkg'), ['--audit', DPKG])
                self.assertEqual(self.log('apt-get'), ['update', 'install -y libatomic1 unzip'])

    def test_dpkg_configure_runs_when_its_audit_fails(self):
        """A `dpkg --audit` that fails and names nothing (a status file it cannot parse) is not taken as all clear:
        `dpkg --configure -a` runs (#349)."""
        self.write('/log/dpkg-audit-fail', '')
        self.ready()
        self.assertEqual(self.log('dpkg'), ['--audit', DPKG])

    def test_an_interrupted_dpkg_that_names_nothing_is_finished(self):
        """dpkg stopped after its last status change but before saving it (`wsl --shutdown` during
        unattended-upgrades): its journal under /var/lib/dpkg/updates says installed, so `dpkg --audit` names
        nothing, yet apt-get install refuses ("dpkg was interrupted") while that folder holds a file named all
        digits, on every run. Setup finishes it first, as apt asks; the next run has nothing to finish (#349)."""
        self.write('/var/lib/dpkg/updates/0003', 'Package: unzip\nStatus: install ok installed\n')
        self.write('/var/lib/dpkg/updates/tmp.i', '')
        self.ready()
        self.assertEqual(self.log('dpkg'), ['--audit', DPKG])
        self.assertEqual(os.listdir(self.path('/var/lib/dpkg/updates')), ['tmp.i'])
        self.assertEqual(self.log('apt-get'), ['update', 'install -y libatomic1 unzip'])
        os.unlink(self.path('/log/packages/unzip'))   # and a later run with a package to install
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.log('dpkg'), ['--audit', DPKG, '--audit'])

    def test_a_lock_apt_daily_holds_is_waited_for(self):
        """A new distro where apt-daily runs: apt-get update's lists lock, install's archives lock and dpkg's own
        lock are taken without a wait (only DPkg::Lock::Timeout's frontend lock waits), so setup tries again (#321)."""
        self.write('/log/packages/unzip', 'install ok unpacked')   # an upgrade stopped half-way
        for name in ('dpkg-locked', 'apt-locked-update', 'apt-locked-install'):
            self.write('/log/' + name, '2')
        self.ready()
        self.assertEqual(self.log('dpkg'), ['--audit'] + [DPKG] * 3)
        self.assertEqual(self.log('apt-get'), ['update'] * 3 + ['install -y libatomic1 unzip'] * 3)
        self.assertEqual(self.read('/log/packages/libatomic1'), 'install ok installed\n')
        self.assertEqual(self.check()[0], 0)

    def test_a_lock_is_told_apart_under_any_locale(self):
        """sudo keeps LANG and LC_*, and apt and dpkg ship translations: setup runs them under LC_ALL=C, so a lock
        held while the owner's locale is German is still waited for (#349)."""
        env = {n: v for n, v in os.environ.items() if n not in ('LC_ALL', 'LC_MESSAGES')}
        with mock.patch.dict(os.environ, {**env, 'LANG': 'de_DE.UTF-8'}, clear=True):
            self.write('/log/packages/unzip', 'install ok unpacked')
            for name in ('dpkg-locked', 'apt-locked-update', 'apt-locked-install'):
                self.write('/log/' + name, '2')
            self.ready()
        self.assertEqual(self.log('dpkg'), ['--audit'] + [DPKG] * 3)
        self.assertEqual(self.log('apt-get'), ['update'] * 3 + ['install -y libatomic1 unzip'] * 3)

    def test_a_lock_file_it_may_not_open_is_not_waited_for(self):
        """apt-get adds `Unable to lock directory` to any lock failure, also one no other apt-get causes (here the
        lock file cannot be opened): that one is not tried again for 5 minutes, nor named as a busy apt (#349)."""
        self.write('/log/apt-denied', '')
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('Permission denied', out)
        self.assertNotIn('Another apt-get or dpkg still runs', out)
        self.assertEqual(self.log('apt-get'), ['update'])

    def test_a_lock_held_past_the_wait_is_named_with_its_own_fix(self):
        """A lock still held after the wait (5 minutes on a machine): the advice is to wait for the other apt-get or
        dpkg, not to fix the network; nothing is installed, and the next run goes on."""
        for name, failed in (('dpkg-locked', 'dpkg --configure -a failed'),
                             ('apt-locked-update', 'apt-get update failed'),
                             ('apt-locked-install', 'apt-get install failed')):
            with self.subTest(lock=name):
                # One try: the wait is over, however long that try took. Set in each subtest: setUp() at its end
                # puts back setUp's 60 s wait, which a lock that is never let go spins through (#2309).
                k.LOCK_WAIT = 0
                self.ready()
                os.unlink(self.path('/log/packages/libatomic1'))
                self.write('/log/packages/unzip', 'install ok unpacked')
                self.write('/log/' + name, '1000000')
                code, out = self.setup_run()
                self.assertEqual(code, 1, out)
                self.assertIn(failed, out)
                self.assertIn('Could not get lock' if 'apt' in name else 'locked by another process', out)
                self.assertIn('Another apt-get or dpkg still runs', out)
                self.assertNotIn('network', out)
                self.assertEqual(self.read('/log/' + name), '999999\n', 'the held lock was tried more than once')
                self.assertFalse(os.path.exists(self.path('/log/packages/libatomic1')))
                os.unlink(self.path('/log/' + name))
                code, out = self.setup_run()
                self.assertEqual(code, 0, out)
                self.assertEqual(self.read('/log/packages/libatomic1'), 'install ok installed\n')
                shutil.rmtree(self.root)
                self.setUp()

    def test_t3_that_does_not_start_is_reported(self):
        self.ready()
        self.write('/log/t3-crash', '')
        self.machine({**CONFIG, 'memoryMax': '4G'})
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('journalctl -u t3code-agents.service', out)
        self.assertNotIn('its log:', out)   # an empty journal: the message still comes
        self.assertIn('exit status 1', out)   # with the main process's exit status
        self.write('/log/t3-crash', '77')
        code, out = self.setup_run()
        self.assertIn('exit status 77: T3 cannot apply the managed policy', out)
        self.assertTrue(os.path.isfile(self.path(k.PENDING)))
        # T3's own error comes with it, from the unit's journal
        self.write('/log/journal', 'starting\n[12:00:01.234] ERROR (#1): ManagedPolicyFileError: T3 Code cannot use '
                                   'the managed policy \x1b]52;c;eA==\x07at x\n    at stack (y.js:1)\n'
                                   'Main process exited, code=exited, status=77/NOPERM\n')
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('its log: [12:00:01.234] ERROR (#1): ManagedPolicyFileError: T3 Code cannot use the managed '
                      'policy ?]52;c;eA==?at x:', out)   # terminal controls from the journal never reach the terminal
        args = self.log('journalctl')[-1].split()   # only this run's journal, not an earlier crash's
        self.assertEqual(args[:2] + args[4:], ['-u', 't3code-agents.service', '-n', '80', '-o', 'cat', '--no-pager'])
        self.assertEqual(args[2], '--since')
        self.assertLessEqual(abs(int(args[3].lstrip('@')) - time.time()), 300)
        os.unlink(self.path('/log/t3-crash'))
        self.assertEqual(self.setup_run()[0], 0)
        self.assertFalse(os.path.lexists(self.path(k.PENDING)))


    def test_how_t3_ended_is_said_only_when_not_cleanly(self):
        self.ready()
        self.machine({**CONFIG, 'memoryMax': '4G'})
        for crash, said in (('2 9', 'killed by signal 9'), ('3 6', 'killed by signal 6'), ('1 0', None)):
            self.write('/log/t3-crash', crash)   # ExecMainCode ExecMainStatus: CLD_KILLED, CLD_DUMPED, a clean exit
            code, out = self.setup_run()
            self.assertEqual(code, 1, out)
            self.assertIn('T3 did not start or stay up', out)
            if said:
                self.assertIn(said, out)
            else:
                self.assertNotIn('exit status', out)
                self.assertNotIn('killed', out)

    def test_t3_that_dies_a_moment_after_the_restart_is_reported(self):
        self.ready()
        self.write('/log/t3-dies', '')   # T3 starts, then exits on something it cannot apply
        self.machine({**CONFIG, 'memoryMax': '4G'})
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('T3 did not start or stay up (T3 is inactive)', out)
        self.assertNotIn('done:', out)
        self.assertTrue(os.path.isfile(self.path(k.PENDING)))
        os.unlink(self.path('/log/t3-dies'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.lexists(self.path(k.PENDING)))

    def test_a_watch_looks_twice_even_when_its_first_look_outlasts_it(self):
        # A loaded machine: the first look at T3 takes longer than the whole watch. One look is not "stayed up".
        self.ready()
        self.write('/log/t3-dies', '')
        self.machine({**CONFIG, 'memoryMax': '4G'})
        k.SETTLE = 1e-9
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('T3 did not start or stay up (T3 is inactive)', out)

    def test_rerun_within_the_start_limit_still_restarts_t3(self):
        self.ready()
        self.write('/log/units/t3code-agents.service.limit', '')   # systemd: start request repeated too quickly
        self.machine({**CONFIG, 'memoryMax': '4G'})
        os.unlink(self.path('/log/systemctl'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        log = self.log()
        self.assertLess(log.index('reset-failed t3code-agents.service pc-agents-network.service'), log.index('restart t3code-agents.service'))

    def test_agent_of_an_older_kit_gets_no_login_shell(self):
        self.ready()
        self.write('/etc/passwd', self.read('/etc/passwd').replace('/home/agent:/usr/sbin/nologin', '/home/agent:/bin/bash'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertIn('agent:x:1100:1100::/home/agent:/usr/sbin/nologin', self.read('/etc/passwd'))
        self.assertEqual(self.log('usermod'), ['--shell /usr/sbin/nologin agent'])
        os.unlink(self.path('/log/usermod'))
        self.assertEqual(self.setup_run()[0], 0)
        self.assertEqual(self.log('usermod'), [])   # once

    def test_namespace_made_once_and_never_the_hosts(self):
        """load-firewall makes the agent's namespace, its veth and route, and IPv4 forwarding; a rerun keeps a live
        one (T3 is not restarted for it); a namespace file that is the host's own is made again, so the veth and the
        default route never go to the host's namespace (#2132)."""
        self.ready()
        ip = self.log('ip')
        for line in ('netns add pc-agents', 'link add pca-host type veth peer name pca-agent netns pc-agents',
                     '-n pc-agents route replace default via 169.254.211.1'):
            self.assertIn(line, ip)
        self.assertEqual(self.read('/proc/sys/net/ipv4/ip_forward'), '1\n')
        ns = os.stat(self.path('/run/netns/pc-agents')).st_ino
        os.unlink(self.path('/log/ip'))
        os.unlink(self.path('/log/systemctl'))
        self.assertEqual(self.setup_run()[0], 0)
        self.assertNotIn('netns add pc-agents', self.log('ip'))
        self.assertEqual(os.stat(self.path('/run/netns/pc-agents')).st_ino, ns)
        self.assertNotIn('restart t3code-agents.service', self.log())
        os.unlink(self.path('/run/netns/pc-agents'))   # `ip netns attach pc-agents 1`: the host's own namespace
        os.link(self.path('/proc/1/ns/net'), self.path('/run/netns/pc-agents'))
        os.unlink(self.path('/log/ip'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        ip = self.log('ip')
        self.assertLess(ip.index('netns delete pc-agents'), ip.index('netns add pc-agents'))
        self.assertLess(ip.index('netns add pc-agents'), ip.index('link add pca-host type veth peer name pca-agent netns pc-agents'))
        self.assertNotEqual(os.stat(self.path('/run/netns/pc-agents')).st_ino, os.stat(self.path('/proc/1/ns/net')).st_ino)
        self.assertIn('restart t3code-agents.service', self.log())   # T3 was in the old one
        self.assertIn('stop pc-agents-network.service', self.log())   # an older kit's, left active, runs again
        self.write('/run/netns/other', '')   # another's namespace, not the one load-firewall made (a new inode)
        os.replace(self.path('/run/netns/other'), self.path('/run/netns/pc-agents'))
        other = os.stat(self.path('/run/netns/pc-agents')).st_ino
        # A second link keeps that inode in use: once `netns delete` frees it, the next file can get its number.
        os.link(self.path('/run/netns/pc-agents'), self.path('/other-netns-held'))
        os.unlink(self.path('/log/ip'))
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertIn('netns add pc-agents', self.log('ip'))
        self.assertNotEqual(os.stat(self.path('/run/netns/pc-agents')).st_ino, other)


class RestartPending(Case):
    """The restart wall with setup: a T3 that started before setup's last change fails `check`."""
    stop_after = Setup.stop_after

    def test_interrupted_upgrade_keeps_old_t3_and_check_fails(self):   # lenspcas1 #1
        self.ready()
        self.machine({**CONFIG, 't3Version': '1.2.4', 'maxRuntimeMode': 'approval-required'})
        self.write('/log/install-fail', '')
        self.assertEqual(self.setup_run()[0], 1)
        running = self.read('/log/units/t3code-agents.service.active')
        self.assertIn('versions/1.2.3/t3 serve', running)
        self.assertIn('full-access', running)
        code, out = self.call(cli.main, ['as-agent', '--', 'sh'])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.log('systemd-run'), [])
        os.unlink(self.path('/log/systemctl'))
        code, out = self.check('--enforce')
        self.assertNotEqual(code, 0, out)
        self.assertIn('FAIL  restart', out)
        self.assertIn('stop t3code-agents.service', self.log())
        os.unlink(self.path('/log/install-fail'))
        self.assertEqual(self.setup_run()[0], 0)
        self.assertIn('versions/1.2.4/t3 serve', self.read('/log/units/t3code-agents.service.active'))
        self.assertEqual(self.check('--enforce')[0], 0)

    def test_killed_after_the_policy_is_written_check_fails(self):   # lenspcac1 #3
        self.ready()
        self.machine({**CONFIG, 'maxRuntimeMode': 'approval-required'})
        self.stop_after('/etc/t3code/policy.json')
        self.assertNotIn('approval-required', self.read('/log/units/t3code-agents.service.active'))
        self.assertNotEqual(self.check('--enforce')[0], 0)

    def test_upgrade_killed_at_any_write_fails_check_until_run_again(self):
        def files():
            return self.same_files(skip=(k.PENDING, k.RECORD))
        upgrade = {**CONFIG, 'memoryMax': '4G', 'maxRuntimeMode': 'approval-required'}
        real_put, writes = cli.put, []
        self.addCleanup(setattr, cli, 'put', real_put)
        self.no_watch()
        self.ready()
        self.same_fleet_walls()   # all pass, as on the machine set up all the way: this test is about the writes
        self.machine(upgrade)
        upgradable = self.keep()   # a machine set up all the way, its config just changed
        cli.put = lambda *a, **kw: writes.append(a[0]) or real_put(*a, **kw)
        self.assertEqual(self.setup_run(SHA2)[0], 0)
        cli.put = real_put
        self.assertGreater(len(writes), 10)
        whole = files()   # the upgrade run all the way: a rerun after any stop must leave the same files
        # Compared by mode, owner and group too, not content alone: a rerun that left one file with another mode or
        # group differs. (Owner: every file here is the test's own, and only root could chown one. Group: the test's
        # user can move a file to another group it is in, when it is in one.)
        some = next(p for p, v in sorted(whole.items()) if stat.S_ISREG(v[0]))
        os.chmod(self.path(some), stat.S_IMODE(whole[some][0]) ^ 0o044)
        self.assertNotEqual(files(), whole, some)
        os.chmod(self.path(some), stat.S_IMODE(whole[some][0]))
        self.assertEqual(files(), whole)
        gid = os.lstat(self.path(some)).st_gid
        other = next((g for g in os.getgroups() if g != gid), None)
        if other is None:   # said, so a run where this part did not happen shows it
            print('setup.test.py: the group part of the killed-upgrade self-check is skipped: the test user is in '
                  'one group only', file=sys.stderr)
        else:
            os.chown(self.path(some), -1, other)
            self.assertNotEqual(files(), whole, some)
            os.chown(self.path(some), -1, gid)
            self.assertEqual(files(), whole)
        for stop in range(1, len(writes) + 1):
            self.restore(upgradable)
            before = files()

            def stopping(*a, n=[0], **kw):
                n[0] += 1
                if n[0] == stop:
                    raise KeyboardInterrupt
                return real_put(*a, **kw)
            cli.put = stopping
            with self.assertRaises(KeyboardInterrupt):
                self.setup_run(SHA2)
            cli.put = real_put
            code, out = self.check()
            if files() != before:   # something T3 runs with changed
                self.assertIn('FAIL  restart', out, f'stopped at write {stop} ({writes[stop - 1]})')
            code, out = self.setup_run(SHA2)
            self.assertEqual(code, 0, f'stopped at write {stop}: {out}')
            code, out = self.check()
            self.assertEqual(code, 0, f'stopped at write {stop}: {out}')
            self.assertEqual(files(), whole, f'stopped at write {stop} ({writes[stop - 1]})')

    def test_check_passes_on_its_own_restart_and_a_kill_while_watching_restarts_again(self):
        self.ready()
        self.machine({**CONFIG, 'memoryMax': '4G'})
        real, seen = cli.stays_up, []

        def watching():   # killed while setup watches the restarted T3
            seen.append(self.check())
            raise KeyboardInterrupt
        cli.stays_up = watching
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.setup_run()
        finally:
            cli.stays_up = real
        self.assertEqual(seen[0][0], 0, seen[0][1])   # the T3 setup just restarted is not stale
        self.assertTrue(os.path.isfile(self.path(k.PENDING)))
        self.assertEqual(self.check()[0], 0)
        os.unlink(self.path('/log/systemctl'))
        self.assertEqual(self.setup_run()[0], 0)
        self.assertIn('restart t3code-agents.service', self.log())   # once more, then the marker goes
        self.assertFalse(os.path.lexists(self.path(k.PENDING)))

    def test_marker_of_an_older_kit_fails_until_setup_runs_again(self):
        self.ready()
        self.write(k.PENDING, 'setup changed what T3 runs with; the next good run restarts T3 and removes this\n')
        self.assertIn('FAIL  restart', self.check()[1])
        os.unlink(self.path('/log/systemctl'))
        self.assertEqual(self.setup_run()[0], 0)
        self.assertIn('restart t3code-agents.service', self.log())
        self.assertFalse(os.path.lexists(self.path(k.PENDING)))
        self.assertEqual(self.check()[0], 0)


class Signals(Case):
    def test_setup_retires_only_the_installed_give_way_and_keeps_free_through_reconnect(self):
        self.machine({**CONFIG, 'giveWay': {'cpuQuota': '50%'}})
        self.ready()
        script = self.path(k.OPT + '/current/sbin/pc-agents')
        record = self.path(k.IN_USE)
        use = cli.pc_in_use
        # The installed reader, with an acknowledgement in place of writing the CPU limit.
        with open(self.path(k.OPT + '/current/lib/pc_agents.py'), 'a') as f:
            f.write("\ndef give_way(c): return 'received'\n")

        def start(path):
            p = subprocess.Popen([path, 'give-way'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 env={'PC_AGENTS_ROOT': self.root})
            self.addCleanup(p.communicate)
            p.stdin.write(b'{"v":1,"state":"free","up":1}\n')
            p.stdin.flush()
            self.assertEqual(p.stdout.readline(), b'pc-agents: received\n')
            return p

        other = start(shutil.copy(script, script + '-other'))
        old = start(script)
        put = cli.put

        def interrupted(path, *args, **kwargs):
            changed = put(path, *args, **kwargs)
            if path == k.OPT + '/current':
                raise KeyboardInterrupt
            return changed

        with mock.patch.object(cli, 'put', interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.setup_run(SHA2)
        self.assertEqual(os.readlink(self.path(k.OPT + '/current')), SHA2)
        self.assertIsNone(old.poll())
        self.assertEqual(self.setup_run(SHA2)[0], 0)
        self.assertIsNotNone(old.poll())
        self.assertIsNone(other.poll())
        self.assertEqual(use.read(record, wall=lambda: time.time() + 135, boot=lambda: use.boot_clock() + 135)[0],
                         use.FREE)   # even at the reporter's longest backoff plus a send interval
        self.assertEqual(use.read(record, wall=lambda: time.time() + 300, boot=lambda: use.boot_clock() + 300)[0],
                         use.UNKNOWN)   # a reporter that never returns
        use.Receiver(record).line('{"v":1,"state":"free","up":2}')
        self.assertEqual(json.loads(self.read(k.IN_USE))['stale'], use.STALE_S)

    def test_sigterm_or_sighup_kills_the_running_download_too(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig.name):
                self.write('/log/install-hang', '')
                p = subprocess.Popen([sys.executable, '-I', os.path.join(KIT, 'sbin', 'pc-agents'), 'setup',
                                      '--source', REPO, '--sha', SHA1], env={'PC_AGENTS_ROOT': self.root,
                                      'PATH': '/usr/bin:/bin'}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                hang = self.path('/log/hang.pid')
                try:
                    end = time.monotonic() + 60
                    while not os.path.exists(hang) and time.monotonic() < end and p.poll() is None:
                        time.sleep(0.05)
                    self.assertTrue(os.path.exists(hang), 'the fake download did not start')
                    time.sleep(0.2)
                    pid = int(self.read('/log/hang.pid'))
                    p.send_signal(sig)
                    self.assertEqual(p.wait(timeout=30), 128 + sig)
                    end = time.monotonic() + 10
                    while time.monotonic() < end and alive(pid):
                        time.sleep(0.05)
                    self.assertFalse(alive(pid), 'the download outlived pc-agents')
                finally:
                    if p.poll() is None:
                        p.kill()
                        p.wait()
                    if os.path.exists(hang):
                        try:
                            os.kill(int(self.read('/log/hang.pid')), signal.SIGKILL)
                        except (ProcessLookupError, ValueError):
                            pass
                        os.unlink(hang)


def alive(pid):
    """pid runs (a zombie, ended but not yet reaped, does not count)."""
    try:
        with open(f'/proc/{pid}/stat', encoding='ascii') as f:
            return f.read().rsplit(')', 1)[1].split()[0] != 'Z'
    except FileNotFoundError:
        return False


class StaleFirewall(Case):
    def test_tightened_allow_with_failed_install(self):
        self.machine({**CONFIG, 'allow': ['192.168.1.0/24']})
        self.ready()
        os.unlink(self.path('/log/systemctl'))
        self.machine({**CONFIG, 't3Version': '1.2.4'})
        self.write('/log/install-fail', '')
        self.assertEqual(self.setup_run()[0], 1)
        self.assertNotIn('192.168.1.0/24', self.read('/log/nft-loaded'))   # new table already loaded
        status, out = self.check()
        fails = [line for line in out.splitlines() if line.startswith('FAIL')]
        self.assertEqual(status, 1)                      # the old T3 still runs: only the restart wall fails,
        self.assertEqual([line.split()[1] for line in fails], ['restart'], out)   # the firewall agrees with the file

    def test_a_loaded_table_that_is_not_the_files_fails(self):
        self.ready()
        self.write('/log/nft-loaded', self.read('/log/nft-loaded').replace('10.0.0.0/8', '10.0.0.0/9'))
        os.unlink(self.path('/log/systemctl'))
        code, out = self.check('--enforce')
        self.assertEqual(code, 1, out)
        self.assertIn('FAIL  firewall', out)
        self.assertIn('stop t3code-agents.service', self.log())


UNIT = '/etc/systemd/system/t3code-agents.service'
# The unit fake_distro's CONFIG gives, as the kit wrote it before the `gpu` setting existed (#1024): with no setting
# (or "gpu": false) the unit stays byte for byte this one. Change it only when the unit itself is meant to change.
# #1047 changed it on purpose by EXIT_130 alone (exit 130: success, and restarted unless systemd stopped it): the unit without those lines is still the one before (OLD_UNIT_SHA).
# #1771 changed it on purpose by NO_DRIVES alone: /mnt is an empty tmpfs, no longer in InaccessiblePaths= (OLD_HIDDEN).
# #2132 changed it on purpose by fake_distro.OWN_NETNS alone: T3 in the agent's own network namespace (BEFORE_NETNS_SHA without it).
# The T3CODE_LAN fix changed it on purpose by fake_distro.HOST_BIND alone: T3 bound by name (BEFORE_HOST_BIND_SHA without it).
# #2856 changed it on purpose by fake_distro.OWN_SLICE alone (undone together with HOST_BIND).
# #2912 adds only these lines to the WSL service. Keep the earlier wall checks on the rest of the file.
DELEGATION = ('Delegate=memory\nDelegateSubgroup=heavy-agents\n'
              'ReadWritePaths=/sys/fs/cgroup/pcagents.slice/t3code-agents.service\n')
PRE_DELEGATION_SHA = 'b8e2cc18f644f7d2a68b474656a1915ff62f04ca96c90dea65da25722ed601ed'
DEFAULT_UNIT_SHA = '65d8cd1c12a498fd324911e2e70fe920732b0c6b3d877188f013bdd905ddb827'
BEFORE_HOST_BIND_SHA = '9b9bc0ecf46448a071c844d583067dfbcd61debe13a4f962b49015095bf3744e'
BEFORE_NETNS_SHA = '939a76f64472a4d4985c6ada223d047b2afdf1e5aa171fd340eb6b2fd3be1fd1'
OLD_UNIT_SHA = '11263b1dddb775e704fec1371ee56b99965581a35cfee361c3e02f8e8e98142a'
EXIT_130 = ("# 130: T3's own exit on SIGTERM (a stop), not a failure (#1047); restarted all the same when the SIGTERM "
            "was not\n# systemd's stop (an agent's kill or pkill in the unit): systemd never restarts after `systemctl "
            "stop`\nSuccessExitStatus=130\nRestartForceExitStatus=130\n")
NO_DRIVES = 'TemporaryFileSystem=/mnt:ro'
HIDDEN_WSL = 'InaccessiblePaths=-/run/WSL -/tmp/.X11-unix -/usr/lib/wsl -/run/tailscale'
OLD_HIDDEN = 'InaccessiblePaths=-/mnt -/run/WSL -/tmp/.X11-unix -/usr/lib/wsl -/run/tailscale'
GPU_LINES = ['InaccessiblePaths=-/run/WSL -/tmp/.X11-unix -/run/tailscale', 'TemporaryFileSystem=/usr/lib/wsl:ro',
             'BindReadOnlyPaths=-/usr/lib/wsl/lib -/usr/lib/wsl/drivers', 'BindPaths=-/dev/dxg',
             'DeviceAllow=/dev/dxg rw']


class Gpu(Case):
    """`gpu` in the machine file (#1024): off by default, the unit as before; on, /dev/dxg and WSL's GPU driver
    folders, read-only, and nothing else of /usr/lib/wsl; off again, the unit as before."""
    def unit_lines(self):
        return self.read(UNIT).splitlines()

    def test_default_unit_unchanged(self):
        c = k.config()
        self.assertIs(c['gpu'], False)
        self.assertEqual(k.sha(k.render(c)[UNIT][0]), DEFAULT_UNIT_SHA)
        previous = k.render(c)[UNIT][0].replace(DELEGATION, '', 1)
        self.assertEqual(k.sha(previous), PRE_DELEGATION_SHA)
        self.assertEqual(k.sha(before_host_bind(previous)), BEFORE_HOST_BIND_SHA)
        before = before_netns(previous)
        self.assertEqual(k.sha(before), BEFORE_NETNS_SHA)
        older = before.replace(f'{NO_DRIVES}\n{HIDDEN_WSL}\n', OLD_HIDDEN + '\n', 1)
        self.assertEqual(k.sha(older.replace(EXIT_130, '', 1)), OLD_UNIT_SHA)
        self.assertIn(HIDDEN_WSL, k.sandbox(c))
        for line in GPU_LINES:
            self.assertNotIn(line, k.sandbox(c))
        self.machine({**CONFIG, 'gpu': False})
        self.assertEqual(k.render(k.config()), k.render(c))   # "gpu": false is no setting, every file the same

    def test_on_then_run_again_then_off_again(self):
        self.ready()
        default = self.read(UNIT)
        os.unlink(self.path('/log/systemctl'))
        self.machine({**CONFIG, 'gpu': True})
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        lines = self.unit_lines()
        for line in (NO_DRIVES, *GPU_LINES):
            self.assertIn(line, lines)
        self.assertNotIn(HIDDEN_WSL, lines)
        # only those lines changed: the rest of the unit (every other wall) is as it was
        self.assertEqual([x for x in lines if x not in GPU_LINES], [x for x in default.splitlines() if x != HIDDEN_WSL])
        self.assertIn('restart t3code-agents.service', self.log())   # T3 runs under the new unit
        self.assertFalse(os.path.lexists(self.path(k.PENDING)))
        self.assertIn('PASS  gpu  GPU access is on', self.check()[1])
        # again with the setting unchanged: nothing changes, no restart
        before = self.snapshot()
        os.unlink(self.path('/log/systemctl'))
        self.assertEqual(self.setup_run()[0], 0)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse([line for line in self.log() if line.startswith('restart')])
        # off again: the unit is the default one again, byte for byte, and T3 restarts under it
        self.machine({**CONFIG, 'gpu': False})
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read(UNIT), default)
        self.assertEqual(k.sha(default), DEFAULT_UNIT_SHA)
        self.assertIn('restart t3code-agents.service', self.log())
        self.assertIn('PASS  gpu  GPU access is off', self.check()[1])

    def test_older_setups_unit_stays_as_it_is(self):
        """A distro an older kit set up (no setting): its unit is the default one; writing "gpu": false into the
        machine file, or a setup run of this kit, changes nothing and restarts nothing."""
        self.ready()
        self.assertEqual(k.sha(self.read(UNIT)), DEFAULT_UNIT_SHA)
        before = self.same_files(skip=('/etc/fork-kit/machine.json',))
        for section in (CONFIG, {**CONFIG, 'gpu': False}):
            with self.subTest(section=section):
                self.machine(section)
                os.unlink(self.path('/log/systemctl'))
                self.assertEqual(self.setup_run()[0], 0)
                self.assertEqual(self.same_files(skip=('/etc/fork-kit/machine.json',)), before)
                self.assertFalse([line for line in self.log() if line.startswith('restart')])
        self.assertEqual(self.check()[0], 0)

    def test_not_a_boolean_is_refused(self):
        for bad in ('true', 1, None, {'enabled': True}):
            with self.subTest(gpu=bad):
                self.machine({**CONFIG, 'gpu': bad})
                code, out = self.setup_run()
                self.assertEqual(code, 2, out)
                self.assertIn('pc-agents.gpu: must be bool', out)

    def test_as_agent_gets_the_same_walls(self):
        self.machine({**CONFIG, 'gpu': True})
        self.ready()
        self.assertEqual(self.call(cli.main, ['as-agent', '--', 'true'])[0], 0)
        argv = self.log('systemd-run')
        for line in GPU_LINES:
            self.assertIn('--property=' + line, argv)
        self.assertNotIn('--property=' + HIDDEN_WSL, argv)


class ManagedSettings(Case):
    """An update from a kit whose unit hid /mnt with InaccessiblePaths= (#1771): the T3 that still runs under it fails
    the new wall, and setup must restart it, not take it down."""
    def old_kit(self):
        self.ready()
        self.write(UNIT, self.read(UNIT).replace(f'{NO_DRIVES}\n{HIDDEN_WSL}\n', OLD_HIDDEN + '\n'))
        text = self.read(UNIT)
        self.assertIn(OLD_HIDDEN, text)
        self.write(k.RECORD, ''.join(f'{k.sha(text) if p == UNIT else h}\t{p}\n'
                                     for p, hs in sorted(k.record().items()) for h in sorted(hs)))
        pid = self.read('/log/units/t3code-agents.service.pid').strip()
        mnt = f'/proc/{pid}/root/mnt'
        self.write(mnt + '/', '')
        os.chmod(self.path(mnt), 0)
        self.addCleanup(os.chmod, self.path(mnt), 0o755)
        os.unlink(self.path('/log/systemctl'))
        return pid

    def test_update_restarts_t3_and_never_takes_it_down(self):
        pid = self.old_kit()
        code, out = self.setup_run(SHA2)
        self.assertEqual(code, 0, out)
        self.assertNotIn('FAIL', out)
        self.assertFalse([x for x in self.log()
                          if x.startswith(('disable', 'stop')) and x != 'stop pc-agents-network.service'])
        self.assertEqual([x for x in self.log() if x.startswith('restart')], ['restart t3code-agents.service'])
        self.assertNotEqual(self.read('/log/units/t3code-agents.service.pid').strip(), pid)
        self.assertIn(NO_DRIVES, self.read(UNIT).splitlines())
        self.assertEqual(self.check('--enforce')[0], 0)

    def test_unreadable_settings_are_refused_before_anything_changes(self):
        pid = self.old_kit()
        folder = '/etc/claude-code/managed-settings.d'
        seen = f'/proc/{pid}/root{folder}'   # as the running T3 sees it
        self.write(seen + '/guards.json', '{}')
        os.chmod(self.path(seen), 0)
        self.addCleanup(os.chmod, self.path(seen), 0o755)
        before = self.snapshot()
        code, out = self.setup_run(SHA2)
        self.assertEqual(code, 1, out)
        self.assertIn('refused, nothing changed', out)
        self.assertIn(f'agent cannot read {folder}', out)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse([x for x in self.log() if x.startswith(('disable', 'stop', 'restart'))])
        self.assertEqual(self.read('/log/units/t3code-agents.service.pid').strip(), pid)   # T3 runs on


class AsAgent(Case):
    def test_runs_as_the_agent_under_the_units_walls(self):
        self.ready()
        tool = 'pc-agents-test-tool-only-in-the-agents-path'   # like claude in ~/.local/bin: not on root's PATH
        code, out = self.call(cli.main, ['as-agent', '--', tool, 'login'])
        self.assertEqual(code, 0, out)
        argv = self.log('systemd-run')
        self.assertEqual(argv[-5:], ['--', '/usr/bin/env', '--', tool, 'login'])   # env looks it up in PATH below
        self.assertTrue([a for a in argv if re.fullmatch(r'--unit=pc-agents-as-agent-\d+', a)], argv)
        for arg in ('--pty', '--uid=agent', '--gid=agent', '--setenv=HOME=/home/agent', '--setenv=SHELL=/bin/bash',
                    '--setenv=PATH=/home/agent/.local/bin:/usr/local/bin:/usr/bin:/bin',
                    '--property=TemporaryFileSystem=/mnt:ro',
                    '--property=InaccessiblePaths=-/run/WSL -/tmp/.X11-unix -/usr/lib/wsl -/run/tailscale'):
            self.assertIn(arg, argv)
        for line in k.sandbox(k.config()):
            self.assertIn('--property=' + line, argv)

    def test_refused_when_a_wall_does_not_hold(self):
        self.ready()
        self.write('/var/lib/systemd/linger/agent', '')
        code, out = self.call(cli.main, ['as-agent', '--', 'claude'])
        self.assertEqual(code, 1, out)
        self.assertIn('not running anything as the agent', out)
        self.assertEqual(self.log('systemd-run'), [])

    def test_pair_before_its_t3_is_installed_says_so(self):
        """An upgrade stopped half-way (the new t3Version written, its download failed): no env error, the cause."""
        self.ready()
        self.machine({**CONFIG, 't3Version': '1.2.4'})
        self.write('/log/install-fail', '')
        self.assertEqual(self.setup_run()[0], 1)
        for stopped in (False, True):   # the old T3 still runs, or the 2-minute check stopped it (a restart is due)
            if stopped:
                k.run(['/usr/bin/systemctl', 'stop', k.UNIT])
            code, out = self.call(cli.main, ['pair'])
            self.assertEqual(code, 1, out)
            self.assertIn('T3 1.2.4 is not installed yet: run pc-agents setup again (README step 3)', out)
            self.assertEqual(self.log('systemd-run'), [])

    def test_pair_and_as_agent_are_for_root_only(self):
        for argv in (['pair'], ['pair', '--ttl', '1m'], ['as-agent', '--', 'claude']):
            with mock.patch.object(k, 'ROOT', ''), mock.patch.object(os, 'geteuid', lambda: 1100), \
                    mock.patch.object(k, 'config', mock.Mock(side_effect=AssertionError('read the machine file'))):
                code, out = self.call(cli.main, argv)
            self.assertEqual(code, 2, out)
            self.assertIn('run this as root', out)
        self.assertEqual(self.log('systemd-run'), [])

    def test_pair_runs_the_installed_t3_pair_as_the_agent(self):
        self.ready()
        self.machine({**CONFIG, 't3Version': '1.2.4'})
        self.assertEqual(self.setup_run()[0], 0)   # 1.2.3's folder stays: a glob over versions would find two
        for args in ([], ['--ttl', '15m']):
            code, out = self.call(cli.main, ['pair'] + args)
            self.assertEqual(code, 0, out)
            argv = self.log('systemd-run')
            self.assertEqual(argv[argv.index('--'):], ['--', '/usr/bin/env', '--',
                                                       '/opt/pc-agents/t3/runtime/versions/1.2.4/t3', 'pair'] + args)
            self.assertIn('--uid=agent', argv)
            self.assertIn('--setenv=T3CODE_HOME=/home/agent/.t3', argv)   # the unit's T3 home: its running server
        self.write('/var/lib/systemd/linger/agent', '')
        os.unlink(self.path('/log/systemd-run'))
        code, out = self.call(cli.main, ['pair'])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.log('systemd-run'), [])


class Refused(Case):
    def refused(self, why, source=REPO):
        lock = ('/run', os.path.dirname(k.LOCK), k.LOCK)   # the lock setup holds: a tmpfs file, gone at boot
        before = {p: v for p, v in self.snapshot().items() if p not in lock}
        code, out = self.call(cli.main, ['setup', '--source', source, '--sha', SHA1])
        self.assertEqual(code, 1, out)
        self.assertIn('refused, nothing changed', out)
        self.assertIn(why, out)
        self.assertEqual({p: v for p, v in self.snapshot().items() if p not in lock}, before)
        self.assertEqual(self.log(), [])

    def test_a_source_without_a_code_file(self):   # refused before any write, not half-way through the copy
        with tempfile.TemporaryDirectory() as top:
            for src in list(k.CODE)[:-1]:
                os.makedirs(os.path.dirname(os.path.join(top, src)), exist_ok=True)
                shutil.copyfile(os.path.join(REPO, src), os.path.join(top, src))
            self.assertEqual(cli.missing_sources(top), [list(k.CODE)[-1]])
            self.refused(f'{list(k.CODE)[-1]} is missing', source=top)
        self.assertEqual(cli.missing_sources(REPO), [])

    def test_a_distro_with_its_own_user(self):
        with open(self.path('/etc/passwd'), 'a') as f:
            f.write('someone:x:1000:1000::/home/someone:/bin/bash\n')
        self.refused('already has login users (someone)')
        self.refused('userdel -r')

    def test_folders_that_are_not_roots_alone(self):
        for d in ('/opt/pc-agents', '/etc/systemd/system'):
            os.makedirs(self.path(d), exist_ok=True)
            os.chmod(self.path(d), 0o775)
            self.refused(f'{d} is not owned by uid')
            os.chmod(self.path(d), 0o755)

    def test_a_wsl_conf_of_its_own(self):
        self.write('/etc/wsl.conf', '[boot]\nsystemd=true\n[user]\ndefault=someone\n')
        self.refused('/etc/wsl.conf was not written by this kit')

    def test_a_policy_of_its_own(self):
        self.write('/etc/t3code/policy.json', '{"schemaVersion": 1}\n')
        self.refused('/etc/t3code/policy.json was not written by this kit')

    def test_an_agent_that_is_not_the_kits(self):
        with open(self.path('/etc/passwd'), 'a') as f:
            f.write('agent:x:1200:1200::/home/agent:/bin/bash\n')
        self.refused('user agent has uid 1200, not 1100')

    def test_an_agent_with_sudo(self):
        self.ready()
        self.write('/etc/group', self.read('/etc/group').replace('sudo:x:27:', 'sudo:x:27:agent'))
        os.unlink(self.path('/log/systemctl'))
        self.refused('user agent is in other groups (sudo)')

    def test_an_unmasked_ssh(self):
        self.write('/etc/systemd/system/ssh.service', '[Service]\nExecStart=/usr/sbin/sshd\n')
        self.refused('ssh.service exists and is not a mask')

    def test_a_file_edited_after_setup(self):
        self.ready()
        with open(self.path('/etc/systemd/system/t3code-agents.service'), 'a') as f:
            f.write('[Service]\nUser=root\n')
        os.unlink(self.path('/log/systemctl'))
        self.refused('t3code-agents.service was not written by this kit, or was edited since')

    def test_the_examples_are_valid_and_the_same(self):
        with open(os.path.join(REPO, 'fork-kit', 'common', 'machine.example.json'), encoding='utf-8') as f:
            example = json.load(f)['pc-agents']
        with open(os.path.join(KIT, 'README.md'), encoding='utf-8') as f:
            readme = re.search(r'```json\n(\{\n  "version".*?)\n```', f.read(), re.S).group(1)
        self.assertEqual(json.loads(readme)['pc-agents'], example)
        self.machine(example)
        self.assertEqual(k.config()['agentUid'], 1100)
        self.assertEqual(k.config()['lockedSettings'], {})   # fork-only settings would stop an upstream t3Version

    def test_bad_config(self):
        for change, why in (({'lockedSettings': {'linkedEnvironmentsEnabled': False}}, 'set by the kit itself'),
                            ({'lockedSettings': {'agentSlots.maxPerMachine.x': {'y': 2}}}, 'one field per dotted path'),
                            ({'nameservers': ['192.168.1.1']}, 'only public addresses'),
                            ({'t3Version': 'latest'}, 'an exact version'),
                            ({'t3Version': '0.1.6'}, '0.1.7 or newer'),   # no managed policy: no locks at all
                            ({'t3Version': '0.0.30-fork.1'}, '0.1.7 or newer'),
                            # built before 0.1.7 had the managed policy: a pre-release is older than its release
                            ({'t3Version': '0.1.7-nightly.20261031.3991'}, '0.1.7 or newer'),
                            ({'t3Version': '0.1.7-nightly.20261031.3991.fork.1'}, '0.1.7 or newer'),   # the fork's
                            ({'t3Version': '0.1.7-fork.1.rc.1'}, '0.1.7 or newer'),
                            ({'maxRuntimeMode': 'root'}, 'one of')):
            self.machine({**CONFIG, **change})
            code, out = self.setup_run()
            self.assertEqual(code, 2, out)
            self.assertIn(why, out)
        self.assertFalse(os.path.lexists(self.path('/etc/t3code/policy.json')))


    def test_versions_from_0_1_7_on_are_accepted(self):
        """Compared as numbers, the release itself included: a string compare would refuse 0.1.10 (#296). The fork's
        stable build of a release (`v<upstream>-fork.<n>`, fork-release.yml) is that release (#321)."""
        for v in ('0.1.7', '0.1.7-fork.1', '0.1.7-fork.12', '0.1.8-rc.1', '0.1.10',
                  '0.1.10-nightly.20261114.4682.fork.1', '0.2.0', '1.0.0'):
            self.machine({**CONFIG, 't3Version': v})
            self.assertEqual(k.config()['t3Version'], v)


class Readme(unittest.TestCase):
    def test_owner_steps_run_as_written_in_powershell(self):
        """Every kit command of the owner steps is a whole PowerShell line: `pc-agents ...` alone is not found there."""
        with open(os.path.join(KIT, 'README.md'), encoding='utf-8') as f:
            readme = f.read()
        steps = readme[readme.index('## Owner steps'):readme.index('## Tailscale tag')]
        spans = re.findall(r'`([^`]*pc-agents (?:pair|as-agent)\b[^`]*)`', steps)
        self.assertGreaterEqual(len(spans), 5, spans)
        for span in spans:
            self.assertRegex(span, r'^wsl -d <distro> -u root (--|-e) /opt/pc-agents/current/sbin/pc-agents ')
        self.assertIn('pc-agents pair --ttl 15m`', steps)
        for key in ('user.name', 'user.email'):   # the agent's git identity: placeholders the owner fills in
            line = next(s for s in spans if f'git config --global {key} ' in s)
            self.assertRegex(line, rf"git config --global {key} '<[^>]+>'$")
            # -e: wsl runs it without root's shell, so a name with an apostrophe (O'Brien) reaches git as typed
            self.assertTrue(line.startswith('wsl -d <distro> -u root -e '), line)


class Reporter(Case):
    """The caretaker reporter (caretakerReport): a kit unit that sends as root with a key only root reads, to the
    caretaker's host alone, reading through a process of the agent's uid with a group of its own."""
    REPORT = {'name': 'box-wsl', 'host': '100.70.0.5', 'port': 2222, 'user': 'keeper',
              'hostKey': 'ssh-ed25519 ' + 'A' * 68, 'globs': ['~/.t3/worktrees/*/*', '~/projects/*'],
              'pinNames': ['/opt/pc-agents/[0-9a-f]*']}
    KEY = '/etc/pc-agents/report/key'

    def setUp(self):
        super().setUp()
        self.machine({**CONFIG, 'caretakerReport': self.REPORT})

    def test_set_up_walled_and_let_through_to_the_caretaker_alone(self):
        self.ready()
        self.assertEqual(self.log('groupadd'), ['--gid 1199 pc-agents-report'])
        self.assertIn('pc-agents-report:x:1199:', self.read('/etc/group').splitlines())
        self.assertEqual(stat.S_IMODE(os.stat(self.path(self.KEY)).st_mode), 0o600)
        unit = self.read('/etc/systemd/system/pc-agents-report.service')
        self.assertNotRegex(unit, r'(?m)^(User|Group)=')   # root's: the agent gets no core dump of the key holder
        for line in ('CapabilityBoundingSet=CAP_SETUID CAP_SETGID\n', 'NoNewPrivileges=yes', 'IPAddressDeny=any',
                     'IPAddressAllow=100.70.0.5/32', 'BindReadOnlyPaths=/home/agent', 'ProtectHome=tmpfs',
                     'ExecStart=/usr/bin/python3 -I -B /opt/pc-agents/current/caretaker/bin/caretaker report '
                     '--gather-as agent:pc-agents-report --ssh "/usr/bin/ssh -F none -p 2222 -i /etc/pc-agents/report/key -o IdentitiesOnly=yes -o '
                     'UserKnownHostsFile=/etc/pc-agents/report/known_hosts',
                     'keeper@100.70.0.5" ~/.t3/worktrees/*/* ~/projects/* --pin-names /opt/pc-agents/[0-9a-f]*'):
            self.assertIn(line, unit)
        self.assertEqual(self.read('/etc/pc-agents/report/known_hosts'), '[100.70.0.5]:2222 ssh-ed25519 ' + 'A' * 68 + '\n')
        self.assertNotIn('skgid', self.read('/etc/pc-agents/firewall.nft'))   # no hole for the agent's uid
        self.assertIn('enable --now t3code-agents.service pc-agents-walls.timer pc-agents-update.timer '
                      'pc-agents-report.timer', self.log())
        for src, (dst, _) in k.CODE.items():
            if src.startswith('fork-kit/caretaker/'):
                self.assertTrue(os.path.isfile(self.path(f'/opt/pc-agents/{SHA1}/{dst}')), dst)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn('PASS  report', out)
        before = self.snapshot()
        self.assertEqual(self.setup_run()[0], 0)
        self.assertEqual(self.snapshot(), before)   # nothing changes, the key the least: it is pinned there
        self.assertEqual(len(self.log('ssh-keygen')), 1)

    def test_every_caretaker_module_is_in_the_release_folder(self):
        lib = os.path.join(REPO, 'fork-kit', 'caretaker', 'lib', 'caretaker')
        self.assertEqual(sorted(f'fork-kit/caretaker/lib/caretaker/{n}' for n in os.listdir(lib) if n.endswith('.py')),
                         sorted(src for src in k.CODE if src.startswith('fork-kit/caretaker/lib/')))

    def test_a_key_others_read_or_a_group_with_members_fails_the_wall(self):
        self.ready()
        os.chmod(self.path(self.KEY), 0o644)
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('FAIL  report', out)
        os.chmod(self.path(self.KEY), 0o640)   # an older kit's: the group read it
        code, out = self.check()
        self.assertIn('FAIL  report', out)
        os.chmod(self.path(self.KEY), 0o600)
        self.write('/etc/group', self.read('/etc/group').replace('pc-agents-report:x:1199:', 'pc-agents-report:x:1199:agent'))
        code, out = self.check()
        self.assertIn('FAIL  report', out)
        self.assertIn('FAIL  agent', out)

    def test_an_older_kit_s_group_key_is_replaced_and_reporter_changes_keep_t3_running(self):
        self.ready()
        os.chmod(self.path(self.KEY), 0o640)   # as the kit before root sent the reports left it: maybe out
        os.unlink(self.path('/log/systemctl'))
        self.machine({**CONFIG, 'caretakerReport': {**self.REPORT, 'globs': ['~/projects/*'], 'from': ['100.70.0.9']}})
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.log('ssh-keygen')), 2)   # a new key, not the old one with a new mode
        self.assertIn('replace its pin', out)
        self.assertIn('restrict,from="100.70.0.9" ssh-ed25519 ', out)
        self.assertEqual(stat.S_IMODE(os.stat(self.path(self.KEY)).st_mode), 0o600)
        self.assertEqual(self.setup_run()[0], 0)
        self.assertEqual(len(self.log('ssh-keygen')), 2)   # replaced once
        self.assertIn('caretaker report --gather-as agent:pc-agents-report', self.read(
            '/etc/systemd/system/pc-agents-report.service'))
        self.assertNotIn('restart t3code-agents.service', self.log())
        self.assertEqual(self.check()[0], 0)

    def test_stopped_while_making_the_key_then_run_again(self):
        self.write(self.KEY + '.new', 'half a key')
        self.write(self.KEY + '.pub', 'ssh-ed25519 AAAAold caretaker-report:box-wsl\n')   # renamed in, key not yet
        self.ready()
        self.assertEqual(self.read(self.KEY), 'PRIVATE KEY (test)\n')
        self.assertFalse(os.path.lexists(self.path(self.KEY + '.new')))
        self.assertIn('AAAAtest', self.read(self.KEY + '.pub'))

    def test_turned_off_stops_and_removes_it(self):
        self.ready()
        self.machine(CONFIG)
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertIn('disable --now pc-agents-report.timer', self.log())
        for p in ('/etc/systemd/system/pc-agents-report.service', '/etc/systemd/system/pc-agents-report.timer',
                  '/etc/pc-agents/report/known_hosts'):
            self.assertFalse(os.path.lexists(self.path(p)), p)
            self.assertNotIn(p, k.record())
        self.assertNotIn('skgid', self.read('/etc/pc-agents/firewall.nft'))
        self.assertEqual(self.check()[0], 0)

    def test_a_gid_or_group_not_its_own_is_refused_before_anything_changes(self):
        self.write('/etc/group', self.read('/etc/group') + 'other:x:1199:\n')
        code, out = self.setup_run()
        self.assertEqual(code, 1, out)
        self.assertIn('refused, nothing changed', out)
        self.assertIn("gid 1199 (caretakerReport.gid) is group other's", out)
        self.assertEqual(self.log('groupadd'), [])

    def test_a_machine_file_it_cannot_trust_is_refused(self):
        for bad, words in (({'gid': 1100}, 'not the agent\'s own'), ({'host': 'fd7a::1'}, 'an IPv4 address'),
                           ({'globs': ['~/x"; rm -rf /']}, 'path glob'), ({'globs': ['~/%h']}, 'path glob'),
                           ({'hostKey': 'ssh-ed25519 short'}, 'host key'), ({'extra': 1}, 'unknown key'),
                           ({'from': ['1.2.3.4",x']}, 'IP networks')):
            with self.subTest(bad=bad):
                self.machine({**CONFIG, 'caretakerReport': {**self.REPORT, **bad}})
                code, out = self.setup_run()
                self.assertEqual(code, 2, out)
                self.assertIn(words, out)


class Cleanup(Case):
    """checkoutCleanup: checkout-cleanup as a kit system service that events start, as the agent under T3's walls (the
    agent's own user manager is masked). No timer: an earlier kit's daily one is removed."""

    def test_on_walled_as_the_agent_then_again_then_off(self):
        service, timer = (f'/etc/systemd/system/{u}' for u in k.CLEANUP_UNITS)
        self.ready()
        os.unlink(self.path('/log/systemctl'))
        self.machine({**CONFIG, 'checkoutCleanup': True})
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        unit = self.read(service)
        for line in ('User=agent', 'Group=agent', 'Requisite=t3code-agents.service', 
                     'StopPropagatedFrom=t3code-agents.service',
                     'ExecStart=/usr/bin/python3 -I -B /opt/pc-agents/current/checkout-cleanup/bin/checkout-cleanup '
                     'run --config /home/agent/.config/fork-kit/checkout-cleanup.json', *k.sandbox(k.config())):
            self.assertIn(line + '\n', unit)
        self.assertFalse(os.path.lexists(self.path(timer)))
        self.assertIn('enable --now t3code-agents.service pc-agents-walls.timer pc-agents-update.timer', self.log())
        self.assertFalse([line for line in self.log() if line.startswith('restart')])   # T3 does not run with them
        code, out = self.check()
        self.assertEqual(code, 0, out)
        # no settings yet: the release's copy refuses, exit 2 (the unit fails), and deletes nothing
        done = subprocess.run([sys.executable, '-I', '-B', self.path(f'/opt/pc-agents/{SHA1}/checkout-cleanup/bin/'
                                                                       'checkout-cleanup'),
                               'run', '--config', self.path('/home/agent/.config/fork-kit/checkout-cleanup.json')],
                              capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (2, ''), done.stderr)
        self.assertIn('checkout-cleanup.json', done.stderr)
        before = self.snapshot()
        self.assertEqual(self.setup_run()[0], 0)
        self.assertEqual(self.snapshot(), before)
        self.write(service, unit.replace('User=agent', 'User=root'))
        self.assertIn('FAIL  file:pc-agents-checkout-cleanup.service', self.check()[1])
        self.write(service, unit)
        # An earlier kit's daily timer (in the record) goes; the service stays for the events.
        old = '[Timer]\nOnCalendar=*-*-* 04:30\n'
        self.write(timer, old)
        with open(self.path(k.RECORD), 'a', encoding='utf-8') as f:
            f.write(f'{k.sha(old)}\t{timer}\n')
        self.assertEqual(self.setup_run()[0], 0)
        self.assertFalse(os.path.lexists(self.path(timer)))
        self.assertTrue(os.path.isfile(self.path(service)))
        self.assertIn('disable --now pc-agents-checkout-cleanup.timer', self.log())
        self.machine(CONFIG)
        code, out = self.setup_run()
        self.assertEqual(code, 0, out)
        self.assertIn('disable --now pc-agents-checkout-cleanup.timer', self.log())
        for p in (service, timer):
            self.assertFalse(os.path.lexists(self.path(p)), p)
            self.assertNotIn(p, k.record())
        self.assertEqual(self.check()[0], 0)


# Whether a release holds every CODE source: .github/scripts/fork-ci-release.test.py, for every kit (one place).


if __name__ == '__main__':
    unittest.main()
