"""needrestart/zz-update-policy.conf: needrestart never restarts a service whose start job still runs (a running
oneshot), restarts running daemons as before, and keeps its defaults when systemd cannot be asked. The file is
loaded the way needrestart loads /etc/needrestart/conf.d/*.conf: by a copy of its loader under `use strict` and
`use warnings`, and, where needrestart is installed, by needrestart itself with its own needrestart.conf pointed at a
temporary conf.d. A fake systemctl first on PATH gives the answers. No root, no systemd.

  python3 -I -B fork-kit/update-policy/tests/needrestart.test.py
"""
import os, shutil, subprocess, tempfile, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF = os.path.join(KIT, 'needrestart', 'zz-update-policy.conf')
PERL = shutil.which('perl', path='/usr/bin:/bin')
TIMEOUT = shutil.which('timeout', path='/usr/bin:/bin')
CAT = shutil.which('cat', path='/usr/bin:/bin')
NEEDRESTART, NEEDRESTART_CONF = '/usr/sbin/needrestart', '/etc/needrestart/needrestart.conf'
CONF_D = '/etc/needrestart/conf.d'

# needrestart's own lines (needrestart.conf, 3.6): every conf.d/*.conf in name order, an error stops needrestart
COPY = '''use strict; use warnings;
our %%nrconf = (verbosity => 1, blacklist_rc => []);
foreach my $fn (sort <%s/*.conf>) {
    eval do { local(@ARGV, $/) = $fn; <>};
    die "Error parsing $fn: $@" if($@);
}
'''
# after the load: which of the names would needrestart leave out (its own test on blacklist_rc)
CHECK = '''foreach my $rc (qw(%s)) {
    print "$rc ", ((scalar grep { $rc =~ /$_/; } @{$nrconf{blacklist_rc}}) ? "left out" : "restarted"), "\\n";
}
exit 0;
'''
NAMES = ('upload.service', 'upload', 'job@a\\x2db.service', 'ssh.service', 'upload-2.service', 'my-upload.service',
         'keep-me.service', 'cron')
LISTED = ('upload.service             loaded activating start start Long upload (resumable)\n'
          'job@a\\x2db.service        loaded activating start start A templated job\n')


def loaders():
    """[(name, how to build the program file)]: the copy always; needrestart itself where it is installed."""
    out = [('copy of the loader', lambda conf_d: COPY % conf_d)]
    if os.access(NEEDRESTART, os.X_OK) and os.path.isfile(NEEDRESTART_CONF):
        with open(NEEDRESTART_CONF, encoding='utf-8') as f:
            real = f.read()
        if CONF_D in real:
            out.append(('needrestart', lambda conf_d: real.replace(CONF_D, conf_d)))
    return out


class Needrestart(unittest.TestCase):
    def setUp(self):
        if not PERL or not TIMEOUT or not CAT:
            self.skipTest('no perl, timeout or cat')
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.bin, self.conf_d = os.path.join(self.root, 'bin'), os.path.join(self.root, 'conf.d')
        os.makedirs(self.bin)
        os.makedirs(self.conf_d)
        os.symlink(TIMEOUT, os.path.join(self.bin, 'timeout'))
        shutil.copy(CONF, os.path.join(self.conf_d, 'zz-update-policy.conf'))
        with open(os.path.join(self.conf_d, 'aa-other.conf'), 'w') as f:     # someone's own entry, loaded before
            f.write('push(@{$nrconf{blacklist_rc}}, qr(^keep-me));\n')

    def systemctl(self, out, code=0):
        """A fake systemctl: records its arguments, prints OUT, exits with CODE. None: there is no systemctl."""
        path = os.path.join(self.bin, 'systemctl')
        if os.path.lexists(path):
            os.unlink(path)
        if out is None:
            return
        with open(os.path.join(self.root, 'out'), 'w') as f:
            f.write(out)
        with open(path, 'w') as f:
            f.write(f'#!/bin/sh\necho "$@" > {self.root}/args\n{CAT} {self.root}/out\necho noise >&2\nexit {code}\n')
        os.chmod(path, 0o755)

    def load(self, name, build):
        """{needrestart name: 'left out' | 'restarted'} after loading conf.d with LOADER; stderr must be empty."""
        program = os.path.join(self.root, 'program.pl')
        with open(program, 'w') as f:
            f.write(build(self.conf_d) + '\n' + CHECK % ' '.join(NAMES))
        cmd = [PERL, NEEDRESTART, '-c', program, '-b'] if name == 'needrestart' else [PERL, program]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                           env={'PATH': self.bin, 'LC_ALL': 'C'})
        self.assertEqual((r.returncode, r.stderr), (0, ''), name)
        return dict(line.split(' ', 1) for line in r.stdout.splitlines())

    def test_running_start_jobs_are_left_out_and_running_daemons_are_not(self):
        self.systemctl(LISTED)
        for name, build in loaders():
            with self.subTest(loader=name):
                got = self.load(name, build)
                self.assertEqual(got, {'upload.service': 'left out', 'upload': 'left out',
                                       'job@a\\x2db.service': 'left out', 'ssh.service': 'restarted',
                                       'upload-2.service': 'restarted', 'my-upload.service': 'restarted',
                                       'keep-me.service': 'left out', 'cron': 'restarted'})
                with open(os.path.join(self.root, 'args')) as f:
                    self.assertEqual(f.read().split(), ['list-units', '--type=service', '--state=activating',
                                                        '--plain', '--no-legend', '--no-pager'])

    def test_when_systemd_cannot_be_asked_needrestart_keeps_its_defaults(self):
        """A failed systemctl (its list may be cut short), none at all, or nothing starting: nothing is added,
        someone's own entries stay, and needrestart runs on without a word."""
        defaults = {n: 'left out' if n == 'keep-me.service' else 'restarted' for n in NAMES}
        for case, out, code in (('fails', LISTED, 1), ('missing', None, 0), ('nothing starting', '', 0)):
            self.systemctl(out, code)
            for name, build in loaders():
                with self.subTest(case=case, loader=name):
                    self.assertEqual(self.load(name, build), defaults)


class RedCheck(unittest.TestCase):
    """Each guard in the file: break it in a copy and show a test then fails."""
    MUTATIONS = {
        'a failed systemctl counts for nothing': ('close($units) or die', 'close($units)',
                                                  'test_when_systemd_cannot_be_asked_needrestart_keeps_its_defaults'),
        'only the whole name': ('qr/^\\Q$_\\E(?:\\.service)?$/', 'qr/\\Q$_\\E/',
                                'test_running_start_jobs_are_left_out_and_running_daemons_are_not'),
        'only starting services': ('--state=activating', '--state=active',
                                   'test_running_start_jobs_are_left_out_and_running_daemons_are_not'),
    }

    def test_each_guard_has_a_test_that_fails_without_it(self):
        with open(CONF, encoding='utf-8') as f:
            good = f.read()
        for rule, (text, broken, test) in self.MUTATIONS.items():
            with self.subTest(rule=rule):
                self.assertEqual(good.count(text), 1, rule)
                case = Needrestart(test)
                result = unittest.TestResult()
                real_setup = case.setUp

                def setup(case=case, real_setup=real_setup, text=text, broken=broken):
                    real_setup()
                    with open(os.path.join(case.conf_d, 'zz-update-policy.conf'), 'w') as f:
                        f.write(good.replace(text, broken))
                case.setUp = setup
                case.run(result)
                self.assertEqual(result.testsRun, 1)
                self.assertFalse(result.wasSuccessful() and not result.skipped, f'{test} still passes with {rule!r}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
