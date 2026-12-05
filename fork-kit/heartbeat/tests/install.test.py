"""t3-heartbeat-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the current
user as root): the config, the timer units and the alert channel check. What every kit's installer does (copy,
switch, links, record, self-check, stops half-way, uninstall) and the shared bootstrap are tested once for every kit
in fork-kit/common/tests/kit_install.test.py. No root, no systemd, no network.

  python3 -I -B fork-kit/heartbeat/tests/install.test.py
"""
import json, os, shutil, sys, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import install_fixture as fx  # noqa: E402

SHA1, SHA2 = fx.SHA1, fx.SHA2
UNITS = ('/etc/systemd/user/t3-heartbeat.service', '/etc/systemd/user/t3-heartbeat.timer')


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 't3-heartbeat-install')

    def units(self):
        return [os.path.isfile(self.path(u)) for u in UNITS]

    def test_fresh_install_has_no_timer_and_checks_itself(self):
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        with open(self.path('/etc/t3-heartbeat/config.json')) as f:
            self.assertEqual(json.load(f), {'version': 1, 'timer': False})
        self.assertEqual(self.units(), [False, False])
        self.assertTrue(os.path.islink(self.path('/usr/local/bin/t3-heartbeat')))
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_runs_again_and_changes_nothing(self):
        self.assertEqual(self.install('--timer')[0], 0)
        with open(self.path(UNITS[0])) as f:
            before = f.read()
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertNotIn('wrote', out)
        with open(self.path(UNITS[0])) as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_the_timer_runs_check_every_minute_from_the_release_in_use_and_restarts_nothing(self):
        code, out, err = self.install('--timer')
        self.assertEqual(code, 0, err)
        self.assertIn('systemctl --user enable --now t3-heartbeat.timer', out)
        with open(self.path(UNITS[0])) as f:
            text = f.read()
        self.assertIn('ExecStart=/usr/bin/python3 -I -B /usr/local/libexec/t3-heartbeat/current/bin/t3-heartbeat '
                      'check\n', text)
        self.assertIn('UMask=0077\n', text)
        for word in ('Restart=', 'ExecStartPost', 'ExecStopPost', 'OnFailure'):
            self.assertNotIn(word, text)
        with open(self.path(UNITS[1])) as f:
            timer = f.read()
        self.assertIn('OnUnitActiveSec=1min\n', timer)
        self.assertNotIn('Persistent=', timer)       # a missed read is never caught up after a sleep
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_every_stop_half_way_then_run_again(self):
        for step in self.m.STEPS:
            with self.subTest(step=step):
                shutil.rmtree(self.root)
                os.makedirs(self.root)
                code, _, _ = self.install('--timer', stop_after=step)
                self.assertEqual(code, f'stopped after {step} (test)')
                code, _, err = self.install('--timer')
                self.assertEqual(code, 0, err)
                self.assertEqual(self.units(), [True, True])

    def test_timer_kept_by_an_upgrade_removed_by_no_timer_and_uninstall(self):
        self.assertEqual(self.install('--timer')[0], 0)
        self.assertEqual(self.install(sha=SHA2)[0], 0)
        self.assertEqual(self.units(), [True, True])
        self.assertEqual(self.install('--no-timer', sha=SHA2)[0], 0)
        self.assertEqual(self.units(), [False, False])
        self.assertEqual(self.install('--timer', sha=SHA2)[0], 0)
        self.assertEqual(self.run_main('uninstall')[0], 0)
        for gone in UNITS + ('/usr/local/libexec/t3-heartbeat', '/etc/t3-heartbeat', '/usr/local/bin/t3-heartbeat'):
            self.assertFalse(os.path.lexists(self.path(gone)), gone)

    def test_units_someone_else_wrote_are_refused_and_kept(self):
        os.makedirs(self.path('/etc/systemd/user'))
        with open(self.path(UNITS[1]), 'w') as f:
            f.write('[Timer]\nOnCalendar=daily\n')
        code, _, err = self.install('--timer')
        self.assertEqual(code, 1)
        self.assertIn('was not written by this kit', err)
        with open(self.path(UNITS[1])) as f:
            self.assertEqual(f.read(), '[Timer]\nOnCalendar=daily\n')

    def test_a_timer_whose_user_cannot_use_the_alert_channel_is_refused(self):
        """The timer runs as the T3 user, who could never send an alert through a root-only secret: install says so
        and changes nothing."""
        import machine_file
        machine = self.path(machine_file.default_path())
        os.makedirs(os.path.dirname(machine), exist_ok=True)
        os.makedirs(self.path('/usr/local/bin'), exist_ok=True)
        os.makedirs(self.path('/etc/notify'))
        for path, mode in (('/usr/local/bin/notify', 0o755), ('/etc/notify/key', 0o600)):
            with open(self.path(path), 'w') as f:
                f.write('#!/bin/sh\n')
            os.chmod(self.path(path), mode)
        with open(machine, 'w') as f:
            json.dump({'version': 1, 'alert': {'command': ['/usr/local/bin/notify'],
                                               'readsFiles': ['/etc/notify/key']}}, f)
        os.chmod(machine, 0o644)
        code, _, err = self.install('--timer')
        self.assertEqual(code, 1, err)
        self.assertIn('/etc/notify/key: only root can read it', err)
        self.assertFalse(os.path.exists(self.path('/usr/local/libexec/t3-heartbeat')))   # nothing changed
        os.chmod(self.path('/etc/notify/key'), 0o640)
        code, _, err = self.install('--timer')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.units(), [True, True])


if __name__ == '__main__':
    unittest.main()
