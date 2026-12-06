"""unit-watch-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the current
user as root): the config, the user units and the OnFailure= drop-in with its mask. What every kit's installer does
(copy, switch, links, record, self-check, stops half-way, uninstall) and the shared bootstrap are tested once for
every kit in fork-kit/common/tests/kit_install.test.py. No root, no systemd, no network.

  python3 -I -B fork-kit/unit-watch/tests/install.test.py
"""
import json, os, re, shutil, sys, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import install_fixture as fx  # noqa: E402

SHA1, SHA2 = fx.SHA1, fx.SHA2
UNITS = ('/etc/systemd/user/unit-watch@.service', '/etc/systemd/user/unit-watch.timer',
         '/etc/systemd/user/unit-watch@.service.d/90-fork-unit-watch.conf',
         '/etc/systemd/user/service.d/90-fork-unit-watch.conf')


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 'unit-watch-install')

    def units(self):
        return [os.path.isfile(self.path(u)) for u in UNITS]

    def read(self, path):
        with open(self.path(path)) as f:
            return f.read()

    def test_fresh_install_has_no_units_and_checks_itself(self):
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        with open(self.path('/etc/unit-watch/config.json')) as f:
            self.assertEqual(json.load(f), {'version': 1, 'timer': False})
        self.assertEqual(self.units(), [False] * 4)
        self.assertTrue(os.path.islink(self.path('/usr/local/bin/unit-watch')))
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_failed_services_start_a_scan_that_never_starts_another(self):
        code, out, err = self.install('--timer')
        self.assertEqual(code, 0, err)
        self.assertIn('systemctl --user enable --now unit-watch.timer', out)
        service, timer, mask, drop_in = (self.read(u) for u in UNITS)
        self.assertIn('ExecStart=/usr/bin/python3 -I -B /usr/local/libexec/unit-watch/current/bin/unit-watch scan '
                      '--woken-by %i\n', service)
        self.assertIn('ConditionPathExists=%E/systemd/user/timers.target.wants/unit-watch.timer\n', service)
        self.assertIn('UMask=0077\n', service)
        for word in ('Restart=', 'OnFailure=', 'ExecStopPost'):
            self.assertNotIn(word, service.replace('# no OnFailure= here', ''))
        self.assertIn('[Unit]\nOnFailure=unit-watch@%N.service\n', drop_in)
        self.assertIn('[Unit]\nOnFailure=\n', mask)        # the same file name: it replaces the drop-in for the scan
        self.assertEqual(os.path.basename(UNITS[2]), os.path.basename(UNITS[3]))
        self.assertIn('Unit=unit-watch@timer.service\n', timer)
        self.assertIn('OnUnitActiveSec=2min\n', timer)
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_runs_again_and_changes_nothing(self):
        self.assertEqual(self.install('--timer')[0], 0)
        before = [self.read(u) for u in UNITS]
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertNotIn('wrote', out)
        self.assertEqual([self.read(u) for u in UNITS], before)

    def test_every_stop_half_way_then_run_again(self):
        for step in self.m.STEPS:
            with self.subTest(step=step):
                shutil.rmtree(self.root)
                os.makedirs(self.root)
                code, _, _ = self.install('--timer', stop_after=step)
                self.assertEqual(code, f'stopped after {step} (test)')
                code, _, err = self.install('--timer')
                self.assertEqual(code, 0, err)
                self.assertEqual(self.units(), [True] * 4)

    def test_units_kept_by_an_upgrade_removed_by_no_timer_and_uninstall(self):
        self.assertEqual(self.install('--timer')[0], 0)
        self.assertEqual(self.install(sha=SHA2)[0], 0)
        self.assertEqual(self.units(), [True] * 4)
        self.assertEqual(self.install('--no-timer', sha=SHA2)[0], 0)
        self.assertEqual(self.units(), [False] * 4)
        self.assertFalse(os.path.lexists(self.path('/etc/systemd/user/service.d')))
        self.assertEqual(self.install('--timer', sha=SHA2)[0], 0)
        self.assertEqual(self.run_main('uninstall')[0], 0)
        for gone in UNITS + ('/usr/local/libexec/unit-watch', '/etc/unit-watch', '/usr/local/bin/unit-watch',
                             '/etc/systemd/user/unit-watch@.service.d'):
            self.assertFalse(os.path.lexists(self.path(gone)), gone)

    def test_drop_ins_someone_else_wrote_are_refused_and_kept_and_their_folder_stays(self):
        os.makedirs(self.path('/etc/systemd/user/service.d'))
        mine = self.path('/etc/systemd/user/service.d/90-fork-unit-watch.conf')
        with open(mine, 'w') as f:
            f.write('[Unit]\nOnFailure=other@%N.service\n')
        code, _, err = self.install('--timer')
        self.assertEqual(code, 1)
        self.assertIn('was not written by this kit', err)
        with open(mine) as f:
            self.assertEqual(f.read(), '[Unit]\nOnFailure=other@%N.service\n')
        os.unlink(mine)
        other = self.path('/etc/systemd/user/service.d/10-other.conf')
        with open(other, 'w') as f:
            f.write('[Unit]\n')
        self.assertEqual(self.install('--timer')[0], 0)
        self.assertEqual(self.install('--no-timer')[0], 0)
        self.assertTrue(os.path.isfile(other))                  # a folder with someone else's drop-in stays


    def test_a_unit_with_on_failure_job_mode_isolate_keeps_loading_and_is_named(self):
        def put(path, text):
            os.makedirs(os.path.dirname(self.path(path)), exist_ok=True)
            with open(self.path(path), 'w') as f:
                f.write(text)
        put('/usr/lib/systemd/user/legacy.service', '[Unit]\nOnFailure=rescue.target\nOnFailureJobMode=isolate\n')
        put('/etc/systemd/user/other@.service.d/10-mode.conf', '[Unit]\nOnFailureJobMode = isolate\n')
        put('/usr/local/lib/systemd/user/plain.service', '[Unit]\nOnFailureJobMode=replace\n')
        code, out, err = self.install('--timer')
        self.assertEqual(code, 0, err)
        masks = {u: f'/etc/systemd/user/{u}.d/90-fork-unit-watch.conf' for u in ('legacy.service', 'other@.service')}
        for unit, mask in masks.items():
            text = self.read(mask)                     # the same name as the top-level drop-in: it replaces it
            self.assertTrue(text.startswith('# unit-watch kit: written by unit-watch-install.'))
            self.assertEqual([x for x in text.splitlines() if not x.startswith('#')], [])  # its own OnFailure= stays
            self.assertRegex(out, rf'{re.escape(unit)}.*OnFailureJobMode=isolate')
        self.assertFalse(os.path.lexists(self.path('/etc/systemd/user/plain.service.d')))
        self.assertEqual(self.run_main('self-check')[0], 0)
        os.unlink(self.path('/usr/lib/systemd/user/legacy.service'))
        self.assertEqual(self.install('--timer')[0], 0)
        self.assertFalse(os.path.lexists(self.path(masks['legacy.service'])))
        self.assertTrue(os.path.isfile(self.path(masks['other@.service'])))
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertFalse(os.path.lexists(self.path(masks['other@.service'])))
        self.assertTrue(os.path.isfile(self.path('/etc/systemd/user/other@.service.d/10-mode.conf')))

if __name__ == '__main__':
    unittest.main()
