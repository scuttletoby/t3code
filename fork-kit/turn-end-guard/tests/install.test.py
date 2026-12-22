"""turn-end-guard-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the current
user as root): the managed settings drop-in. What every kit's installer does (copy, switch, links, record,
self-check, stops half-way, uninstall) and the shared bootstrap are tested once for every kit in
fork-kit/common/tests/kit_install.test.py. No root, no network.

  python3 -I -B fork-kit/turn-end-guard/tests/install.test.py
"""
import json, os, shutil, subprocess, sys, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import guard_env  # noqa: E402,F401
import install_fixture as fx  # noqa: E402

DROP_IN = '/etc/claude-code/managed-settings.d/turn-end-guard.json'
UNITS = ('/etc/systemd/user/turn-end-guard-watchdog.service', '/etc/systemd/user/turn-end-guard-watchdog.timer')


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 'turn-end-guard-install')

    def drop_in(self):
        try:
            with open(self.path(DROP_IN)) as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def test_fresh_install_wires_nothing_until_asked(self):
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertIsNone(self.drop_in())
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_settings_wire_one_stop_hook_that_fails_open(self):
        code, out, err = self.install('--settings')
        self.assertEqual(code, 0, err)
        self.assertIn('wrote ' + DROP_IN, out)
        hooks = self.drop_in()['hooks']
        self.assertEqual(list(hooks), ['Stop'])
        (entry,) = hooks['Stop'][0]['hooks']
        self.assertEqual(entry['timeout'], 60)
        self.assertIn('TURN_END_GUARD_SECONDS=60 ', entry['command'])     # #1891: the guard's limits follow it
        self.assertNotIn('onFailure', entry)                     # a failed hook never blocks a stop
        self.assertEqual(self.run_main('self-check')[0], 0)
        cmd = entry['command']
        for env, want in (({}, 0), ({'T3CODE_THREAD_ID': 't'}, 1)):   # no thread: no Python; no hook file: exit 1
            r = subprocess.run(['sh', '-c', cmd.replace('/usr/local/bin/turn-end-guard',
                                                        self.path('/nowhere/turn-end-guard'))],
                               env=dict({'PATH': '/usr/bin:/bin'}, **env), capture_output=True, text=True)
            self.assertEqual(r.returncode, want, r.stderr)
        self.assertIn('turn ends are NOT checked', r.stderr)

    def test_kept_by_a_run_without_options_removed_by_no_settings_and_uninstall(self):
        self.assertEqual(self.install('--settings')[0], 0)
        code, out, err = self.install(sha=fx.SHA2)
        self.assertEqual(code, 0, err)
        self.assertNotIn('wrote', out)
        self.assertIsNotNone(self.drop_in())
        self.assertEqual(self.install('--no-settings', sha=fx.SHA2)[0], 0)
        self.assertIsNone(self.drop_in())
        self.assertEqual(self.install('--settings', sha=fx.SHA2)[0], 0)
        self.assertEqual(self.run_main('uninstall')[0], 0)
        for gone in (DROP_IN, '/usr/local/libexec/turn-end-guard', '/etc/turn-end-guard',
                     '/usr/local/bin/turn-end-guard'):
            self.assertFalse(os.path.lexists(self.path(gone)), gone)

    def test_a_drop_in_someone_else_wrote_is_refused_and_kept(self):
        os.makedirs(os.path.dirname(self.path(DROP_IN)))
        with open(self.path(DROP_IN), 'w') as f:
            f.write('{"hooks": {"Stop": []}, "env": {"A": "1"}}')
        code, _, err = self.install('--settings')
        self.assertEqual(code, 1)
        self.assertIn('was not written by this kit', err)
        with open(self.path(DROP_IN)) as f:
            self.assertIn('"env"', f.read())

    def test_settings_write_the_watchdog_units_and_no_settings_removes_them(self):
        code, out, err = self.install('--settings')
        self.assertEqual(code, 0, err)
        self.assertIn('systemctl --user enable --now turn-end-guard-watchdog.timer', out)
        with open(self.path(UNITS[0])) as f:
            unit = f.read()
        self.assertIn('ExecStart=/usr/bin/python3 -I -B /usr/local/libexec/turn-end-guard/current/bin/'
                      'turn-end-guard watchdog', unit)
        self.assertIn('SyslogIdentifier=turn-end-guard-watchdog\n', unit, 'a run\'s lines are found under load')
        self.assertTrue(os.path.isfile(self.path(UNITS[1])))
        self.assertEqual(self.run_main('self-check')[0], 0)
        self.assertEqual(self.install('--no-settings')[0], 0)
        for unit in UNITS:
            self.assertFalse(os.path.lexists(self.path(unit)), unit)
        with open(self.path(UNITS[1]), 'w') as f:                  # someone else's timer of that name
            f.write('[Timer]\n')
        code, _, err = self.install('--settings')
        self.assertEqual(code, 1)
        self.assertIn(f'{UNITS[1]} exists and was not written by this kit', err)
        self.assertIsNone(self.drop_in(), 'the hook is not wired without its watchdog')

    def test_every_stop_half_way_then_run_again(self):
        for step in self.m.STEPS:
            with self.subTest(step=step):
                shutil.rmtree(self.root)
                os.makedirs(self.root)
                code, _, _ = self.install('--settings', stop_after=step)
                self.assertEqual(code, f'stopped after {step} (test)')
                code, _, err = self.install('--settings')
                self.assertEqual(code, 0, err)
                self.assertIsNotNone(self.drop_in())


if __name__ == '__main__':
    unittest.main()
