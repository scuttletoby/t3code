"""tmp-aside and tmp-trash: early in a boot the old /tmp goes aside in one rename and a new empty /tmp takes its
place, so the boot never waits for systemd-tmpfiles to delete it file by file; after the boot the trash is deleted
without following a link a user left in it. Refused once systemd-tmpfiles-setup ran; /tmp stays where it is when it
is or holds a mount point. On a fake root in a temporary folder: no root, no systemd.

  python3 -I -B fork-kit/update-policy/tests/tmpaside.test.py
"""
import os, shutil, stat, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402,F401  (puts the kit's lib, or UPDATE_POLICY_TEST_LIB, first on the path)
from updatepolicy import tmpaside  # noqa: E402


class TmpAside(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='update-policy-tmpaside-test-')
        self.addCleanup(shutil.rmtree, self.root)
        self.tmp = os.path.join(self.root, 'tmp')
        os.mkdir(self.tmp)
        os.chmod(self.tmp, 0o1777)
        self.trash = os.path.join(self.root, tmpaside.TRASH.lstrip('/'))
        self.lines = []

    def fill(self, n=50):
        for i in range(n):
            d = os.path.join(self.tmp, f'clone-{i}')
            os.makedirs(os.path.join(d, 'node_modules', 'x'))
            with open(os.path.join(d, 'node_modules', 'x', 'index.js'), 'w') as f:
                f.write('1')

    def aside(self, done=False, mounts=()):
        return tmpaside.aside(self.root, log=self.lines.append, done=lambda: done, mounts=list(mounts))

    def test_the_old_tmp_goes_aside_in_one_step_and_the_trash_is_deleted_after(self):
        self.fill()
        outside = os.path.join(self.root, 'outside')
        os.mkdir(outside)
        with open(os.path.join(outside, 'keep'), 'w') as f:
            f.write('keep')
        os.symlink(outside, os.path.join(self.tmp, 'link-out'))     # a link a user left: never followed
        self.assertEqual(self.aside(mounts=['/', '/home', '/tmpdata']), 0)
        self.assertEqual(os.listdir(self.tmp), [])                    # a new, empty /tmp
        self.assertEqual(stat.S_IMODE(os.stat(self.tmp).st_mode), 0o1777)
        [moved] = os.listdir(self.trash)
        self.assertEqual(len(os.listdir(os.path.join(self.trash, moved))), 51)
        self.assertIn('moved the old /tmp (51 entries at its top)', self.lines[-1])
        self.assertEqual(stat.S_IMODE(os.stat(self.trash).st_mode), 0o700)
        self.assertEqual(tmpaside.trash(self.root, log=self.lines.append), 0)
        self.assertEqual(os.listdir(self.trash), [])
        self.assertEqual(os.listdir(outside), ['keep'])
        self.assertEqual(tmpaside.trash(self.root, log=self.lines.append), 0)    # again: nothing there

    def test_refused_once_tmpfiles_ran_in_this_boot(self):
        self.fill(3)
        self.assertEqual(self.aside(done=True), 2)
        self.assertEqual(len(os.listdir(self.tmp)), 3)
        self.assertFalse(os.path.exists(self.trash))
        self.assertIn('refused', self.lines[-1])

    def test_left_in_place_when_tmp_is_or_holds_a_mount_point_is_empty_or_a_link(self):
        self.fill(3)
        for mounts in (['/', '/tmp'], ['/', '/tmp/snap-private-tmp/x']):
            self.assertEqual(self.aside(mounts=mounts), 0)
            self.assertEqual(len(os.listdir(self.tmp)), 3)
            self.assertIn('is a mount point', self.lines[-1])
        shutil.rmtree(self.tmp)
        os.mkdir(self.tmp)
        self.assertEqual(self.aside(), 0)
        self.assertIn('empty', self.lines[-1])
        os.rmdir(self.tmp)
        os.mkdir(os.path.join(self.root, 'real'))
        os.symlink(os.path.join(self.root, 'real'), self.tmp)
        self.assertEqual(self.aside(), 0)
        self.assertTrue(os.path.islink(self.tmp))
        self.assertFalse(os.path.exists(self.trash))

    def test_a_failed_rename_leaves_tmp_for_tmpfiles(self):
        self.fill(2)
        real = os.rename

        def cross_device(src, dst):
            raise OSError(18, 'Invalid cross-device link')
        tmpaside.os.rename = cross_device
        self.addCleanup(setattr, tmpaside.os, 'rename', real)
        self.assertEqual(self.aside(), 0)
        self.assertEqual(len(os.listdir(self.tmp)), 2)
        self.assertIn('systemd-tmpfiles empties it as before', self.lines[-1])


MUTATIONS = {
    'refused after tmpfiles': (
        'tmpaside', '    if done():\n', '    if False:\n', 'TmpAside.test_refused_once_tmpfiles_ran_in_this_boot'),
    'a mount point stays': (
        'tmpaside', "if p == '/tmp' or p.startswith('/tmp/')]", "if False]",
        'TmpAside.test_left_in_place_when_tmp_is_or_holds_a_mount_point_is_empty_or_a_link'),
    'a new tmp with the old mode': (
        'tmpaside', '        os.chmod(tmp, st.st_mode & 0o7777)\n', '',
        'TmpAside.test_the_old_tmp_goes_aside_in_one_step_and_the_trash_is_deleted_after'),
    'a failed rename leaves tmp': (
        'tmpaside', "        log(f'tmp-aside: /tmp left in place ({e}): systemd-tmpfiles empties it as before')\n"
        "        return 0\n", "        raise\n", 'TmpAside.test_a_failed_rename_leaves_tmp_for_tmpfiles'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        if os.environ.get(fixture.LIB_ENV):
            self.skipTest('a red check run')
        fixture.red_check(self, os.path.abspath(__file__), MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
