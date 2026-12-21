"""gh-apps git credential helper (git-credential-gh-apps) and gh-as --git-credential: a token for a repository with
an App, nothing for any other request, nothing while the host has it off, store and erase do nothing, and the
git-setting check finds a helper list that a later "helper =" resets.
python3 -I -B fork-kit/gh-apps/tests/gitcred.test.py"""
import os, shutil, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kit_fixture as kf  # noqa: E402
from ghapps import common as c, gitcred  # noqa: E402

KEY = gitcred.HELPER_KEY


def request(**fields):
    fields = {'protocol': 'https', 'host': 'github.com', 'path': 'octo/demo.git', **fields}
    return ''.join(f'{k}={v}\n' for k, v in fields.items() if v is not None).encode() + b'\n'


class Helper(unittest.TestCase):
    def setUp(self):
        self.host = kf.FakeHost()
        self.host.lay_out()
        self.host.add_app('demo', 'octo/demo')
        self.turn(True)

    def tearDown(self):
        self.host.close()

    def turn(self, on):
        self.host.write_json(c.CONFIG, {'version': 1, 'gh_path': '/usr/bin/gh', 'agent_users': ['agent'],
                                        'git_credential': on})

    def get(self, data, action='get'):
        return kf.drive(self.host, 'gitcred', [action], stdin=data)

    def test_repository_with_an_app_gets_a_token(self):
        for path in ('octo/demo.git', 'octo/demo', 'Octo/Demo'):
            proc = self.get(request(path=path))
            self.assertEqual((proc.returncode, proc.stderr), (0, b''), path)
            self.assertEqual(proc.stdout.decode(), f'username=x-access-token\npassword={kf.TOKEN}\n', path)

    def test_other_requests_print_nothing(self):
        for fields in ({'path': 'octo/other.git'}, {'host': 'gitlab.com'}, {'host': 'github.com:443'},
                       {'host': 'api.github.com'}, {'protocol': 'http'}, {'path': None}, {'username': 'me'},
                       {'path': 'octo/demo/extra'}, {'path': '../octo/demo'}):
            with self.subTest(fields=fields):
                proc = self.get(request(**fields))
                self.assertEqual((proc.returncode, proc.stdout), (0, b''))
        self.assertEqual(self.get(b'').stdout, b'')

    def test_off_on_this_host_gives_nothing(self):
        self.turn(False)
        proc = self.get(request())
        self.assertEqual((proc.returncode, proc.stdout), (0, b''))
        # the privileged side refuses on its own, whatever the agent side thinks
        proc = kf.drive(self.host, 'run', ['--git-credential', '--repo', 'octo/demo'])
        self.assertEqual((proc.returncode, proc.stdout), (1, b''))
        self.assertIn(b'git credentials are off on this host', proc.stderr)
        self.assertNotIn(kf.TOKEN.encode(), proc.stderr)

    def test_a_refusal_prints_nothing_and_no_token(self):
        proc = kf.drive(self.host, 'gitcred', ['get'], stdin=request(), token='no')   # gh-mint fails
        self.assertEqual((proc.returncode, proc.stdout), (0, b''))
        self.assertIn(b'no App token', proc.stderr)
        self.host.add_app('second', 'octo/demo', app_id=12)   # two apps for one repo: refused before sudo
        proc = self.get(request())
        self.assertEqual((proc.returncode, proc.stdout), (0, b''))
        self.assertNotIn(kf.TOKEN.encode(), proc.stderr)

    def test_store_and_erase_do_nothing(self):
        for action in ('store', 'erase'):
            proc = self.get(request(username='x-access-token', password=kf.TOKEN), action)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b'', b''), action)


class Setting(unittest.TestCase):
    def test_check_finds_a_reset_after_the_helper(self):
        good = [('credential.helper', 'store'), (KEY, ''), (KEY, c.GIT_HELPER), (KEY, '!gh auth git-credential'),
                ('credential.https://github.com.usehttppath', 'true')]
        self.assertEqual(gitcred.effective_helpers(good), [c.GIT_HELPER, '!gh auth git-credential'])
        self.assertEqual(gitcred.problems(lambda a: (0, ''.join(f'{k}\n{v}\0' for k, v in good), '')), [])
        reset = good + [(KEY, ''), (KEY, '!gh auth git-credential')]   # gh auth setup-git, run again
        found = gitcred.problems(lambda a: (0, ''.join(f'{k}\n{v}\0' for k, v in reset), ''))
        self.assertEqual(len(found), 1, found)
        self.assertIn("git asks '!gh auth git-credential' first", found[0])

    def test_a_setup_that_stops_half_way_keeps_the_users_own_helpers(self):
        home = tempfile.mkdtemp(prefix='gitcred-test-')
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        env = {'HOME': home, 'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'GIT_CONFIG_NOSYSTEM': '1'}

        def git(args):
            r = subprocess.run(['git', *args], env=env, capture_output=True, text=True)
            return r.returncode, r.stdout, r.stderr

        def stops_after_unset(args):
            if '--add' in args:
                raise KeyboardInterrupt
            return git(args)

        git(['config', '--global', '--add', KEY, '!gh auth git-credential'])   # gh auth setup-git
        with self.assertRaises(KeyboardInterrupt):
            gitcred.setup(stops_after_unset)
        gitcred.setup(git)
        code, out, _ = git(['config', '--global', '--null', '--get-all', KEY])
        self.assertEqual(out.split('\0')[:-1], ['', c.GIT_HELPER, '!gh auth git-credential'])
        self.assertEqual(gitcred.setup(git), [])                                  # runs again: nothing changes
        self.assertNotEqual(git(['config', '--global', '--get', gitcred.SAVED_KEY])[0], 0)


if __name__ == '__main__':
    unittest.main(verbosity=1)
