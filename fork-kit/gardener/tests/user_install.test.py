"""gardener-user-install (fork-align on a Mac) in a temporary home. launchctl and the new copy's settings check go to a
stand-in that keeps whether the job is on: nothing is started.

  python3 -I -B fork-kit/gardener/tests/user_install.test.py
"""
import contextlib, io, os, plistlib, shutil, subprocess, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROGRAM = os.path.join(KIT, 'bin', 'gardener-user-install')
loader = SourceFileLoader('gardener_user_install', PROGRAM)
tool = module_from_spec(spec_from_loader('gardener_user_install', loader))
loader.exec_module(tool)


class Killed(BaseException):
    """SIGKILL: nothing after it runs, so nothing is put back."""


class Install(unittest.TestCase):
    def setUp(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix='gardener-user-install-'))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.home = os.path.join(tmp, 'my home')
        self.base = os.path.join(self.home, *tool.HOME_DIR)
        self.agent = os.path.join(self.home, *tool.user_kit.ALIGN_AGENT)
        self.release = os.path.join(tmp, 'release')
        self.write_release('one')
        self.on, self.calls, self.fail, self.kill = False, [], None, None
        for patch in (mock.patch.object(tool, '_sleep'), mock.patch.dict(os.environ)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop(tool.IN_JOB, None)

    def write_release(self, text):
        """A release whose fork-align ends with `text`."""
        for name, folder in tool.FILES.items():
            at = os.path.join(self.release, os.path.basename(folder), name)
            os.makedirs(os.path.dirname(at), exist_ok=True)
            shutil.copy(os.path.join(folder, name), at)
        with open(os.path.join(self.release, 'gardener', 'bin', 'fork-align'), 'a') as f:
            f.write(f'# {text}\n')

    def run_command(self, argv, **kwargs):
        if argv[0] == 'launchctl':
            call, code = argv[1], 0
            if call == 'print':
                code = 0 if self.on else 113
            elif call == 'bootstrap':
                code = 5 if self.on else 0
                if self.fail != 'bootstrap':
                    self.on = True
            else:
                self.on = False
        else:
            call, code = argv[-1], 0
            self.assertTrue(argv[-2].startswith(os.path.join(self.base, 'versions')))
            self.assertEqual(kwargs['env']['PATH'], tool.job_path(self.home))
        if call != 'print':
            self.calls.append(call)
        if self.kill == call:
            self.kill = None
            raise Killed
        if self.fail == call:
            self.fail = None
            code = 1
        return subprocess.CompletedProcess(argv, code, '', 'no')

    def install(self, text=None, platform='darwin'):
        if text:
            self.write_release(text)
        self.calls.clear()
        files = {name: os.path.join(self.release, os.path.basename(folder)) for name, folder in tool.FILES.items()}
        with mock.patch.object(tool, 'FILES', files), contextlib.redirect_stdout(io.StringIO()) as out:
            tool.install(self.home, platform, self.run_command)
        return out.getvalue()

    def killed_install(self, text, at):
        """Stopped right after the command `at`."""
        self.kill = at
        dead = mock.patch.object(tool.user_kit.Install, '__exit__', lambda *_: None)
        job = mock.patch.object(tool.Job, 'undo', lambda *_: None)
        with self.assertRaises(Killed), dead, job:
            self.install(text)

    def in_use(self):
        with open(os.path.join(self.base, 'current', 'bin', 'fork-align')) as f:
            return f.read().splitlines()[-1]

    def versions(self):
        return len(os.listdir(os.path.join(self.base, 'versions')))

    def test_first_install_then_each_release_moves_the_copy_and_leaves_the_job(self):
        self.install()
        self.assertEqual((self.calls, self.on, self.in_use()), (['settings', 'bootstrap'], True, '# one'))
        with open(self.agent, 'rb') as f:
            job = plistlib.load(f)
        self.assertEqual(job['ProgramArguments'][1:], ['-I', '-B', os.path.join(self.base, 'current/bin/fork-align'),
                                                       'tick'])
        self.assertEqual((job['StartInterval'], job['RunAtLoad']), (900, True))
        r = subprocess.run([*job['ProgramArguments'][:-1], '--help'], capture_output=True, text=True, timeout=60)
        self.assertIn('fork-align tick', r.stdout, r.stderr)               # the copy has every file it loads
        self.install()                                                     # again: nothing to do
        self.assertEqual((self.calls, self.versions()), (['settings'], 1))
        for text, kept in (('two', 2), ('three', 2)):
            self.install(text)
            self.assertEqual((self.calls, self.in_use(), self.versions()), (['settings'], f'# {text}', kept))

    def test_an_error_leaves_the_copy_and_the_job_as_they_were(self):
        for step in ('settings', 'bootstrap'):
            self.fail = step
            with self.assertRaises(tool.Refused):
                self.install()
            self.assertEqual((self.on, os.path.exists(self.base), os.path.exists(self.agent)), (False, False, False))
        self.install()
        with open(self.agent, 'rb') as f:
            old = f.read()
        with mock.patch.object(tool, 'SECONDS', 600):                      # a release with another job
            for step in ('settings', 'bootstrap'):
                self.fail = step
                with self.assertRaises(tool.Refused):
                    self.install('two')
                with open(self.agent, 'rb') as f:
                    self.assertEqual((f.read(), self.on, self.in_use()), (old, True, '# one'))
            self.install('two')
        self.assertEqual((self.calls, self.on, self.in_use()), (['settings', 'bootout', 'bootstrap'], True, '# two'))

    def test_an_install_killed_at_any_step_is_finished_by_the_next(self):
        for step in ('settings', 'bootstrap'):
            with self.subTest(first=step):
                self.killed_install('one', step)
                self.install('one')
                self.assertEqual((self.on, self.in_use()), (True, '# one'))
                self.on = False
                shutil.rmtree(self.home)
        for step in ('settings', 'bootout'):
            with self.subTest(update=step):
                self.install('one')
                with mock.patch.object(tool, 'SECONDS', 600):
                    self.killed_install('two', step)
                    self.assertEqual(self.in_use(), '# one' if step == 'settings' else '# two')
                    self.install('two')
                self.assertEqual((self.on, self.in_use()), (True, '# two'))

    def test_an_update_inside_the_job_never_stops_it_and_a_job_turned_off_stays_off(self):
        self.install()
        os.environ[tool.IN_JOB] = '1'
        with mock.patch.object(tool, 'SECONDS', 600):
            self.assertIn('at the next login', self.install('two'))
        self.assertEqual((self.calls, self.on, self.in_use()), (['settings'], True, '# two'))
        self.on = False
        self.assertIn('off, as it was', self.install('three'))
        self.assertEqual((self.calls, self.on, self.in_use()), (['settings'], False, '# three'))

    def test_what_it_refuses_and_then_writes_nothing(self):
        with self.assertRaisesRegex(tool.Refused, "On Linux root's gardener-install"):
            self.install(platform='linux')
        with mock.patch.object(tool, 'tarfile', object()), self.assertRaisesRegex(tool.Refused, 'needs Python 3.12'):
            self.install()
        with mock.patch.object(tool.os, 'geteuid', return_value=0), self.assertRaisesRegex(tool.Refused, 'not as root'):
            self.install()
        as_windows = ('import os, runpy, sys; os.name = "nt"; sys.argv = sys.argv[1:]; '
                      'runpy.run_path(sys.argv[0], run_name="__main__")')
        r = subprocess.run([sys.executable, '-I', '-B', '-c', as_windows, PROGRAM], capture_output=True, text=True,
                           timeout=60, env={**os.environ, 'HOME': self.home})
        self.assertEqual((r.returncode, r.stdout), (2, ''))
        self.assertIn('does not run on Windows yet. Nothing was installed.', r.stderr)
        self.assertEqual((self.calls, os.path.exists(self.home)), ([], False))

    def test_uninstall_stops_the_job_and_takes_the_copy(self):
        self.install()
        with contextlib.redirect_stdout(io.StringIO()):
            tool.uninstall(self.home, 'darwin', self.run_command)
        self.assertEqual((self.on, os.path.exists(self.base), os.path.exists(self.agent)), (False, False, False))


if __name__ == '__main__':
    unittest.main()
