"""provider-hooks-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the current
user as root, a stand-in systemctl): the enable step, its install record and self-check, over an older hand install
and over a requirements.toml from someone else. The steps every kit's installer shares (copy, switch, links, record,
stops half-way, uninstall) are kit_install.py's, tested in fork-kit/common/tests/kit_install.test.py. No root, no
systemd, no network.

  python3 -I -B fork-kit/provider-hooks/tests/install.test.py
"""
import json, os, sys, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import install_fixture as fx  # noqa: E402

REQ = '/etc/codex/requirements.toml'
LEGACY = '/usr/local/libexec/provider-hooks/provider-hooks'
UNIT = '/etc/systemd/system/provider-hooks.service'


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 'provider-hooks-install')

    def setUp(self):
        super().setUp()
        fake = os.path.join(self.host, 'fakebin')
        os.makedirs(fake)
        self.log = os.path.join(self.host, 'systemctl.log')
        with open(os.path.join(fake, 'systemctl'), 'w') as fh:
            fh.write(f'#!/bin/sh\necho "$@" >> {self.log}\n')
        os.chmod(os.path.join(fake, 'systemctl'), 0o755)
        env = mock.patch.dict(os.environ, {'PATH': fake + os.pathsep + os.environ.get('PATH', '/usr/bin:/bin')})
        env.start()
        self.addCleanup(env.stop)
        hook = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'exit 0', 'timeout': 30}]}
        self.write('/etc/claude-code/managed-settings.d/agent-guards.json',
                   json.dumps({'hooks': {'PreToolUse': [hook]}}))

    def write(self, path, text):
        os.makedirs(os.path.dirname(self.path(path)), exist_ok=True)
        with open(self.path(path), 'w') as fh:
            fh.write(text)

    def read(self, path):
        with open(self.path(path)) as fh:
            return fh.read()

    def test_install_over_a_hand_install_again_and_uninstall(self):
        self.write(LEGACY, '#!/usr/bin/env python3\n# the hand copy an older `provider-hooks install` made\n')
        code, out, err = self.install()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(os.readlink(self.path('/usr/local/bin/provider-hooks')),
                         '/usr/local/libexec/provider-hooks/current/bin/provider-hooks')
        self.assertIn('-IB /usr/local/libexec/provider-hooks/current/bin/provider-hooks apply', self.read(UNIT))
        self.assertTrue(self.read(REQ).startswith('# provider-hooks: written by provider-hooks'))
        self.assertFalse(os.path.exists(self.path(LEGACY)))
        with open(self.log) as fh:
            self.assertIn('enable --now provider-hooks.path', fh.read())
        self.assertIn(UNIT, self.read('/etc/provider-hooks/installed.tsv'))
        self.assertEqual(self.run_main('self-check')[0], 0)
        code, out, err = self.install()                         # again: no harm
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.run_main('self-check')[0], 0)
        os.unlink(self.path(REQ))                               # a hook file gone: self-check names it
        code, out, _ = self.run_main('self-check')
        self.assertEqual(code, 1)
        self.assertIn('provider-hooks check', out)
        code, out, err = self.run_main('uninstall')
        self.assertEqual(code, 0, out + err)
        for gone in (UNIT, '/etc/systemd/system/provider-hooks.path', '/usr/local/libexec/provider-hooks',
                     '/usr/local/bin/provider-hooks', '/usr/local/sbin/provider-hooks-install', '/etc/provider-hooks'):
            self.assertFalse(os.path.lexists(self.path(gone)), gone)

    def test_a_requirements_file_from_someone_else_is_kept_and_self_check_names_it(self):
        self.write(REQ, '# the owner\'s own\nallowed_approval_policies = ["never"]\n')
        code, out, err = self.install()
        self.assertEqual(code, 0, out + err)                    # the kit is in place: Antigravity is still carried
        self.assertIn('warning: provider-hooks enable exited 1', out)
        self.assertEqual(self.read(REQ), '# the owner\'s own\nallowed_approval_policies = ["never"]\n')
        code, out, _ = self.run_main('self-check')
        self.assertEqual(code, 1)
        self.assertIn(REQ, out)


if __name__ == '__main__':
    unittest.main()
