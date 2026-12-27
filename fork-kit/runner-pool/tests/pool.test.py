"""runner-pool's pure parts, against the state a host can have: subuid/subgid files (missing, empty, old lines of
other tools, the slot's own exact line, a line that overlaps or differs, a job user's line), slot names (the
launcher's NAME rule, the user names that follow), the JOB_PATHS list the slot's views are built from, and the walls
the proof's job stand-in uses kept in step with the launcher's sandbox(). Everything that needs root (users, units,
the wipe, the scan, quarantine) is proven live by proof/runner-pool-proof.py.

  python3 -I -B fork-kit/runner-pool/tests/pool.test.py
"""
import inspect, os, re, sys, tempfile, unittest

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(KIT))
sys.path.insert(0, os.path.join(KIT, 'lib'))
import pool  # noqa: E402

LAUNCHER = os.path.join(REPO, '.github', 'scripts', 'fork-fleet-launch.sh')


def read(path):
    with open(path) as f:
        return f.read()


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)


def load_proof():
    import importlib.util
    spec = importlib.util.spec_from_file_location('proof', os.path.join(KIT, 'proof', 'runner-pool-proof.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Subids(unittest.TestCase):
    slot = pool.Slot('web-1')
    duid, juid = 1201, 1200
    start = pool.subid_start(1201)

    def check(self, text):
        return pool.check_subids(pool.parse_subids(text, 'subuid'), 'subuid', self.slot, self.juid, self.duid)

    def test_fresh_and_again(self):
        self.assertTrue(self.check(''))                           # a missing or empty file reads as ''
        self.assertTrue(self.check('alice:100000:65536\nci:165536:65536\n'))   # other tools' low ranges
        own = f'{self.slot.duser}:{self.start}:65536\n'
        self.assertFalse(self.check('alice:100000:65536\n' + own))  # runs again: the exact line is there, add nothing
        self.assertFalse(self.check(f'{self.duid}:{self.start}:65536\n'))   # by uid, as useradd may write it

    def test_refusals(self):
        own = f'{self.slot.duser}:{self.start}:65536\n'
        for what, text in [
            ('a job user line', f'{self.slot.user}:300000:65536\n'),
            ('a job uid line', f'{self.juid}:300000:65536\n'),
            ('the -d line, other range', f'{self.slot.duser}:{self.start + 1}:65536\n'),
            ('the -d line, other count', f'{self.slot.duser}:{self.start}:65535\n'),
            ('the -d line twice', own + own),
            ('someone overlaps the start', f'other:{self.start - 10}:11\n'),
            ('someone overlaps the end', f'other:{self.start + 65535}:5\n'),
            ('someone covers it all', 'other:100000:4000000000\n'),
        ]:
            with self.subTest(what), self.assertRaises(pool.PoolError):
                self.check(text)
        self.assertTrue(self.check(f'other:{self.start - 10}:10\nother2:{self.start + 65536}:9\n'))  # touching is fine

    def test_parse_is_strict(self):
        for bad in ('a:1', 'a:1:2:3', 'a :1:2', 'a:-1:2', 'a:1:x', ' a:1:2'):
            with self.subTest(bad), self.assertRaises(pool.PoolError):
                pool.parse_subids(bad + '\n', 'subuid')

    def test_blocks_never_meet(self):
        self.assertEqual(pool.subid_start(2) - pool.subid_start(1), pool.SUBID_COUNT)
        self.assertGreaterEqual(pool.subid_start(1), 1 << 30)
        self.assertLessEqual(pool.subid_start(pool.MAX_D_UID - 1) + pool.SUBID_COUNT, 1 << 32)
        for bad in (0, pool.MAX_D_UID):
            with self.assertRaises(pool.PoolError):
                pool.subid_start(bad)


class Names(unittest.TestCase):
    def test_slot_names(self):
        text = read(LAUNCHER)
        launcher = re.compile(re.search(r"^NAME='([^']+)'", text, re.M)[1])
        for ok in ('web-1', 'shop-frontend-12', 'a-0', 'x' * 22 + '-9999'):
            with self.subTest(ok):
                s = pool.Slot(ok)
                self.assertTrue(launcher.match(ok), 'a slot name the launcher would refuse')
                self.assertLessEqual(len(s.duser), 32)   # useradd's limit
                self.assertEqual((s.user, s.duser), (f'rp-{ok}', f'rp-{ok}-d'))
        for bad in ('web', 'Web-1', '-1', 'web-', 'web_1-1', 'x' * 23 + '-1', 'web-12345', '../x-1', 'web-1\n'):
            with self.subTest(bad), self.assertRaises(pool.PoolError):
                pool.Slot(bad)


class JobPaths(unittest.TestCase):
    def test_reads_the_list(self):
        """The launcher's own list: links stay links, paths that are there are bound at their real path, missing
        ones are skipped, and a list others can change is refused (in a sticky /var/tmp-like folder, a root-owned
        file still passes)."""
        if os.geteuid() != 0:
            # root_only wants root's files all the way up; as a user, only the refusal can be shown.
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, 'paths')
                write(p, '/usr\n')
                with self.assertRaises(pool.PoolError):
                    pool.read_job_paths(p)
            return
        with tempfile.TemporaryDirectory(dir='/run') as d:
            os.chmod(d, 0o755)
            p = os.path.join(d, 'paths')
            write(p, '# c\n/usr\n\n/no/such/path\n' + ('/bin\n' if os.path.islink('/bin') else ''))
            binds, links = pool.read_job_paths(p)
            self.assertIn(('/usr', os.path.realpath('/usr')), binds)
            self.assertNotIn('/no/such/path', [b for b, _ in binds] + [l for l, _ in links])
            if os.path.islink('/bin'):
                self.assertIn(('/bin', os.readlink('/bin')), links)
            write(p, '/usr/../etc\n')
            with self.assertRaises(pool.PoolError):
                pool.read_job_paths(p)
            os.chmod(p, 0o666)
            with self.assertRaises(pool.PoolError):
                pool.read_job_paths(p)

    def test_fleet_list_is_plain(self):
        """Every path of the fleet's real list parses (pool reads it, not the launcher's `paths` verb)."""
        text = read(os.path.join(REPO, '.github', 'scripts', 'fork-fleet-job-paths.txt'))
        paths = [x.strip() for x in text.split('\n') if x.strip() and not x.strip().startswith('#')]
        self.assertTrue(paths)
        for p in paths:
            self.assertTrue(pool.plain(p), p)


class Keys(unittest.TestCase):
    def test_findings(self):
        text = '\n'.join([
            '0a1b2c3d I--Q---     1 perm 3f010000  1201  1201 keyring   _uid.1201: 1',
            '0a1b2c3e I--Q---     1 perm 3f010000  1201  1201 keyring   _uid_ses.1201: empty',
            '0a1b2c3f I--Q---     1 perm 3f010000  1201  1201 keyring   _persistent.1201: empty',
            '0a1b2c40 I--Q---     2 perm 3f010000  1201  1201 user      rpproof: 6',
            '0a1b2c41 I--Q-R-     1 perm 3f010000  1201  1201 user      revoked: 6',
            '0a1b2c42 I--Q---     1 perm 3f010000  1202  1202 user      someone-else: 6',
            '0a1b2c43 I--Q---     1 perm 3f010000  1201  1201 keyring   _ses: 1',
        ])
        found = pool.key_findings(text, 1201)
        self.assertEqual(len(found), 3, found)
        self.assertTrue(any('_uid.1201' in f for f in found))
        self.assertTrue(any('_persistent' in f for f in found))
        self.assertTrue(any('rpproof' in f for f in found))
        self.assertEqual(pool.key_findings(text.replace('_uid.1201: 1', '_uid.1201: empty'), 1202),
                         ['user key someone-else of uid 1202'])


class Walls(unittest.TestCase):
    def test_proof_job_mirrors_the_launcher_sandbox(self):
        """The proof's job stand-in: the launcher's sandbox() walls, the file view (RootDirectory and its binds)
        aside. A wall added to or changed in the launcher fails this until the proof has it too."""
        text = read(LAUNCHER)
        body = re.search(r'^sandbox\(\) \{\n(.*?)^\}', text, re.M | re.S)[1]
        launcher = {}
        for m in re.finditer(r'-p "?([A-Za-z]+)=([^"\n]*?)"?(?= -p|\n|$)', body):
            launcher[m[1]] = m[2]
        proof = dict(load_proof().SANDBOX)
        skip = {'NetworkNamespacePath', 'BindReadOnlyPaths'}   # the proof's own netns; resolv.conf is in its view
        self.assertTrue(launcher)
        for k, v in launcher.items():
            if k in skip:
                continue
            with self.subTest(k):
                self.assertIn(k, proof)
                if '$' not in v:
                    self.assertEqual(proof[k], v)
        self.assertTrue(proof['IPAddressDeny'].startswith(pool.PRIVATE4))
        private4 = re.search(r'^PRIVATE4=\(([^)]*)\)', text, re.M)[1].split()
        self.assertEqual(pool.PRIVATE4.split(), private4)

    def test_slice_sets_each_property_once(self):
        """set-property writes one drop-in per property: a second IPAddressAllow= would replace the first."""
        names = [p.split('=')[0] for p in pool.slice_props(4096, 200, 4096)]
        self.assertEqual(len(names), len(set(names)), names)
        allow = dict(p.split('=', 1) for p in pool.slice_props(4096, 200, 4096))['IPAddressAllow'].split()
        self.assertEqual(sorted(allow), ['127.0.0.0/8', '::1/128'])   # Docker's networks: the helper unit only

    def test_slices_never_nest(self):
        """A dash is a slice level: no slot's slice may be another's, or its parent (a wipe kills the whole slice)."""
        names = [pool.Slot(n).slice(c) for n, c in (('a-1', 'b-c'), ('a-b-1', 'c'), ('web-1', 'x'), ('web-x-1-2', 'z'),
                                                    ('web-1', 'x-1'))]
        self.assertEqual(len(set(names)), len(names), names)
        for a in names:
            for b in names:
                self.assertFalse(b != a and b.startswith(a[:-len('.slice')] + '-'), (a, b))


class Delete(unittest.TestCase):
    def test_deep_tree_and_links(self):
        """A job can nest folders deeper than Python's stack; a link in the tree is removed, never followed. The stack
        is made small, not the tree deep: whatever stops this test, any tool can still delete what it leaves."""
        with tempfile.TemporaryDirectory() as tmp:
            keep = os.path.join(tmp, 'keep')
            os.mkdir(keep)
            write(os.path.join(keep, 'f'), 'x')
            top = os.path.join(tmp, 'job')
            os.mkdir(top)
            fd = os.open(top, os.O_RDONLY)
            for i in range(200):
                os.mkdir('d', dir_fd=fd)
                nfd = os.open('d', os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd = nfd
            os.symlink(keep, 'link', dir_fd=fd)
            os.mkdir('.rp-up-1', dir_fd=fd)
            os.close(fd)
            evidence, limit = [], sys.getrecursionlimit()
            sys.setrecursionlimit(len(inspect.stack(0)) + 100)
            try:
                pool.delete([top], evidence)
            finally:
                sys.setrecursionlimit(limit)
            self.assertEqual(evidence, [])
            self.assertFalse(os.path.lexists(top))
            self.assertEqual(read(os.path.join(keep, 'f')), 'x')


class Lock(unittest.TestCase):
    def test_one_verb_per_slot_never_waits(self):
        """A second verb on a busy slot is refused at once (a waiting wipe would deadlock a lease's); others go on."""
        run_, root_dir = pool.RUN, pool.root_dir
        with tempfile.TemporaryDirectory() as tmp:
            pool.RUN, pool.root_dir = tmp, lambda path, mode: os.makedirs(path, mode, exist_ok=True)
            try:
                fd = pool.slot_lock('rp-1')
                with self.assertRaisesRegex(pool.PoolError, 'busy'):
                    pool.slot_lock('rp-1')
                os.close(pool.slot_lock('rp-2'))
                os.close(fd)
                os.close(pool.slot_lock('rp-1'))
            finally:
                pool.RUN, pool.root_dir = run_, root_dir


if __name__ == '__main__':
    unittest.main()
