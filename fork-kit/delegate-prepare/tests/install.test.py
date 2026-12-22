"""delegate-prepare-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the
current user as root): its command is node, not Python, so its self-test is its own. The steps every kit's installer
shares (copy, switch, links, record, stops half-way, uninstall) are kit_install.py's, tested in
fork-kit/common/tests/kit_install.test.py. No root, no systemd, no network.

  python3 -I -B fork-kit/delegate-prepare/tests/install.test.py
"""
import os, shutil, subprocess, sys, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import install_fixture as fx  # noqa: E402


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 'delegate-prepare-install')

    def test_install_links_t3_prepare_to_a_copy_that_runs_under_node(self):
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(os.readlink(self.path('/usr/local/bin/t3-prepare')),
                         '/usr/local/libexec/delegate-prepare/current/bin/t3-prepare')
        self.assertEqual(self.run_main('self-check')[0], 0)
        moved = os.path.join(self.root, 'elsewhere')                # no fork checkout around the copy
        shutil.copytree(self.version(), moved)
        r = subprocess.run([shutil.which('node'), os.path.join(moved, 'bin', 't3-prepare'), '--help'],
                           capture_output=True, text=True, cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('t3-prepare [--dir', r.stdout)

    def test_install_is_refused_where_no_node_can_run_the_command(self):
        with mock.patch.object(self.mod.shutil, 'which', return_value=None):
            code, _, err = self.install()
        self.assertEqual(code, 1)
        self.assertIn('no node is on PATH', err)
        self.assertFalse(os.path.lexists(self.path('/usr/local/bin/t3-prepare')))


if __name__ == '__main__':
    unittest.main()
