"""checkout-cleanup-user-install: the daily job of each OS, in a temporary home. No job is started: every command goes
to a stand-in that writes it down.

  python3 -I -B fork-kit/checkout-cleanup/tests/install.test.py
"""
import contextlib, io, os, plistlib, shutil, subprocess, tempfile, unittest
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
        self.calls, self.dry = [], 0
        self.copy = os.path.join(self.home, *tool.HOME_DIR)

    def run_command(self, argv, **_):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.dry if '--dry-run' in argv else 0, '', 'bad settings')

    def install(self, platform):
        with contextlib.redirect_stdout(io.StringIO()):
            tool.install(os.path.join(self.home, 'm.json'), self.home, platform, self.run_command, '/opt/x:/bin')

    def read(self, *parts):
        with open(os.path.join(self.home, *parts), 'rb') as f:
            return f.read()

    def test_the_copy_runs_on_its_own(self):
        self.install('linux')
        done = subprocess.run([tool.sys.executable, '-I', '-B', os.path.join(self.copy, 'bin', 'checkout-cleanup'), '--help'],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_each_os_gets_its_daily_job_and_uninstall_takes_it_away(self):
        for platform, name in (('linux', ('.config', 'systemd', 'user', 'fork-checkout-cleanup.timer')),
                               ('darwin', ('Library', 'LaunchAgents', 'fork-kit.checkout-cleanup.plist')),
                               ('win32', None)):
            with self.subTest(platform):
                self.calls.clear()
                self.install(platform)
                self.install(platform)      # again: the same files, no error
                if platform == 'linux':
                    self.assertIn(b'Persistent=true', self.read(*name))
                    self.assertIn(b'my 100%% home', self.read(*name[:-1], 'fork-checkout-cleanup.service'))
                    self.assertEqual(self.calls[-1][-1], 'fork-checkout-cleanup.timer')
                elif platform == 'darwin':
                    argv = plistlib.loads(self.read(*name))['ProgramArguments']
                    self.assertEqual(argv[-3:], ['run', '--config', os.path.join(self.home, 'm.json')])
                    self.assertEqual(self.calls[-1][1], 'bootstrap')
                else:
                    self.assertIn('Register-ScheduledTask -Force', self.calls[-1][-1])
                    self.assertIn('-StartWhenAvailable', self.calls[-1][-1])
                with contextlib.redirect_stdout(io.StringIO()):
                    tool.uninstall(self.home, platform, self.run_command)
                self.assertFalse(os.path.exists(self.copy))
                self.assertFalse(name and os.path.exists(os.path.join(self.home, *name)))
                if platform == 'linux':
                    self.assertEqual(self.calls[-1], ['systemctl', '--user', 'daemon-reload'])

    def test_settings_the_tool_refuses_install_nothing(self):
        self.dry = 2
        with self.assertRaisesRegex(tool.Refused, 'bad settings'):
            self.install('linux')
        self.assertFalse(os.path.exists(self.home))

    def test_a_job_that_cannot_start_leaves_what_was_there(self):
        """A masked user manager (pc-agents: "Failed to connect to bus"): the start fails. A fresh home keeps nothing
        of this run; over an earlier install every file is as it was and its job is not stopped; a link stays a link."""
        def files():
            return {os.path.relpath(os.path.join(d, n), self.home): self.read(os.path.relpath(d, self.home), n)
                    for d, _, names in os.walk(self.home) for n in names}

        def no_start(argv, **kw):
            self.calls.append(argv)
            fails = 'enable' in argv or 'bootstrap' in argv
            return subprocess.CompletedProcess(argv, 1 if fails else 0, '', 'Failed to connect to bus')

        for platform in ('linux', 'darwin'):
            with self.subTest(platform), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(tool.Refused, 'bus; nothing changed'):
                    tool.install(None, self.home, platform, no_start, '/bin')
                self.assertFalse(os.path.exists(self.home))
                self.install(platform)
                before, self.calls[:] = files(), []
                with self.assertRaisesRegex(tool.Refused, 'nothing changed'):
                    tool.install(None, self.home, platform, no_start, '/bin')
                self.assertEqual(files(), before)
                if platform == 'linux':
                    self.assertFalse([a for a in self.calls if 'disable' in a])
                    self.assertEqual(self.calls[-1], ['systemctl', '--user', 'daemon-reload'])
                else:
                    self.assertEqual(self.calls[-1][1], 'bootstrap')   # the earlier job, loaded again
                shutil.rmtree(self.home)
        # a link of the user's where a unit goes (dotfiles; its target gone) is a link again, not deleted
        service = os.path.join(self.home, '.config', 'systemd', 'user', 'fork-checkout-cleanup.service')
        os.makedirs(os.path.dirname(service))
        os.symlink('/nowhere/unit', service)
        with self.assertRaisesRegex(tool.Refused, 'nothing changed'), contextlib.redirect_stdout(io.StringIO()):
            tool.install(None, self.home, 'linux', no_start, '/bin')
        self.assertEqual(os.readlink(service), '/nowhere/unit')

    def test_tilde_config_and_darwin_job_without_getuid(self):
        with mock.patch.dict(os.environ, {'HOME': self.home}), contextlib.redirect_stdout(io.StringIO()):
            tool.install('~/m.json', self.home, 'linux', self.run_command, '/opt/x:/bin')
        self.assertIn(os.path.join(self.home, 'm.json'), self.calls[0])
        with mock.patch.object(tool, 'os', mock.Mock(wraps=os, getuid=None)) as fake_os:
            del fake_os.getuid
            files, start, stop = tool.job('darwin', self.home, ['python'], '/bin')
        self.assertEqual(len(files), 1)
        self.assertEqual(start[0][2], 'gui/0')
        self.assertEqual(stop[0][2], f'gui/0/{tool.LABEL}')


if __name__ == '__main__':
    unittest.main()
