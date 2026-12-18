"""gh-cache-user-install in a temporary home: links, config, systemd PATH drop-in, run again, refusal, uninstall.

  python3 -I -B fork-kit/gh-cache/tests/install.test.py
"""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
loader = SourceFileLoader('gh_cache_install', os.path.join(KIT, 'bin', 'gh-cache-user-install'))
tool = module_from_spec(spec_from_loader('gh_cache_install', loader))
loader.exec_module(tool)


class Install(unittest.TestCase):
    def test_install_run_again_refuse_and_uninstall(self):
        home = os.path.realpath(tempfile.mkdtemp(prefix='gh-cache-install-'))
        self.addCleanup(shutil.rmtree, home, True)
        real_dir = os.path.join(home, 'opt')
        os.makedirs(real_dir)
        real = os.path.join(real_dir, 'gh')
        with open(real, 'w') as f:
            f.write('#!/bin/sh\necho "gh version 0"\n')
        os.chmod(real, 0o755)
        p = tool.paths(home)
        gh = os.path.join(p['bin'], 'gh')
        search = os.pathsep.join([p['bin'], real_dir])
        with contextlib.redirect_stdout(io.StringIO()):
            tool.install(home, platform='linux', search_path=search)
            tool.install(home, platform='linux', search_path=search)       # again: the same result
        self.assertEqual(os.path.realpath(gh), os.path.realpath(p['copy']))
        with open(p['config']) as f:
            self.assertEqual(json.load(f)['real_gh'], real)           # the wrapper on PATH was skipped
        with open(p['drop_in']) as f:
            self.assertIn(f'PATH={p["bin"]}:${{PATH}}', f.read())
        done = subprocess.run([os.path.join(p['bin'], 'gh-cache'), 'where'], capture_output=True, text=True,
                              env={'HOME': home, 'PATH': '/usr/bin:/bin'})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['real_gh'], real)
        os.unlink(gh)
        with open(gh, 'w') as f:
            f.write('someone else\n')
        with self.assertRaises(tool.Refused):
            tool.install(home, platform='linux', search_path=search)
        os.unlink(gh)
        with contextlib.redirect_stdout(io.StringIO()):
            tool.install(home, platform='linux', search_path=search)
            tool.uninstall(home)
        for path in (gh, p['copy'], p['drop_in']):
            self.assertFalse(os.path.lexists(path), path)
        self.assertTrue(os.path.exists(p['config']))


if __name__ == '__main__':
    unittest.main()
