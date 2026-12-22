"""fork-services-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the current
user as root): uninstall waits for the service units. What every kit's installer does (copy, switch, links, record,
self-check, stops half-way, uninstall) and the shared bootstrap are tested once for every kit in
fork-kit/common/tests/kit_install.test.py. No root, no systemd, no network.

  python3 -I -B fork-kit/services/tests/install.test.py
"""
import os, sys, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(os.path.dirname(KIT), 'common', 'tests'), os.path.join(KIT, 'lib'),
                os.path.join(os.path.dirname(KIT), 'common')]
import install_fixture as fx  # noqa: E402
from services import units  # noqa: E402

UNIT = '/etc/systemd/system/fork-svc.demo.web.service'


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 'fork-services-install')

    def test_uninstall_is_refused_while_a_unit_runs_the_kits_hook_and_leaves_others_units_alone(self):
        self.assertEqual(self.install()[0], 0)
        os.makedirs(self.path('/etc/systemd/system'))
        with open(self.path(UNIT), 'w') as f:
            f.write(units.HEADER + ' from /etc/fork-kit/services/demo.json.\n[Service]\n')
        with open(self.path('/etc/systemd/system/fork-svc.demo.own.service'), 'w') as f:
            f.write('[Service]\nExecStart=/bin/true\n')
        code, out, err = self.run_main('uninstall')
        self.assertEqual(code, 1)
        self.assertIn(UNIT, err)
        self.assertNotIn('fork-svc.demo.own.service', err)
        self.assertTrue(os.path.islink(self.path('/usr/local/bin/fork-services')))
        os.unlink(self.path(UNIT))
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertFalse(os.path.lexists(self.path('/usr/local/libexec/fork-services')))
        self.assertTrue(os.path.exists(self.path('/etc/systemd/system/fork-svc.demo.own.service')))


if __name__ == '__main__':
    unittest.main()
