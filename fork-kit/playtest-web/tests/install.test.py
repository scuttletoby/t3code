"""playtest-web-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the current
user as root). What every kit's installer does (copy, switch, links, record, self-check, stops half-way, uninstall)
and the shared bootstrap are tested once for every kit in fork-kit/common/tests/kit_install.test.py. No root, no
systemd, no network.

  python3 -I -B fork-kit/playtest-web/tests/install.test.py
"""
import os, sys, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import install_fixture as fx  # noqa: E402

PROJECT = '/etc/fork-kit/playtest-web/demo.json'


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 'playtest-web-install')

    def test_install_links_the_command_and_writes_no_project_file(self):
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.islink(self.path('/usr/local/bin/playtest-web')))
        version = self.version()
        for name in ('bin/playtest-web', 'lib/playtestweb/steps.py', 'common/machine_file.py', 'project.example.json'):
            self.assertTrue(os.path.isfile(os.path.join(version, name)), name)
        self.assertFalse(os.path.exists(self.path('/etc/fork-kit/playtest-web')))
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_uninstall_leaves_the_owners_project_files(self):
        self.assertEqual(self.install()[0], 0)
        os.makedirs(self.path(os.path.dirname(PROJECT)))
        with open(self.path(PROJECT), 'w') as f:
            f.write('{"version": 1}')
        self.assertEqual(self.run_main('uninstall')[0], 0)
        for gone in ('/usr/local/libexec/playtest-web', '/etc/playtest-web', '/usr/local/bin/playtest-web',
                     '/usr/local/sbin/playtest-web-install'):
            self.assertFalse(os.path.lexists(self.path(gone)), gone)
        self.assertTrue(os.path.isfile(self.path(PROJECT)))


if __name__ == '__main__':
    unittest.main()
