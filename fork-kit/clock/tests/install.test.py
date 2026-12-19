"""clock-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the current user as
root, a fake systemctl): the chrony file it renders, each role, switching roles, running again. What every kit's
installer does (copy, switch, links, record, self-check, stops half-way, uninstall) and the shared bootstrap are
tested once for every kit in fork-kit/common/tests/kit_install.test.py. No root, no systemd, no network.

  python3 -I -B fork-kit/clock/tests/install.test.py
"""
import json, os, sys, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(os.path.dirname(KIT), 'common', 'tests'), os.path.join(KIT, 'lib')]
import install_fixture as fx  # noqa: E402
from clock import chrony  # noqa: E402

CHRONY_CONF = ('# Welcome to the chrony configuration file.\nconfdir /etc/chrony/conf.d\n'
               'pool ntp.ubuntu.com        iburst maxsources 4\nsourcedir /run/chrony-dhcp\n'
               'sourcedir /etc/chrony/sources.d\nkeyfile /etc/chrony/chrony.keys\nrtcsync\nmakestep 1 3\n')


class Chrony(unittest.TestCase):
    def test_the_owner_file_and_chrony_conf_round_trip(self):
        text = chrony.render()
        self.assertTrue(text.startswith(chrony.HEADER))
        self.assertIn('\nrefclock PHC /dev/ptp_hyperv poll 3 dpoll -2 offset 0 stratum 2\n', text)
        self.assertIn('\nmakestep 1.0 -1\n', text)
        self.assertNotRegex(text, r'(?m)^(pool|server|peer|sourcedir) ')      # the host is the only source
        off = chrony.disable_sources(CHRONY_CONF)
        self.assertNotRegex(off, r'(?m)^(pool|server|sourcedir|makestep)\b')
        self.assertIn('\nconfdir /etc/chrony/conf.d\n', off)
        self.assertEqual(chrony.disable_sources(off), off)                   # again: unchanged
        self.assertEqual(chrony.restore(off), CHRONY_CONF)
        self.assertTrue(chrony.includes_conf_dir(CHRONY_CONF))


class Systemctl:
    """A fake systemctl that keeps which units are masked, enabled and running."""

    def __init__(self):
        self.masked, self.enabled, self.active, self.log = set(), set(), {'systemd-timesyncd.service'}, []

    def __call__(self, *argv):
        self.log.append(' '.join(argv))
        if argv[0] != 'systemctl':
            return 0, ''
        verb, units = argv[1], [a for a in argv[2:] if not a.startswith('--')]
        for u in units:
            if verb == 'mask':
                self.masked.add(u)
            elif verb == 'unmask':
                self.masked.discard(u)
            elif verb in ('disable',):
                self.enabled.discard(u)
                self.active.discard(u)
            elif verb in ('enable', 'start', 'restart', 'preset'):
                if u in self.masked:
                    return 1, f'Unit {u} is masked.'
                self.enabled.add(u)
                if verb != 'preset' and (verb != 'enable' or '--now' in argv):
                    self.active.add(u)
            elif verb == 'is-enabled':
                return (1, 'masked') if u in self.masked else ((0, 'enabled') if u in self.enabled else (1, 'disabled'))
            elif verb == 'is-active':
                return (0, 'active') if u in self.active else (3, 'inactive')
        return 0, ''


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 'clock-install')

    def setUp(self):
        super().setUp()
        self.sys = self.m.cmd = Systemctl()
        for path, text in (('/etc/chrony/chrony.conf', CHRONY_CONF), ('/usr/sbin/chronyd', ''),
                           ('/dev/ptp_hyperv', '')):
            os.makedirs(os.path.dirname(self.path(path)), exist_ok=True)
            with open(self.path(path), 'w') as f:
                f.write(text)
        os.makedirs(self.path('/etc/chrony/conf.d'))

    def role(self, role):
        import machine_file
        machine = self.path(machine_file.default_path())
        os.makedirs(os.path.dirname(machine), exist_ok=True)
        with open(machine, 'w') as f:
            json.dump({'version': 1, 'clock': {'role': role}}, f)
        os.chmod(machine, 0o644)

    def read(self, path):
        with open(self.path(path)) as f:
            return f.read()

    def test_owner_then_again_then_follower_then_system(self):
        self.role('owner')
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read(chrony.CONF), chrony.render())
        self.assertEqual(self.read(chrony.MAIN), chrony.disable_sources(CHRONY_CONF))
        self.assertEqual(self.sys.masked, {'systemd-timesyncd.service'})
        self.assertEqual(self.sys.active, {'chrony.service', 'fork-clock-check.timer'})
        self.assertIn('ExecStart=/usr/bin/python3 -I -B /usr/local/libexec/fork-clock/current/bin/clock-check check\n',
                      self.read('/etc/systemd/system/fork-clock-check.service'))
        self.assertIn('Persistent=true\n', self.read('/etc/systemd/system/fork-clock-check.timer'))
        self.assertEqual(self.run_main('self-check')[0], 0)

        self.sys.log.clear()
        code, out, err = self.install()                     # again: nothing changes, nothing restarts
        self.assertEqual(code, 0, err)
        self.assertFalse([c for c in self.sys.log if c.split()[1:2] in (['restart'], ['mask'], ['unmask'])],
                         self.sys.log)
        for word in ('wrote', 'masked', 'restarted'):
            self.assertNotIn(word, out)

        self.role('follower')
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.exists(self.path(chrony.CONF)))
        self.assertEqual(self.read(chrony.MAIN), CHRONY_CONF)
        self.assertEqual(self.sys.masked, {'systemd-timesyncd.service', 'chrony.service'})
        self.assertEqual(self.sys.active, {'fork-clock-check.timer'})

        self.role('system')                                 # what the kit masked is given back, nothing else
        self.sys.masked.add('ntp.service')
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.sys.masked, {'ntp.service'})
        self.assertIn('systemd-timesyncd.service', self.sys.active)

    def test_owner_without_the_host_clock_device_is_refused_and_nothing_changes(self):
        os.unlink(self.path('/dev/ptp_hyperv'))
        self.role('owner')
        code, out, err = self.install()
        self.assertEqual(code, 1)
        self.assertIn('/dev/ptp_hyperv', err)
        self.assertEqual(self.sys.log, [])
        self.assertFalse(os.path.exists(self.path('/usr/local/libexec/fork-clock')))

    def test_every_stop_half_way_then_run_again(self):
        self.role('owner')
        for step in self.m.STEPS:
            with self.subTest(step=step):
                code, _, _ = self.install(stop_after=step)
                self.assertEqual(code, f'stopped after {step} (test)')
                self.role('follower' if step == 'role' else 'owner')
                code, _, err = self.install()
                self.assertEqual(code, 0, err)
                self.assertEqual(self.run_main('self-check')[0], 0)


if __name__ == '__main__':
    unittest.main()
