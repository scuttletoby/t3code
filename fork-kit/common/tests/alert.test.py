"""Contract tests for fork-kit/common/alert.py: the alert channel the kits of a machine share (README.md next to it,
"The alert channel"). No root: the tests pass a path and the uid that must own it. RedCheck breaks each rule in a copy
of alert.py and shows its test then fails.

  python3 -I -B fork-kit/common/tests/alert.test.py
"""
import importlib.machinery, importlib.util, json, os, shutil, sys, tempfile, types, unittest

COMMON = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, COMMON)
import machine_file  # noqa: E402

# a made-up GitHub-style token, built at run time so the source holds no token-shaped string
FAKE_TOKEN = 'gh' + 'p_' + 'Example0Not0A0Real0Token0Value00'
# made up, in the form of GitHub's newer installation tokens: ghs_APPID_JWT, about 520 characters with two dots
LONG_TOKEN = 'gh' + 's_1234567_' + '.'.join(('eyJ' + 'hEad' * 8, 'eyJ' + 'b0-Dy' * 20, 's1_G-n' * 61 + 'zzzz'))


def load(source=None):
    path = os.path.join(COMMON, 'alert.py')
    if source is not None:
        mod = types.ModuleType('alert')
        exec(compile(source, path, 'exec'), mod.__dict__)
        return mod
    loader = importlib.machinery.SourceFileLoader('alert', path)
    spec = importlib.util.spec_from_loader('alert', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Alert(unittest.TestCase):
    alert = load()

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='alert-test-')
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        os.chmod(self.dir, 0o755)
        self.path = os.path.join(self.dir, 'machine.json')

    def write(self, content):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump(dict(content, version=1), f)
        os.chmod(self.path, 0o644)

    def read(self):
        return self.alert.read(path=self.path, owner_uid=os.getuid())

    def test_no_machine_file_or_no_section_is_no_channel(self):
        self.assertIsNone(self.read())                       # no file at all
        self.write({'update-policy': {}})
        self.assertIsNone(self.read())                       # a file without the section

    def test_a_section_is_read_with_its_defaults(self):
        self.write({'alert': {'command': ['/usr/local/bin/notify', '--topic', 'machine']}})
        self.assertEqual(self.read(), {'command': ['/usr/local/bin/notify', '--topic', 'machine'],
                                       'timeoutSeconds': 60, 'readsFiles': []})
        self.write({'alert': {'command': ['/usr/local/bin/notify'], 'timeoutSeconds': 120}})
        self.assertEqual(self.read()['timeoutSeconds'], 120)

    def test_a_broken_section_is_refused_never_taken_for_no_channel(self):
        for bad, words in (({}, '"command" is missing'), ({'command': []}, 'must name a program'),
                           ({'command': ['notify']}, 'absolute path'), ({'command': ['/x', 3]}, 'list of strings'),
                           ({'command': ['/x', 'a\0b']}, 'list of strings'),
                           ({'command': ['/x'], 'timeoutSeconds': 4}, 'from 5 to 120'),
                           ({'command': ['/x'], 'timeoutSeconds': 600}, 'from 5 to 120'),
                           ({'command': ['/x'], 'timeoutSeconds': True}, 'must be int'),
                           ({'command': ['/x'], 'retries': 2}, 'unknown key'),
                           ({'command': '/usr/local/bin/notify'}, 'must be list'),
                           ({'command': ['/usr/bin/notify', '--token', FAKE_TOKEN]}, 'token'),
                           ({'command': ['/usr/bin/curl', '-H', 'Authorization: Bearer ' + 'aB3' * 12]},
                            'root-only file'),
                           ({'command': ['/x'], 'readsFiles': ['key']}, 'absolute paths'),
                           ({'command': ['/x'], 'readsFiles': '/etc/key'}, 'must be list')):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError) as e:
                self.write({'alert': bad})
                self.read()
            self.assertIn(words, str(e.exception))
            self.assertIn(': alert', str(e.exception))         # names the file and the section

    def test_plain_arguments_are_fine(self):
        self.assertIsNone(self.alert.command_problem(
            ['/usr/local/bin/notify', '--topic', 'updates', 'https://ntfy.example/updates',
             '--key-file=/etc/notify/key', '--title=a-very-long-machine-name-that-is-not-a-token-01']))

    def test_the_environment_is_plain_and_names_the_kit_event_and_host(self):
        env = self.alert.environment('update-policy', 'drift')
        self.assertEqual(sorted(env), ['FORK_KIT_ALERT_EVENT', 'FORK_KIT_ALERT_HOST', 'FORK_KIT_ALERT_KIT', 'LANG',
                                       'PATH'])
        self.assertEqual((env['FORK_KIT_ALERT_KIT'], env['FORK_KIT_ALERT_EVENT']), ('update-policy', 'drift'))
        self.assertTrue(env['FORK_KIT_ALERT_HOST'])
        self.assertNotIn(':/home', env['PATH'])
        for bad in ('', 'Drift', 'drift now', 'drift\n', 'a' * 65, None):
            with self.subTest(event=bad), self.assertRaises(ValueError):
                self.alert.environment('update-policy', bad)

    def files(self, secret_mode):
        folder = os.path.dirname(self.path)
        program, secret = os.path.join(folder, 'notify'), os.path.join(folder, 'notify.key')
        for path, mode in ((program, 0o755), (secret, secret_mode)):
            with open(path, 'w', encoding='utf-8') as f:
                f.write('#!/bin/sh\n')
            os.chmod(path, mode)
        return {'command': [program], 'timeoutSeconds': 60, 'readsFiles': [secret]}, program, secret

    def test_a_user_run_kit_is_told_what_it_cannot_use(self):
        # update-policy runs as root and reads a root-only secret; a kit run by a user cannot, and must say so
        # before the alert it needs fails at 3 am.
        section, program, secret = self.files(0o600)
        self.assertEqual(self.alert.user_problems(section), [])
        denied = lambda path, mode: path != secret          # noqa: E731 - the secret is root's
        [problem] = self.alert.user_problems(section, access=denied, uid=1000)
        self.assertIn(f'{secret}: this user (uid 1000) cannot read it', problem)
        self.assertIn('owned by that user, mode 600', problem)
        [problem] = self.alert.user_problems(section, access=lambda path, mode: path != program, uid=1000)
        self.assertEqual(problem, f'{program}: this user (uid 1000) cannot run it')

    def test_an_installer_finds_a_root_only_secret_or_program(self):
        section, program, secret = self.files(0o600)
        me = os.getuid()
        [problem] = self.alert.root_only_problems(section, root_uid=me)
        self.assertIn(f'{secret}: only root can read it', problem)
        self.assertEqual(self.alert.root_only_problems(section, root_uid=me + 1), [])   # owned by the kit's user
        os.chmod(secret, 0o640)
        self.assertEqual(self.alert.root_only_problems(section, root_uid=me), [])       # a group can read it
        os.chmod(program, 0o700)
        self.assertEqual(self.alert.root_only_problems(section, root_uid=me), [f'{program}: only root can run it'])
        os.unlink(secret)
        self.assertIn(f'{secret}: No such file', self.alert.root_only_problems(section, root_uid=me + 1)[0])

    def test_the_example_machine_file_has_a_channel_that_parses(self):
        with open(os.path.join(COMMON, 'machine.example.json'), encoding='utf-8') as f:
            example = json.load(f)
        self.write({'alert': example['alert']})
        self.assertTrue(os.path.isabs(self.read()['command'][0]))

    def test_redact_masks_secrets_quoted_from_a_log_and_keeps_plain_words(self):
        a = self.alert
        self.assertEqual(a.redact(f'push {FAKE_TOKEN} refused'), 'push *** refused')
        self.assertEqual(a.redact(f'used {LONG_TOKEN}. See {LONG_TOKEN}/x.txt'), 'used ***. See ***/x.txt')
        self.assertEqual(a.redact('GH_TOKEN=abc123 make'), 'GH_TOKEN=*** make')
        self.assertEqual(a.redact('Authorization: Bearer abc.def'), 'Authorization: Bearer ***')
        self.assertEqual(a.redact('{"apiKey": "q1w2"}'), '{"apiKey": "***"}')
        self.assertEqual(a.redact('curl --api-key xyz -s'), 'curl --api-key *** -s')
        self.assertEqual(a.redact('clone https://me:pw@example.test/x'), 'clone https://me:***@example.test/x')
        for plain in ('Main process exited, code=exited, status=1/FAILURE', 'git@example.test: auth failed', ''):
            self.assertEqual(a.redact(plain), plain)


    def test_redact_masks_every_part_of_more_secret_shapes(self):
        a = self.alert
        b64 = 'dXNlcjpwYXNzd29yZA=='
        aws = 'AKIA' + 'IOSFODNN7EXAMPLE'
        cases = {
            'https://user:p@ss@host.test/x': ('p@ss', 'ss@host', 'https://user:***@host.test/x'),
            f'Authorization header Basic {b64}': (b64, None, f'Authorization header Basic ***'),
            'clone https://abcdef0123456789xyz@git.example/x.git': ('abcdef0123456789xyz', None,
                                                                    'clone https://***@git.example/x.git'),
            'mysql -u root -pHunter2secret db': ('Hunter2secret', None, 'mysql -u root -p*** db'),
            'x-api-key hunter2hunter2': ('hunter2hunter2', None, 'x-api-key ***'),
            f'aws key {aws} denied': (aws, None, 'aws key *** denied'),
        }
        for line, (secret, part, want) in cases.items():
            with self.subTest(line=line):
                got = a.redact(line)
                self.assertNotIn(secret, got)
                if part:
                    self.assertNotIn(part, got)
                self.assertEqual(got, want)
        for plain in ('basic auth failed for user bob', 'gcc -pthread -pipe x.c', 'api key missing'):
            self.assertEqual(a.redact(plain), plain)

