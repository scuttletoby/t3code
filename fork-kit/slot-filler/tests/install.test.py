"""slot-filler-user-install in a temporary home, with the real tools reading made-up settings. No T3, no GitHub, no unit.

  python3 -I -B fork-kit/slot-filler/tests/install.test.py
"""
import contextlib, io, json, os, subprocess, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
KIT = Path(__file__).resolve().parents[1]
loader = SourceFileLoader('filler_user_install', str(KIT / 'bin/slot-filler-user-install'))
tool = module_from_spec(spec_from_loader('filler_user_install', loader))
loader.exec_module(tool)


class Killed(BaseException):
    """SIGKILL: nothing after it runs, so nothing is put back."""


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / 'my 100% home'
        self.config = self.home / '.config/slot-filler/config.json'
        self.config.parent.mkdir(parents=True)
        self.copy = self.home.joinpath(*tool.HOME_DIR)
        self.commands = self.home.joinpath(*tool.COMMANDS)
        self.settings()

    def settings(self, **more):
        self.config.write_text(json.dumps({
            'queueDir': str(self.home / 'queue'), 'stateDir': str(self.home / 'state'), 'log': str(self.home / 'log'),
            'parentThreadId': 'thread-1', 'repo': 'example-owner/app', 'machines': {'north': {'maxAgents': 1}},
            'catchUp': {'enabled': True}, **more}, indent=3))
        self.config.chmod(0o600)

    def install(self, release='', platform='linux'):
        """release: what the last line of both tools says, so that two releases differ."""
        def run(argv, **kw):
            return subprocess.run(argv, env={'HOME': str(self.home), 'PATH': os.defpath}, **kw)
        kit = self.home.parent / f'release {release}'
        if not kit.exists():
            (kit / 'bin').mkdir(parents=True)
            for name in tool.TOOLS:
                path = kit / 'bin' / name
                path.write_text((KIT / 'bin' / name).read_text() + f'\n# {release}\n')
                path.chmod(0o755)
        with mock.patch.object(tool, 'KIT', str(kit)), contextlib.redirect_stdout(io.StringIO()):
            tool.install(str(self.config), str(self.home), platform, run)

    def older_install(self):
        """What a hand-made installer left: plain files at the command paths, common/ beside their folder."""
        self.commands.mkdir(parents=True)
        for name in tool.TOOLS:
            (self.commands / name).write_text('#!/bin/sh\n# by hand\n')
            (self.commands / name).chmod(0o755)

    def runs(self):
        """The release each command is from."""
        return [(self.commands / name).read_text().splitlines()[-1].removeprefix('# ') for name in tool.TOOLS]

    def files(self):
        return {str(p.relative_to(self.home)): os.readlink(p) if p.is_symlink() else (p.read_bytes(), p.stat().st_mode)
                for p in self.home.rglob('*') if p.is_symlink() or p.is_file()}

    def test_each_release_moves_the_commands_and_never_the_settings(self):
        for platform in ('linux', 'darwin'):
            for older in (False, True):
                with self.subTest(platform, older=older):
                    self.setUp()
                    if older:
                        self.older_install()
                    # an old key, a key of a newer release, and limits no shipped example has
                    self.settings(maxAgentsPerAccount={'account-b': 2}, runCap={}, aKeyOfALaterRelease={'a': 1})
                    before = self.files()['.config/slot-filler/config.json']
                    self.install('one', platform)
                    self.install('two', platform)
                    self.assertEqual(self.runs(), ['two', 'two'])
                    python = (self.commands / 'slot-filler').read_text().splitlines()[0]
                    self.assertEqual(python, f'#!{getattr(sys, "_base_executable", None) or sys.executable} -IB')
                    after = self.files()
                    self.assertEqual(after['.config/slot-filler/config.json'], before)
                    self.install('two', platform)
                    self.assertEqual(self.files(), after)
                    self.assertEqual(sorted(p.name for p in self.home.iterdir()), ['.config', '.local'])
                    self.assertEqual([p.name for p in self.copy.parent.iterdir()], ['slot-filler'])
                    self.assertTrue((self.copy / 'common/daytime_review.py').is_file())

    def test_settings_it_cannot_use_keep_the_old_copy(self):
        self.older_install()
        for name, break_it, why in (
                ('no config', self.config.unlink, 'there are no settings at'),
                ('empty', lambda: self.config.write_text(''), 'refused the settings'),
                ('a tier this release cannot read', lambda: self.settings(modelTiers=['later']), 'slot-filler refused'),
                ('catch-up', lambda: self.settings(catchUp='later'), 'catch-up-rebase refused')):
            with self.subTest(name):
                break_it()
                before = self.files()
                with self.assertRaisesRegex(tool.Refused, why):
                    self.install('one')
                self.assertEqual(self.files(), before)
        self.settings()
        self.install('one')
        self.assertEqual(self.runs(), ['one', 'one'])

    def test_an_error_puts_everything_back(self):
        self.older_install()
        for release in ('one', 'two'):
            before, link = self.files(), tool.user_kit.Install.link

            def fails_on_the_second(kit, target, path):
                if path.endswith('catch-up-rebase'):
                    raise OSError('disk full')
                link(kit, target, path)
            with mock.patch.object(tool.user_kit.Install, 'link', fails_on_the_second):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    self.install(release)
            self.assertEqual(self.files(), before)
            self.install(release)

    def test_a_stop_half_way_leaves_whole_copies_and_the_next_install_finishes(self):
        for step in ('stage', 'switch', 'link'):
            for first in (True, False):
                with self.subTest(step, first=first):
                    self.setUp()
                    self.older_install()
                    if not first:
                        self.install('one')
                    was = 'by hand' if first else 'one'
                    real = getattr(tool.user_kit.Install, step)

                    def stop(*args):
                        real(*args)
                        raise Killed
                    with mock.patch.object(tool.user_kit.Install, step, stop), \
                            mock.patch.object(tool.user_kit.Install, '__exit__', lambda *_: None):
                        with self.assertRaises(Killed):
                            self.install('two')
                    for name, release in zip(tool.TOOLS, self.runs()):
                        self.assertIn(release, (was, 'two'))
                        if release != 'by hand':
                            done = subprocess.run([self.commands / name, '--config', self.config, *tool.TOOLS[name]],
                                                  env={'HOME': str(self.home), 'PATH': os.defpath}, capture_output=True)
                            self.assertEqual(done.returncode, 0, done.stderr)
                    self.install('two')
                    self.assertEqual(self.runs(), ['two', 'two'])
                    self.assertEqual([p.name for p in self.copy.parent.iterdir()], ['slot-filler'])

    def test_windows_and_root_are_refused_and_uninstall_keeps_the_settings(self):
        before = self.files()
        with self.assertRaisesRegex(tool.Refused, 'does not run on Windows yet. Nothing was installed'):
            self.install('one', 'win32')
        with mock.patch.object(os, 'geteuid', return_value=0), self.assertRaisesRegex(tool.Refused, 'not as root'):
            self.install('one')
        self.assertEqual(self.files(), before)
        self.install('one')
        own = self.commands / 'catch-up-rebase'
        own.unlink()
        own.write_text('mine')
        with contextlib.redirect_stdout(io.StringIO()):
            tool.uninstall(str(self.home))
        self.assertEqual(self.files(), {**before, '.local/lib/slot-filler/catch-up-rebase': (b'mine', own.stat().st_mode)})


if __name__ == '__main__':
    unittest.main()
