"""checkout-cleanup-user-install: the copy that events run, and the old daily job of each OS taken away, in a
temporary home. Nothing is started: every command goes to a stand-in that writes it down.

  python3 -I -B fork-kit/checkout-cleanup/tests/install.test.py
"""
import contextlib, io, json, os, shutil, subprocess, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
loader = SourceFileLoader('user_install', os.path.join(KIT, 'bin', 'checkout-cleanup-user-install'))
tool = module_from_spec(spec_from_loader('user_install', loader))
loader.exec_module(tool)


class Install(unittest.TestCase):
    def setUp(self):
        self.home = os.path.join(os.path.realpath(tempfile.mkdtemp(prefix='fork-checkout-install-')), "my 100% home")
        self.addCleanup(shutil.rmtree, os.path.dirname(self.home), True)
        self.calls, self.code = [], 0
        self.copy = os.path.join(self.home, *tool.HOME_DIR)

    def run_command(self, argv, **_):
        self.calls.append(argv)
        if 'check' in argv:             # asked of the new copy, whole, before it is switched in
            self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(argv[3]), '..', 'common', 'git_objects.py')))
            self.assertNotEqual(argv[3], os.path.join(self.copy, 'bin', 'checkout-cleanup'))
        return subprocess.CompletedProcess(argv, self.code if 'check' in argv else 0, '', 'bad settings')

    def install(self, platform):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tool.install(os.path.join(self.home, 'm.json'), self.home, platform, self.run_command)
        return out.getvalue()

    def test_the_copy_runs_on_its_own(self):
        self.install('linux')
        done = subprocess.run([tool.sys.executable, '-I', '-B', os.path.join(self.copy, 'bin', 'checkout-cleanup'), '--help'],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('event', done.stdout)

    def test_no_timer_is_started_and_an_earlier_daily_job_is_taken_away(self):
        for platform in ('linux', 'darwin', 'win32'):
            with self.subTest(platform):
                self.calls.clear()
                files, _ = tool.old_job(platform, self.home)
                for name in files:          # an earlier install's daily job
                    os.makedirs(os.path.dirname(name), exist_ok=True)
                    with open(name, 'w') as f:
                        f.write('old')
                out = self.install(platform)
                self.assertIn(' event --config ', out)
                # nothing brings it to the next release on Windows, or on a Mac without fork-align: it says so
                self.assertEqual('does not follow new releases' in out, platform != 'linux')
                self.assertFalse([name for name in files if os.path.lexists(name)])
                said = [' '.join(argv) for argv in self.calls]
                self.assertFalse([c for c in said if 'enable' in c or 'bootstrap' in c or 'Register-' in c.replace(
                    'Unregister-', '')], said)
                if platform == 'linux':
                    self.assertIn('systemctl --user disable --now fork-checkout-cleanup.timer', said)
                elif platform == 'darwin':
                    self.assertTrue([c for c in said if c.startswith('launchctl bootout')], said)
                else:
                    self.assertTrue([c for c in said if 'Unregister-ScheduledTask' in c], said)
                self.calls.clear()
                self.install(platform)      # again: nothing left to stop, the same copy
                if platform != 'win32':
                    self.assertEqual(len(self.calls), 1, self.calls)    # the check only
                with contextlib.redirect_stdout(io.StringIO()):
                    tool.uninstall(self.home, platform, self.run_command)
                self.assertFalse(os.path.exists(self.copy))

    def test_settings_the_tool_refuses_install_nothing(self):
        self.code = 2
        with self.assertRaisesRegex(tool.Refused, 'bad settings'):
            self.install('linux')
        self.assertFalse(os.path.exists(self.home))

    def test_a_root_that_may_not_be_opened_is_a_warning_and_another_fault_still_stops_it(self):
        config = os.path.join(self.home, 'm.json')
        os.makedirs(os.path.join(self.home, 'open'))
        os.chmod(self.home, 0o700)                      # the settings are refused in a folder others can write
        with open(os.path.join(self.home, 'file'), 'w') as f:
            f.write('no folder')

        def real(argv, **options):
            return subprocess.run(argv, **options) if 'check' in argv else self.run_command(argv)

        def install(**section):
            with open(config, 'w') as f:
                json.dump({'version': 1, 'checkout-cleanup': {
                    'roots': [{'path': '~/open'}, {'path': '~/file/shut'}], 't3Databases': [], **section}}, f)
            os.chmod(config, 0o600)
            with mock.patch.dict(os.environ, {'HOME': self.home}), contextlib.redirect_stdout(io.StringIO()) as out:
                tool.install(config, self.home, 'linux', real)
            return out.getvalue()
        for section, why in (({'days': 1, 'rots': []}, 'rots'), ({'t3Databases': ['~/none.sqlite']}, 'T3 database')):
            with self.assertRaisesRegex(tool.Refused, f'nothing installed: .*{why}'):
                install(**section)
            self.assertFalse(os.path.exists(self.copy))
        for _ in range(2):                              # and again, as an update
            self.assertRegex(install(), 'warning: root may not be opened, every checkout is kept: .*file/shut')
            self.assertTrue(os.path.isfile(os.path.join(self.copy, 'bin', 'checkout-cleanup')))

    def test_an_error_or_a_stop_leaves_one_whole_copy(self):
        def version():
            with open(os.path.join(self.copy, 'version')) as f:
                return f.read()

        def update(text, end=None):
            with tool.user_kit.Install(self.copy) as kit:
                kit.stage({'version': text})
                kit.switch()
                if end:
                    raise end
        for in_one_step in (True, False):       # Linux, and a system that cannot swap two folders at once
            with self.subTest(in_one_step=in_one_step), contextlib.ExitStack() as stack:
                if not in_one_step:
                    stack.enter_context(mock.patch.object(tool.user_kit, 'exchange', return_value=False))
                with self.assertRaises(KeyboardInterrupt):
                    update(b'first', KeyboardInterrupt())
                self.assertFalse(os.path.exists(self.home))
                update(b'old')
                with self.assertRaises(OSError):
                    update(b'new', OSError('disk full'))
                self.assertEqual(version(), 'old')
                os.rename(self.copy, self.copy + '.old')       # stopped between the two renames
                os.makedirs(self.copy + '.new')
                with self.assertRaises(OSError):
                    update(b'new', OSError('disk full'))
                self.assertEqual(version(), 'old')
                update(b'new')
                self.assertEqual(version(), 'new')
                self.assertEqual(os.listdir(os.path.dirname(self.copy)), ['checkout-cleanup'])
                shutil.rmtree(self.home)

    def test_tilde_config_and_darwin_job_without_getuid(self):
        with mock.patch.dict(os.environ, {'HOME': self.home}), contextlib.redirect_stdout(io.StringIO()):
            tool.install('~/m.json', self.home, 'linux', self.run_command)
        self.assertIn(os.path.join(self.home, 'm.json'), self.calls[0])
        with mock.patch.object(tool, 'os', mock.Mock(wraps=os, getuid=None)) as fake_os:
            del fake_os.getuid
            files, stop = tool.old_job('darwin', self.home)
        self.assertEqual(len(files), 1)
        self.assertEqual(stop[0][2], f'gui/0/{tool.LABEL}')


if __name__ == '__main__':
    unittest.main()