MUTATIONS = {
    'a secret-looking name hides its value': (
        "    text = SECRET_VALUE_RE.sub(lambda m: m.group(1) + '***', text or '')", "    text = text or ''",
        'test_redact_masks_secrets_quoted_from_a_log_and_keeps_plain_words'),
    'token shapes are masked': (
        "        text = r.sub('***', text)", "        pass",
        'test_redact_masks_secrets_quoted_from_a_log_and_keeps_plain_words'),
    'no section is no channel': (
        "    return None if section is None else machine_file", "    return machine_file",
        'test_no_machine_file_or_no_section_is_no_channel'),
    'the section is checked': (
        "else machine_file.fields(section, SPEC, ", "else section or machine_file.fields(section, SPEC, ",
        'test_a_broken_section_is_refused_never_taken_for_no_channel'),
    'token-like arguments are refused': (
        "        if any(r.search(x) for r in TOKEN_RES):", "        if False:",
        'test_a_broken_section_is_refused_never_taken_for_no_channel'),
    'the program is an absolute path': (
        "    return None if os.path.isabs(value[0]) else", "    return None if True else",
        'test_a_broken_section_is_refused_never_taken_for_no_channel'),
    'a user is told the secret it cannot read': (
        "        if not access(path, os.R_OK):", "        if False:",
        'test_a_user_run_kit_is_told_what_it_cannot_use'),
    'a user is told the command it cannot run': (
        "    if not access(program, os.X_OK):", "    if False:",
        'test_a_user_run_kit_is_told_what_it_cannot_use'),
    'an installer finds a root-only file': (
        "        if st.st_uid == root_uid and not st.st_mode & bits:", "        if False:",
        'test_an_installer_finds_a_root_only_secret_or_program'),
    'the event is checked': (
        "    if not EVENT_RE.match(event or ''):", "    if False:",
        'test_the_environment_is_plain_and_names_the_kit_event_and_host'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        with open(os.path.join(COMMON, 'alert.py'), encoding='utf-8') as f:
            source = f.read()
        for rule, (text, broken, test) in MUTATIONS.items():
            with self.subTest(rule=rule):
                self.assertEqual(source.count(text), 1, f'the red check for {rule!r} no longer matches the code')
                cls = type('Broken', (Alert,), {'alert': load(source.replace(text, broken))})
                result = unittest.TestResult()
                cls(test).run(result)
                self.assertFalse(result.wasSuccessful(), f'{test} still passes with the rule {rule!r} broken')


if __name__ == '__main__':
    unittest.main(verbosity=2)
