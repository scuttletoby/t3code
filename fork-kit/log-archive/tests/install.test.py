"""log-archive-user-install in a temporary home. systemctl and launchctl go to a stand-in that keeps which jobs are on:
nothing is started. The new copy itself runs in the first test only.

  python3 -I -B fork-kit/log-archive/tests/install.test.py
"""
import contextlib, io, os, plistlib, re, subprocess, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[1]
loader = SourceFileLoader('user_install', str(KIT / 'bin/log-archive-user-install'))
tool = module_from_spec(spec_from_loader('user_install', loader))
loader.exec_module(tool)


class Killed(BaseException):
    """SIGKILL: nothing after it runs, so nothing is put back."""


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.umask, os.umask(0o077))
        self.home = Path(tmp.name).resolve() / 'my 100% home'
        self.logs = self.home / '.t3/userdata/logs'
        self.logs.mkdir(parents=True)
        self.kit = self.home / tool.HOME_DIR
        self.on, self.calls, self.fail, self.kill, self.real = set(), [], None, None, False
        self.at_boot = True         # False: a timer that runs now but is not enabled

    def run_command(self, argv, **kwargs):
        self.calls.append(' '.join(argv))
        if self.fail and self.fail in self.calls[-1]:
            return subprocess.CompletedProcess(argv, 1, '', 'no')
        code = 0
        if argv[0] == 'systemctl':
            if argv[2] in ('is-active', 'is-enabled'):
                code = int(argv[-1] not in self.on or argv[2] == 'is-enabled' and not self.at_boot)
            elif argv[2] in ('enable', 'disable'):
                (self.on.add if argv[2] == 'enable' else self.on.discard)(argv[-1])
        elif argv[0] == 'launchctl':
            name = argv[-1].split('/')[-1].removesuffix('.plist')
            if argv[1] == 'print':
                code = int(name not in self.on)
            elif argv[1] == 'bootstrap':
                self.on.add(name)
            else:
                self.on.discard(name)
                self.assertTrue(self.on, 'no collector is loaded')
        elif self.real:
            return subprocess.run(argv, **kwargs)
        if self.kill and self.kill in self.calls[-1]:
            raise Killed
        return subprocess.CompletedProcess(argv, code, 'not-found\n', '')

    def install(self, platform, version=None):
        """version: a release whose collector differs from the last one."""
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            if version:
                other = self.home.parent / version
                (other / 'bin').mkdir(parents=True, exist_ok=True)
                text = (KIT / 'bin/archive.py').read_text()
                (other / 'bin/archive.py').write_text(f'{text}\n# {version}\n')
                stack.enter_context(mock.patch.object(tool, 'KIT', other))
            if self.kill:
                stack.enter_context(mock.patch.object(tool.user_kit.Install, '__exit__', lambda *_: None))
            if not self.real:
                stack.enter_context(mock.patch.object(os, 'fsync'))      # slow on a busy disk
            stack.enter_context(contextlib.redirect_stdout(out))
            tool.install(self.home, self.logs, platform, self.run_command)
        return out.getvalue()

    def files(self):
        """Every installed file, but not the receipt queue."""
        return {str(p.relative_to(self.home)): p.read_bytes() for p in self.home.rglob('*')
                if p.is_file() and '.t3' not in p.relative_to(self.home).parts}

    def older_collector(self, platform):
        """What a machine had before this kit: a job of its own."""
        if platform == 'linux':
            folder = self.home / '.config/systemd/user'
            folder.mkdir(parents=True)
            (folder / tool.SERVICE).write_text('[Service]\nExecStart=%h/old\n')
            (folder / tool.TIMER).write_text('[Timer]\nOnCalendar=*:0/7\n')
            self.on = {tool.TIMER}
        else:
            folder = self.home / 'Library/LaunchAgents'
            folder.mkdir(parents=True)
            (folder / f'{tool.LABEL}.plist').write_bytes(
                plistlib.dumps({'Label': tool.LABEL, 'ProgramArguments': ['/old']}))
            self.on = {tool.LABEL}

    def job(self, platform):
        """(the copy of the collector the job runs, the older collector it keeps)"""
        if platform == 'linux':
            line = (self.home / f'.config/systemd/user/{tool.SERVICE}.d/90-receipts.conf').read_text()
            return Path(re.search(r'"([^"]*archive\.py)"', line)[1].replace('%%', '%')), \
                line.strip().partition(' --legacy ')[2]
        (agent,) = (self.home / 'Library/LaunchAgents').glob('*.plist')
        self.assertEqual(self.on, {agent.stem})
        argv = plistlib.loads(agent.read_bytes())['ProgramArguments']
        return Path(argv[2]), ' '.join(argv[argv.index('--legacy') + 1:]) if '--legacy' in argv else ''

    def test_first_install_then_each_release_moves_the_job(self):
        for platform in ('linux', 'darwin'):
            with self.subTest(platform):
                self.setUp()
                self.real = True
                self.assertIn('runs every 3 minutes', self.install(platform, 'one'))
                self.assertTrue((self.logs / '.archive-v1/producer.sqlite').is_file())
                self.assertTrue(self.job(platform)[0].read_text().endswith('# one\n'))
                self.install(platform, 'two')
                self.assertTrue(self.job(platform)[0].read_text().endswith('# two\n'))
                before = self.files()
                self.install(platform, 'two')
                self.assertEqual(self.files(), before)
                self.assertEqual(len(self.on), 1)

    def test_an_older_collector_stays_the_fallback(self):
        for platform, old in (('linux', '%h/old'), ('darwin', '/old')):
            with self.subTest(platform):
                self.setUp()
                self.older_collector(platform)
                for version in ('one', 'two'):
                    self.install(platform, version)
                    self.assertEqual(self.job(platform)[1], old)
                if platform == 'linux':
                    self.assertIn('0/7', (self.home / '.config/systemd/user' / tool.TIMER).read_text())

    def test_a_failed_install_leaves_the_job_as_it_was(self):
        for platform, steps in (('linux', ('show', 'provision', 'daemon-reload')),
                                ('darwin', ('provision', 'bootstrap'))):
            for installed in (False, True):
                for step in steps:
                    with self.subTest(platform, installed=installed, step=step):
                        self.setUp()
                        self.older_collector(platform)
                        if installed:
                            self.install(platform, 'one')
                        before, on = self.files(), set(self.on)
                        self.fail = step
                        with self.assertRaises(tool.Refused):
                            self.install(platform, 'two')
                        self.assertEqual((self.files(), self.on), (before, on))
                        if step == 'daemon-reload':         # systemd reads the files that were put back
                            self.assertEqual(self.calls[-2:], ['systemctl --user daemon-reload'] * 2)
                        self.fail = None
                        self.install(platform, 'two')
                        self.assertTrue(self.job(platform)[0].read_text().endswith('# two\n'))

    def test_a_timer_that_cannot_be_enabled_keeps_running_the_older_collector(self):
        self.older_collector('linux')
        self.at_boot, self.fail = False, 'enable --now'
        before = self.files()
        with self.assertRaises(tool.Refused):
            self.install('linux', 'one')
        self.assertEqual((self.files(), self.on), (before, {tool.TIMER}))

    def test_an_install_killed_at_any_step_is_finished_by_the_next(self):
        for platform, steps in (('linux', ('daemon-reload', 'enable --now')), ('darwin', ('bootstrap', 'bootout'))):
            for step in steps:
                with self.subTest(platform, step=step):
                    self.setUp()
                    if platform == 'darwin':
                        self.older_collector(platform)
                    self.kill = step
                    with self.assertRaises(Killed):
                        self.install(platform, 'one')
                    self.kill = None
                    self.install(platform, 'one')
                    self.assertTrue(self.job(platform)[0].is_file())
                    self.assertEqual(len(self.on), 1)
                    self.assertFalse([name for name in self.files() if name.endswith(tool.user_kit.FIRST)])

    def test_a_job_turned_off_stays_off(self):
        for platform in ('linux', 'darwin'):
            with self.subTest(platform):
                self.setUp()
                self.install(platform, 'one')
                self.on.clear()
                self.assertIn('stays off', self.install(platform, 'two'))
                self.assertFalse(self.on)

    def test_refusals_change_nothing(self):
        cases = [('win32', self.logs, 'does not run on Windows'), ('linux', self.home / 'none', 'Start T3 once')]
        for platform, self.logs, text in cases:
            with self.subTest(platform), self.assertRaisesRegex(tool.Refused, text):
                self.install(platform)
        self.assertEqual((self.files(), self.calls), ({}, []))


if __name__ == '__main__':
    unittest.main()
