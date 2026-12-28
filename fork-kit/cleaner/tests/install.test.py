"""fork-cleaner-install's own part on a fake host in a temporary folder (every fixed path under PREFIX, the current user
as root): the config, the daily timer units, and an update through an installed installer from before
fork-kit/common/kit_install.py (tests/fixtures/, a copy of that installer as released). What every kit's installer does (copy, switch, links, record,
self-check, stops half-way, uninstall) and the shared bootstrap are tested once for every kit in
fork-kit/common/tests/kit_install.test.py. No root, no systemd, no network. RedCheck breaks each guard in a copy of
the installer and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/install.test.py
"""
import contextlib, io, json, os, shutil, subprocess, sys, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import install_fixture as fx  # noqa: E402

SHA1, SHA2 = fx.SHA1, fx.SHA2
UNITS = ('/etc/systemd/user/fork-cleaner.service', '/etc/systemd/user/fork-cleaner.timer')
FOREIGN = '[Timer]\nOnCalendar=daily\n'
OLD_INSTALLER = os.path.join(KIT, 'tests', 'fixtures', 'fork-cleaner-install-before-kit-install')


class Install(fx.FakeHost):
    KIT_DIR, INSTALLER = KIT, os.path.join(KIT, 'sbin', 'fork-cleaner-install')

    def config(self):
        with open(self.path('/etc/fork-cleaner/config.json')) as f:
            return json.load(f)

    def units(self):
        return [os.path.isfile(self.path(u)) for u in UNITS]

    def test_fresh_install_writes_the_config_and_no_timer(self):
        code, out, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.config(), {'version': 1, 'timer': False})
        self.assertEqual(self.units(), [False, False])                 # no timer unless asked
        self.assertIn(', no timer', out)
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_runs_again_with_the_timer_and_changes_nothing(self):
        self.assertEqual(self.install('--timer')[0], 0)
        before = self.snapshot()
        code, _, err = self.install()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.snapshot(), before)

    def test_every_stop_half_way_with_the_timer_then_run_again(self):
        for step in self.m.STEPS:
            with self.subTest(step=step):
                shutil.rmtree(self.root)
                os.makedirs(self.root)
                code, _, _ = self.install('--timer', stop_after=step)
                self.assertEqual(code, f'stopped after {step} (test)')
                # a timer only once the release it runs is the one in use
                if os.path.exists(self.path(UNITS[0])):
                    current = os.readlink(self.path('/usr/local/libexec/fork-cleaner/current'))
                    self.assertTrue(os.path.isfile(self.path(current + '/bin/fork-cleaner')))
                    self.assertTrue(os.path.islink(self.path('/usr/local/bin/fork-cleaner')))
                code, _, err = self.install('--timer')
                self.assertEqual(code, 0, err)
                self.assertEqual(self.units(), [True, True])
                self.assertEqual(self.run_main('self-check')[0], 0)

    def test_a_config_it_cannot_read_is_refused(self):
        os.makedirs(self.path('/etc/fork-cleaner'))
        for text in ('{not json', '[]'):
            with self.subTest(text=text):
                with open(self.path('/etc/fork-cleaner/config.json'), 'w') as f:
                    f.write(text)
                code, _, err = self.install()
                self.assertEqual(code, 1)
                self.assertIn('/etc/fork-cleaner/config.json', err)
                self.assertFalse(os.path.exists(self.path('/usr/local/libexec/fork-cleaner')))

    def test_the_timer_unit_runs_daily_of_the_release_in_use(self):
        code, out, err = self.install('--timer')
        self.assertEqual(code, 0, err)
        self.assertIn('systemctl --user enable --now fork-cleaner.timer', out)
        with open(self.path(UNITS[0])) as f:
            text = f.read()
        self.assertIn('ExecStart=/usr/bin/python3 -I -B /usr/local/libexec/fork-cleaner/current/bin/fork-cleaner '
                      'daily --hourly\n', text)
        self.assertNotIn(' run\n', text)
        with open(self.path(UNITS[1])) as f:
            text = f.read()
        self.assertIn('OnCalendar=*-*-* *:30:00\n', text)       # every hour: daily --hourly decides what runs
        self.assertIn('WantedBy=timers.target\n', text)
        names = os.listdir(self.path('/etc/systemd/user'))
        self.assertEqual(sorted(n for n in names if n.endswith('.timer')), ['fork-cleaner.timer'])   # one timer only
        self.assertTrue(self.config()['timer'])
        self.assertEqual(self.run_main('self-check')[0], 0)

    def test_timer_kept_by_an_upgrade_and_removed_by_no_timer_and_uninstall(self):
        self.assertEqual(self.install('--timer')[0], 0)
        self.assertEqual(self.install(sha=SHA2)[0], 0)                 # upgrade without the option: kept
        self.assertEqual(self.units(), [True, True])
        self.assertTrue(os.path.isdir(self.path(f'/usr/local/libexec/fork-cleaner/versions/{SHA1}')))
        code, out, _ = self.install('--no-timer', sha=SHA2)
        self.assertEqual(code, 0)
        self.assertIn('systemctl --user disable --now fork-cleaner.timer', out)
        self.assertEqual(self.units(), [False, False])
        self.assertEqual(self.install(sha=SHA2)[0], 0)                 # again without the option: still off
        self.assertEqual(self.units(), [False, False])
        self.assertEqual(self.run_main('self-check')[0], 0)
        self.assertEqual(self.install('--timer', sha=SHA2)[0], 0)
        self.assertEqual(self.run_main('uninstall')[0], 0)
        self.assertEqual(self.units(), [False, False])
        for gone in ('/usr/local/libexec/fork-cleaner', '/etc/fork-cleaner', '/usr/local/bin/fork-cleaner',
                     '/usr/local/sbin/fork-cleaner-install'):
            self.assertFalse(os.path.lexists(self.path(gone)), gone)
        self.assertEqual(self.run_main('uninstall')[0], 0)             # again: nothing left, still fine

    def test_units_someone_else_wrote_are_refused_and_kept(self):
        os.makedirs(self.path('/etc/systemd/user'))
        with open(self.path(UNITS[1]), 'w') as f:
            f.write(FOREIGN)
        code, _, err = self.install('--timer')
        self.assertEqual(code, 1)
        self.assertIn('was not written by this kit', err)
        self.assertIn('--no-timer', err)
        self.assertFalse(os.path.exists(self.path('/usr/local/libexec/fork-cleaner')))
        self.assertEqual(self.install()[0], 0)                          # without the option it is left alone
        self.assertEqual(self.run_main('uninstall')[0], 0)
        with open(self.path(UNITS[1])) as f:
            self.assertEqual(f.read(), FOREIGN)
        os.unlink(self.path(UNITS[1]))
        with open(self.path('/elsewhere'), 'w') as f:                       # a link is never ours either, even
            f.write('# cleaner kit: written by fork-cleaner-install.\n')     # to a file that says so
        os.symlink(self.path('/elsewhere'), self.path(UNITS[1]))
        self.assertEqual(self.install('--timer')[0], 1)

    def test_a_timer_whose_user_cannot_use_the_alert_channel_is_refused(self):
        """update-policy runs as root and may keep the channel's secret root-only (mode 600). The cleaner's timer runs
        as a user, who could never send its alert: install says so and changes nothing."""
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
        self.assertIn('owned by that user, mode 600', err)
        self.assertFalse(os.path.exists(self.path('/usr/local/libexec/fork-cleaner')))     # nothing changed
        self.assertEqual(self.install()[0], 0)                       # without the timer nothing alerts
        self.assertEqual(self.install('--timer')[0], 1)              # runs again: still refused
        os.chmod(self.path('/etc/notify/key'), 0o640)                # a group of the kit's users can read it
        code, _, err = self.install('--timer')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.units(), [True, True])
        with open(machine, 'w') as f:
            json.dump({'version': 1, 'alert': {'command': 'notify'}}, f)
        code, _, err = self.install()                                # the timer kept: the channel checked again
        self.assertEqual(code, 1)
        self.assertIn("the machine file's alert channel:", err)

    def test_a_bad_whole_run_window_in_machine_file_is_refused_at_install(self):
        import machine_file
        machine = self.path(machine_file.default_path())
        os.makedirs(os.path.dirname(machine), exist_ok=True)
        for bad in ('bad', '01:00-01:00', '25:00-05:00', '01:00-05:60', 123):
            with self.subTest(bad=bad):
                with open(machine, 'w') as f:
                    json.dump({'version': 1, 'cleaner': {'daily': {'mode': 'run', 'wholeRunWindow': bad}}}, f)
                os.chmod(machine, 0o644)
                code, _, err = self.install('--timer')
                self.assertEqual(code, 1, err)
                self.assertIn("the machine file's cleaner.daily:", err)
                self.assertIn('wholeRunWindow', err)
                self.assertFalse(os.path.exists(self.path('/usr/local/libexec/fork-cleaner')))
        # Valid windows (same-day, crossing midnight) and an old config without the key all install cleanly.
        for daily in ({'mode': 'run'}, {'mode': 'run', 'wholeRunWindow': '01:00-05:00'},
                      {'mode': 'run', 'wholeRunWindow': '23:00-03:00'}):
            with self.subTest(daily=daily):
                with open(machine, 'w') as f:
                    json.dump({'version': 1, 'cleaner': {'daily': daily}}, f)
                os.chmod(machine, 0o644)
                code, _, err = self.install('--timer')
                self.assertEqual(code, 0, err)
                self.assertEqual(self.units(), [True, True])

    def test_a_unit_someone_writes_during_the_install_is_refused_and_kept(self):
        """The units are checked again right before they are written: one written while the installer ran (after
        its first check) is not overwritten."""
        real = self.m.switch_link

        def and_a_foreign_unit(path, target):
            real(path, target)
            if not os.path.lexists(self.path(UNITS[1])):
                os.makedirs(self.path('/etc/systemd/user'), exist_ok=True)
                with open(self.path(UNITS[1]), 'w') as f:
                    f.write(FOREIGN)
        with mock.patch.object(self.m, 'switch_link', and_a_foreign_unit):
            code, _, err = self.install('--timer')
        self.assertEqual(code, 1)
        self.assertIn('was not written by this kit', err)
        with open(self.path(UNITS[1])) as f:
            self.assertEqual(f.read(), FOREIGN)

    def test_an_update_through_the_installer_from_before_kit_install(self):
        """A cleaner installed before the shared installer, updated with its installed fork-cleaner-install (not the
        bootstrap): that old code copies its own module list, which lacks the release's `dedupe`, and no
        common/kit_install.py, so the new copy fails its self-test and is not switched to (no version, no link); the
        bootstrap's way (the release's own installer) then installs it whole."""
        src = self.copy_kit()                                       # the release (with RedCheck's break, if any)
        with open(os.path.join(src, 'sbin', 'fork-cleaner-install'), 'w') as f:
            f.write(fx.source_of(self.INSTALLER, self.broken[1:] if self.broken else None))
        old = fx._module('old_cleaner_installer', OLD_INSTALLER, fx.source_of(OLD_INSTALLER))
        old.PREFIX, old.ROOT_UID = self.root, os.geteuid()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = old.main(['install', '--source', src, '--sha', SHA1])
        self.assertEqual(code, 1, err.getvalue())                   # old code: it cannot be changed now
        self.assertIn('failed its self-test (the version in use is unchanged)', err.getvalue())
        self.assertFalse(os.path.exists(self.version(rel='sbin/fork-cleaner-install')))
        for link in ('/usr/local/bin/fork-cleaner', '/usr/local/sbin/fork-cleaner-install',
                     '/usr/local/libexec/fork-cleaner/current'):
            self.assertFalse(os.path.lexists(self.path(link)), link)
        installer = self.version(rel='sbin/fork-cleaner-install')
        code, out, err = self.install(source=src)                   # what the bootstrap runs
        self.assertEqual(code, 0, err)
        r = subprocess.run([sys.executable, '-I', '-B', installer, '--help'], capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.run_main('self-check')[0], 0)
        os.unlink(self.version(rel='common/kit_install.py'))       # a copy without it (an old installer's)
        for argv in (['--help'], ['self-check'], ['uninstall']):
            with self.subTest(argv=argv):
                r = subprocess.run([sys.executable, '-I', '-B', installer, *argv], capture_output=True, text=True,
                                   timeout=60, stdin=subprocess.DEVNULL)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn('fork-cleaner-install: cannot load its installer code', r.stderr)
                self.assertIn('install again with the bootstrap', r.stderr)
                self.assertNotIn('Traceback', r.stderr)
        code, out, err = self.install(source=src)                   # the bootstrap's way makes it whole again
        self.assertEqual(code, 0, err)
        self.assertIn(f'versions/{SHA1} is incomplete or changed: made again', out)
        r = subprocess.run([sys.executable, '-I', '-B', installer, '--help'], capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        before = self.snapshot()                                    # and again: nothing changes
        self.assertEqual(self.install(source=src)[0], 0)
        self.assertEqual(self.snapshot(), before)


MUTATIONS = {
    'units: checked again before they are written': (
        'installer', '                if os.path.lexists(self.p(path)) and not self.ours_unit(path):\n'
        '                    raise', '                if False:\n                    raise',
        'test_a_unit_someone_writes_during_the_install_is_refused_and_kept'),
    'units: a foreign unit is refused before anything is written': (
        'installer', '        if timer and foreign:', '        if False:',
        'test_units_someone_else_wrote_are_refused_and_kept'),
    'units: a link is never ours': (
        'installer', '        if os.path.islink(real):\n            return False\n', '',
        'test_units_someone_else_wrote_are_refused_and_kept'),
    'installer: a copy without kit_install.py refuses cleanly': (
        'installer', 'except ImportError as e:', 'except ArithmeticError as e:',
        'test_an_update_through_the_installer_from_before_kit_install'),
    'timer: refused while its user cannot use the alert channel': (
        'installer', "        if timer:\n            self.check_alert_channel()\n", '',
        'test_a_timer_whose_user_cannot_use_the_alert_channel_is_refused'),
    'config: a bad cleaner.daily wholeRunWindow is refused at install': (
        'installer', '        self.check_daily_config()\n', '',
        'test_a_bad_whole_run_window_in_machine_file_is_refused_at_install'),
    'timer: kept by a run without the option': (
        'installer', "bool(self.read_config().get('timer'))", 'False',
        'test_timer_kept_by_an_upgrade_and_removed_by_no_timer_and_uninstall'),
}


class RedCheck(unittest.TestCase):
    BASE = Install

    def test_each_guard_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
