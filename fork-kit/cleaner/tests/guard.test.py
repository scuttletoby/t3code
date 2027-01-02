"""The cleaner's hard refusals (lib/cleaner/guard.py and the readers in facts.py): what is never deleted, whatever
a rule or the config says. Each test asks the guard about one path in a temporary folder. RedCheck breaks each
refusal in a copy of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/guard.test.py
"""
import fcntl, os, shutil, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402


class GuardCase(fx.Case):
    c = fx.load()

    def ask(self, path, kind='path', facts=None, **section):
        """The guard's answer for `path`, with its folder as the temp rule's root."""
        cfg = self.cfg(tmp={'root': os.path.dirname(path), 'patterns': {'*': 1}}, **section)
        return self.c.guard.refusal(cfg, self.facts(cfg, **(facts or {})), path, kind)

    def refused(self, path, code, detail=None, **kw):
        got = self.ask(path, **kw)
        self.assertIsNotNone(got, f'{path} may be deleted')
        self.assertEqual(got.code, code, got)
        if detail is not None:
            self.assertIn(detail, got.detail)

    def allowed(self, path, **kw):
        self.assertIsNone(self.ask(path, **kw))

    def folder(self, *parts):
        d = self.mkdir(*parts)
        self.file(os.path.join(d, 'data.bin'))
        return d


class MustKeep(GuardCase):
    def test_a_plain_folder_may_be_deleted(self):
        self.allowed(self.folder('tmp', 'scratch-1'))
        self.allowed(self.file(self.path('tmp', 'notes.txt')))

    def test_transcripts_sessions_and_t3_data_are_never_deleted(self):
        for inside in ('.claude/projects', '.claude-second/projects', '.codex/sessions', '.t3/userdata'):
            with self.subTest(must_keep=inside):
                kept = self.folder('home', *inside.split('/'))
                self.refused(kept, 'must keep')                                     # the folder itself
                self.refused(self.folder(kept, 'thread-1'), 'must keep')            # anything in it
        self.allowed(self.folder('home', '.t3', 'caches'))

    def test_the_agent_homes_are_kept_whole(self):
        # Codex keeps more than sessions: its thread database, archived sessions, logs, settings and login.
        for inside in ('.codex/state_5.sqlite', '.codex/archived_sessions', '.codex/log/codex-tui.log', '.codex/auth.json',
                       '.codex-second/history.jsonl', '.claude/todos', '.claude-second/settings.json', '.claude/cache'):
            with self.subTest(must_keep=inside):
                self.refused(self.file(self.path('home', *inside.split('/'))), 'must keep')

    def test_a_must_keep_path_written_through_a_link(self):
        real = self.folder('data', 'realdata', 'ledger')
        os.symlink(self.path('data', 'realdata'), self.path('data', 'linked'))
        more = [self.path('data', 'linked', 'ledger')]
        self.allowed(real)
        self.refused(real, 'must keep', mustKeep=more)                          # the folder the link leads to
        self.refused(self.path('data', 'realdata'), 'must keep', mustKeep=more)

    def test_a_log_archive_and_repair_backups_are_never_deleted_wherever_they_are(self):
        for name in ('repair-backups', 't3-log-archive', 'log-archive'):
            with self.subTest(name=name):
                self.refused(self.folder('tmp', 'a', name), 'must keep')
                self.refused(self.folder('tmp', 'b', name, '2026-11'), 'must keep')
                self.folder('tmp', 'c-' + name, 'deep', 'er', name)
                self.refused(self.path('tmp', 'c-' + name), 'must keep', name)

    def test_the_config_adds_to_the_list(self):
        mine = self.folder('home', 'books', 'ledger')
        elsewhere = self.folder('data', 'x', 'books-2026')
        holder = self.path('data', 'x')
        for path in (mine, elsewhere, holder):
            self.allowed(path)
        more = ['~/books/ledger', self.path('data', 'x', 'books-*')]
        self.refused(mine, 'must keep', mustKeep=more)
        self.refused(elsewhere, 'must keep', mustKeep=more)
        self.refused(self.folder('home', 'books', 'ledger', 'q3'), 'must keep', mustKeep=more)       # anything in it
        self.refused(holder, 'must keep', mustKeep=more)                                    # a folder that holds it
        self.allowed(self.folder('data', 'y'), mustKeep=more)

    def test_the_config_cannot_take_anything_off_the_list(self):
        kept = self.folder('home', '.codex', 'sessions')
        for more in ([], ['~/other']):
            self.refused(kept, 'must keep', mustKeep=more)
            cfg = self.cfg(mustKeep=more)
            for built_in in self.c.config.MUST_KEEP:
                self.assertIn(built_in, cfg.must_keep_text)
            self.assertEqual(cfg.must_keep_names[:len(self.c.config.MUST_KEEP_NAMES)], self.c.config.MUST_KEEP_NAMES)
        for key in ('mustKeepNot', 'allow', 'mayDelete', 'mustKeepNames'):
            with self.assertRaises(machine_file.MachineFileError):
                self.cfg(**{key: ['~/.codex/sessions']})

    def test_t3_development_data_and_other_agent_tools_are_kept(self):
        for inside in ('.t3/dev/state.sqlite', '.t3-second/dev/logs/server.log', '.gemini/tmp/chats/session.json',
                       '.config/opencode/opencode.json', '.local/share/opencode/storage/session/1.json',
                       '.aider.tags.cache.v4/cache.db', '.cursor/chats/1.json', '.continue/sessions/1.json', '.qwen/settings.json',
                       '.local/share/goose/sessions/1.jsonl', '.copilot/history.json'):
            with self.subTest(must_keep=inside):
                self.refused(self.file(self.path('home', *inside.split('/'))), 'must keep')
        self.allowed(self.folder('home', '.t3', 'caches'))
        self.allowed(self.folder('home', '.config', 'other-tool'))


class InUse(GuardCase):
    def proc(self, processes, me=100, locks='', sockets=()):
        root = self.fake_proc({100: {'cwd': '/'}, **processes}, locks, sockets)
        return {'processes': lambda: self.c.facts.read_processes(root, me)}

    def test_a_process_using_it_keeps_it(self):
        d = self.folder('tmp', 'job-1')
        inner = os.path.join(d, 'data.bin')
        for how, process in {
            'working folder': {'cwd': d}, 'working folder below': {'cwd': self.mkdir('tmp', 'job-1', 'sub')},
            'root folder': {'root': d}, 'program': {'exe': os.path.join(d, 'tool')}, 'open file': {'fd': [inner]},
            'open deleted file': {'fd': [inner + ' (deleted)']}, 'mapped file': {'maps': [inner]},
            'command line': {'cmdline': ['server', '--data', d]},
            'command line option': {'cmdline': ['server', f'--data={d}/x.db']},
            'command line text': {'cmdline': ['sh', '-c', f'cd {d}; ./run']},
        }.items():
            with self.subTest(how=how):
                self.refused(d, 'in use', facts=self.proc({200: process}))
        spaced = self.folder('tmp', 'job with space')
        self.refused(spaced, 'in use', facts=self.proc({200: {'cmdline': ['server', os.path.join(spaced, 'db')]}}))

    def test_a_path_with_spaces_inside_command_text(self):
        spaced = self.folder('tmp', 'my dir')
        for text in (f'cd "{spaced}" && ./run', f"cd '{spaced}/sub'; ./run", f'cd {spaced.replace(" ", "\\ ")} && make',
                     f'tar -C "{spaced}" -c .', f'X={spaced}/out make'):
            with self.subTest(text=text):
                self.refused(spaced, 'in use', facts=self.proc({200: {'cmdline': ['sh', '-c', text]}}))
        for text in (f'cd "{spaced}-2" && ./run', f'cd "{spaced}x"', f'cd "/elsewhere{spaced}"'):
            with self.subTest(neighbour=text):
                self.allowed(spaced, facts=self.proc({200: {'cmdline': ['sh', '-c', text]}}))

    def test_a_socket_a_process_listens_on_keeps_it(self):
        d = self.folder('tmp', 'job-1')
        self.refused(d, 'in use', facts=self.proc({}, sockets=[os.path.join(d, 'run', 'agent.sock')]))
        self.allowed(d, facts=self.proc({}, sockets=[d + '-other/agent.sock', '@' + d]))

    def test_a_process_using_a_neighbour_does_not(self):
        d = self.folder('tmp', 'job-1')
        other = self.folder('tmp', 'job-10')
        facts = self.proc({200: {'cwd': other, 'fd': [os.path.join(other, 'data.bin')],
                                 'cmdline': ['server', other, f'--log={d}.log']}})
        self.allowed(d, facts=facts)
        self.refused(other, 'in use', facts=facts)

    def test_the_real_process_list_sees_an_open_file_and_a_held_lock(self):
        d = self.folder('tmp', 'job-1')
        live = {'processes': self.c.facts.read_processes}
        self.allowed(d, facts=live)
        with open(os.path.join(d, 'data.bin')) as f:
            self.refused(d, 'in use', facts=live)
            fcntl.flock(f, fcntl.LOCK_EX)
            locks = self.c.facts.read_processes().locks
            self.assertIn(os.fstat(f.fileno()).st_ino, locks)
        self.allowed(d, facts=live)

    def test_a_held_lock_inside_keeps_it(self):
        d = self.folder('tmp', 'job-1')
        ino = os.stat(os.path.join(d, 'data.bin')).st_ino
        self.refused(d, 'in use', 'lock', facts=self.proc({}, locks=f'1: FLOCK  ADVISORY  WRITE 200 08:01:{ino} 0 EOF\n'))
        self.allowed(d, facts=self.proc({}, locks=f'1: FLOCK  ADVISORY  WRITE 200 08:01:{ino + 100000} 0 EOF\n'))

    def test_a_held_lock_on_a_file_keeps_it(self):
        f = self.file(self.path('tmp', 'cache.db'))
        ino = os.stat(f).st_ino
        self.refused(f, 'in use', 'lock', facts=self.proc({}, locks=f'1: POSIX  ADVISORY  WRITE 200 08:01:{ino} 0 EOF\n'))
        self.allowed(f, facts=self.proc({}, locks=f'1: POSIX  ADVISORY  WRITE 200 08:01:{ino + 100000} 0 EOF\n'))

    def test_an_open_file_that_was_deleted_keeps_the_file_it_names(self):
        f = self.file(self.path('tmp', 'cache.db'))
        self.refused(f, 'in use', facts=self.proc({200: {'fd': [f + ' (deleted)']}}))

    def test_no_process_list_means_keep(self):
        d = self.folder('tmp', 'job-1')
        missing = {'processes': lambda: self.c.facts.read_processes(self.path('no-proc'), 100)}
        self.refused(d, 'could not read', 'process list', facts=missing)
        self.refused(d, 'could not read', 'process list', facts=self.proc({}, me=4242))      # not even ourselves
        proc = self.proc({})
        os.unlink(self.path('proc', 'locks'))
        self.refused(d, 'could not read', 'process list', facts=proc)
        proc = self.proc({})
        os.unlink(self.path('proc', 'net', 'unix'))
        self.refused(d, 'could not read', 'process list', facts=proc)

    def units(self, text):
        d = self.mkdir('units')
        self.file(os.path.join(d, 'job.service'), text)
        return {'units': lambda: self.c.facts.read_units([d, self.path('no-such-units')])}

    def test_a_systemd_unit_that_names_it_keeps_it(self):
        d = self.folder('tmp', 'job-1')
        self.refused(d, 'in use', 'systemd unit', facts=self.units(f'[Service]\nExecStart={d}/bin/run --fast\n'))
        self.refused(d, 'in use', 'systemd unit', facts=self.units(f'[Service]\nWorkingDirectory={d}\n'))
        self.allowed(d, facts=self.units(f'[Service]\nExecStart={d}-other/bin/run\nWorkingDirectory={self.tmp}\n'))

    @unittest.skipIf(os.getuid() == 0, 'root reads every file')
    def test_an_unreadable_unit_means_keep(self):
        d = self.folder('tmp', 'job-1')
        facts = self.units('[Service]\n')
        os.chmod(self.path('units', 'job.service'), 0)
        self.refused(d, 'could not read', 'systemd unit', facts=facts)

    def test_a_keep_file_keeps_it_and_gives_the_reason(self):
        d = self.folder('tmp', 'job-1')
        self.file(os.path.join(d, 'KEEP'), 'bench data for the open bug\nsecond line\n')
        self.refused(d, 'KEEP file', 'bench data for the open bug')
        self.file(os.path.join(d, 'KEEP'), '')
        self.refused(d, 'KEEP file', 'no reason given')

    def test_a_keep_file_deep_inside_keeps_the_whole_entry(self):
        d = self.folder('tmp', 'job-1')
        self.file(os.path.join(d, 'results', 'run-3', 'KEEP'), 'the numbers for the report\n')
        self.refused(d, 'KEEP file', 'the numbers for the report (results/run-3/KEEP)')
        self.folder('tmp', 'job-2')
        os.symlink('/nowhere', self.path('tmp', 'job-2', 'KEEP'))
        self.refused(self.path('tmp', 'job-2'), 'KEEP file', 'no reason given')         # a link named KEEP counts too

    def test_a_lock_file_is_never_deleted(self):
        for name in ('build.lock', 'LOCK', '.lock', 'db.lck'):
            with self.subTest(name=name):
                self.refused(self.file(self.path('tmp', name)), 'lock file')


class PathSafety(GuardCase):
    def test_only_what_is_directly_in_a_configured_root(self):
        d = self.folder('tmp', 'job-1')
        cfg = self.tmp_cfg()
        facts = self.facts(cfg)
        self.assertIsNone(self.c.guard.refusal(cfg, facts, d, 'path'))
        for path in (self.tmp, os.path.dirname(self.tmp), os.path.join(d, 'data.bin'), self.folder('elsewhere'),
                     self.tmp + '/', os.path.join(self.tmp, 'x', '..', 'job-1'), 'job-1', '/'):
            with self.subTest(path=path):
                self.assertEqual(self.c.guard.refusal(cfg, facts, path, 'path').code, 'not in a configured root')

    def test_a_symbolic_link_is_never_followed(self):
        target = self.folder('real')
        link = self.path('tmp', 'link')
        os.symlink(target, link)
        self.refused(link, 'symbolic link')
        os.symlink(self.tmp, self.path('tmp-link'))
        self.folder('tmp', 'job-1')
        self.refused(self.path('tmp-link', 'job-1'), 'symbolic link')
        self.allowed(self.path('tmp', 'job-1'))

    def test_another_filesystem(self):
        d = self.folder('tmp', 'job-1')
        sub = self.folder('tmp', 'job-2', 'mounted')
        real = self.c.guard.device
        for other in (d, sub):
            with mock.patch.object(self.c.guard, 'device', lambda st, ino=os.lstat(other).st_ino: -1 if st.st_ino == ino else real(st)):
                self.refused(d if other == d else os.path.dirname(sub), 'another filesystem')
        self.allowed(d)

    def test_a_device_inside(self):
        d = self.folder('tmp', 'job-1')
        ino = os.lstat(os.path.join(d, 'data.bin')).st_ino
        with mock.patch.object(self.c.guard, 'is_device', lambda st: st.st_ino == ino):
            self.refused(d, 'not a file or folder', 'data.bin is a device')

    def test_a_bind_mount_inside(self):
        """A bind mount of a folder on the same filesystem has the same device number: the mount list shows it."""
        d = self.folder('tmp', 'job-1')
        neighbour = self.folder('tmp', 'job-10')
        for point in (os.path.join(d, 'mnt'), os.path.join(d, 'a', 'b'), d):
            with self.subTest(point=point):
                self.mount_points = {'/', self.tmp, point}
                self.refused(d, 'another filesystem', 'mount point')
                self.allowed(neighbour)
        self.mount_points = {'/', self.tmp, os.path.dirname(self.tmp)}
        self.allowed(d)

        def unreadable():
            raise self.c.facts.Unreadable('/proc/self/mountinfo: Permission denied')
        self.refused(d, 'could not read', 'mount list', facts={'mounts': unreadable})

    def test_the_mount_list_is_read_with_its_escapes(self):
        info = self.file(self.path('mountinfo'), ''.join(line + '\n' for line in (
            '22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw',
            r'90 22 8:1 /home/u/src /tmp/job\0401/mnt rw,relatime shared:1 - ext4 /dev/sda1 rw',
            r'91 22 0:50 / /tmp/tab\011and\134slash rw - tmpfs tmpfs rw',
            '92 22 0:51 / /run/user/1000 rw,nosuid master:3 propagate_from:2 - tmpfs tmpfs rw')))
        self.assertEqual(self.c.facts.read_mounts(info, proc=None).points,
                         {'/', '/tmp/job 1/mnt', '/tmp/tab\tand\\slash', '/run/user/1000'})
        self.assertIn('/', self.c.facts.read_mounts().points)                    # the real list
        for text in ('22 1 8:1 / / rw\n', '90 22 8:1 / /tmp/x rw - ext4 /dev/sda1 rw\n'):
            with self.subTest(text=text), self.assertRaises(self.c.facts.Unreadable):
                self.c.facts.read_mounts(self.file(self.path('mountinfo'), text))
        with self.assertRaises(self.c.facts.Unreadable):
            self.c.facts.read_mounts(self.path('no-such-mountinfo'))

    def test_whole_btrfs_subvolumes_are_read_from_the_mount_list(self):
        """#604: a mount whose root is its own `subvol=` shows a whole btrfs subvolume; a part of one, a subvolume
        of another filesystem kind, or a line without `subvol=` is not whole. A name with a space or a comma is
        written escaped."""
        info = self.file(self.path('mountinfo'), ''.join(line + '\n' for line in (
            '22 1 0:31 /@ / rw,relatime shared:1 - btrfs /dev/sda2 rw,space_cache=v2,subvolid=256,subvol=/@',
            '23 22 0:31 /@home /home rw,relatime shared:2 - btrfs /dev/sda2 rw,subvolid=257,subvol=/@home',
            '24 22 0:31 /@home/u/src /srv/src rw,relatime shared:2 - btrfs /dev/sda2 rw,subvolid=257,subvol=/@home',
            r'25 22 0:31 /@my\040data /data rw - btrfs /dev/sda2 rw,subvolid=258,subvol=/@my\040data',
            r'26 22 0:31 /@a\054b /ab rw - btrfs /dev/sda2 rw,subvolid=259,subvol=/@a\054b',
            '27 22 8:1 /srv /srv/old rw - ext4 /dev/sdb1 rw,subvol=/srv',
            '28 22 0:32 /@x /x rw - btrfs /dev/sdc1 rw,subvolid=5')))
        got = self.c.facts.read_mounts(info, proc=None)
        self.assertEqual(got.whole, {('0:31', '/@'), ('0:31', '/@home'), ('0:31', '/@my data'), ('0:31', '/@a,b')})
        self.assertEqual(self.c.facts.Mounts().whole, set())

    def test_the_mount_holding_a_path_and_where_a_folder_of_a_filesystem_is_shown(self):
        """#604: `holding` is the deepest mount, the last one on a mount point (it hides those before);
        `shown_at` is every place a folder of a filesystem is seen, not where another mount hides it."""
        mounts = self.c.facts.Mounts(lines=[
            ('/', '8:1', '/'), ('/srv/view', '8:9', '/data'), ('/mnt/disk', '8:9', '/'),
            ('/mnt/other', '8:9', '/data/deeper'), ('/mnt/hidden', '8:9', '/'), ('/mnt/hidden', '8:10', '/')])
        self.assertEqual(mounts.holding('/srv/view/a'), ('/srv/view', '8:9', '/data'))
        self.assertEqual(mounts.holding('/srv/viewer'), ('/', '8:1', '/'))
        self.assertEqual(mounts.holding('/mnt/hidden/x'), ('/mnt/hidden', '8:10', '/'))
        self.assertIsNone(self.c.facts.Mounts(lines=[('/srv', '8:1', '/')]).holding('/home'))
        self.assertEqual(mounts.shown_at('8:9', '/'), ['/mnt/disk'])
        self.assertEqual(mounts.shown_at('8:9', '/data'), ['/mnt/disk/data', '/srv/view'])
        self.assertEqual(mounts.shown_at('8:9', '/data/deeper/x'),
                         ['/mnt/disk/data/deeper/x', '/mnt/other/x', '/srv/view/deeper/x'])
        self.assertEqual(mounts.shown_at('8:7', '/'), [])

    def test_the_mount_on_top_is_found_by_mount_ids(self):
        """#620: with mount ids, `holding` walks from the mount on `/` the way the kernel does. A mount placed
        beneath another (listed later, sits under it) or one moved onto a point (listed early, sits on top) is read
        where it really is; a mount on a deeper point that a later mount above it covers is not used; a list whose
        ids do not give one answer gives None (not knowing). Without ids, the last listed on a point counts."""
        lines = [('/', '8:1', '/'), ('/srv/a', '8:9', '/'), ('/srv/a', '8:10', '/'), ('/x/fs', '8:11', '/'),
                 ('/x', '0:40', '/')]
        old = self.c.facts.Mounts(lines=lines)
        self.assertEqual(old.holding('/srv/a/f'), ('/srv/a', '8:10', '/'))
        self.assertEqual(old.holding('/x/fs/f'), ('/x/fs', '8:11', '/'))
        plain = self.c.facts.Mounts(lines=lines, ids=[(1, 0), (2, 1), (3, 2), (4, 1), (5, 1)])
        self.assertEqual(plain.holding('/srv/a/f'), ('/srv/a', '8:10', '/'))
        self.assertEqual(plain.holding('/x/fs/f'), ('/x', '0:40', '/'))         # /x covers the mount on /x/fs
        self.assertEqual(plain.holding('/srv/b'), ('/', '8:1', '/'))
        self.assertEqual(plain.shown_at('8:11', '/'), [])
        beneath = self.c.facts.Mounts(lines=lines, ids=[(1, 0), (2, 3), (3, 1), (4, 1), (5, 1)])
        self.assertEqual(beneath.holding('/srv/a/f'), ('/srv/a', '8:9', '/'))
        self.assertEqual(beneath.shown_at('8:10', '/'), [])
        self.assertEqual(beneath.shown_at('8:9', '/'), ['/srv/a'])
        stacked_root = self.c.facts.Mounts(lines=[('/', '8:1', '/'), ('/', '8:2', '/')], ids=[(7, 7), (8, 7)])
        self.assertEqual(stacked_root.holding('/a'), ('/', '8:2', '/'))
        for name, ids in (('two on one point on one mount', [(1, 0), (2, 1), (3, 1), (4, 1), (5, 1)]),
                          ('a loop', [(1, 0), (2, 3), (3, 2), (4, 1), (5, 1)]),
                          ('a parent not in the list', [(1, 0), (2, 1), (3, 9), (4, 1), (5, 1)])):
            with self.subTest(name=name):
                mounts = self.c.facts.Mounts(lines=lines, ids=ids)
                self.assertIsNone(mounts.holding('/srv/a/f'))
                self.assertEqual(mounts.shown_at('8:9', '/'), [])
                self.assertEqual(mounts.holding('/srv/b'), ('/', '8:1', '/'))        # not on the way: still known
        two_tops = self.c.facts.Mounts(lines=[('/', '8:1', '/'), ('/', '8:2', '/')], ids=[(1, 0), (2, 0)])
        twice = self.c.facts.Mounts(lines=lines, ids=[(1, 0), (2, 1), (2, 2), (4, 1), (5, 1)])
        for mounts in (two_tops, twice):
            self.assertIsNone(mounts.holding('/a'))
        with self.assertRaises(ValueError):
            self.c.facts.Mounts(lines=lines, ids=[(1, 0)])

    def test_mount_ids_are_read_from_the_mount_list(self):
        """#620: the mount id and the parent id of each line; a line without numbers there is not a list it can use."""
        info = self.file(self.path('mountinfo'), ''.join(line + '\n' for line in (
            '22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw',
            '90 22 8:9 / /srv/a rw - ext4 /dev/sdb1 rw',
            '80 90 8:10 / /srv/a rw - ext4 /dev/sdc1 rw',
            '91 80 0:50 / /srv/a rw - tmpfs tmpfs rw')))
        got = self.c.facts.read_mounts(info, proc=None)
        self.assertEqual(got.ids, [(22, 1), (90, 22), (80, 90), (91, 80)])
        self.assertEqual(got.holding('/srv/a/x'), ('/srv/a', '0:50', '/'))
        real = self.c.facts.read_mounts()
        self.assertEqual(len(real.ids), len(real.lines))
        self.assertEqual(real.holding('/'), self.c.facts.Mounts(lines=real.lines).holding('/'))   # this machine
        with self.assertRaises(self.c.facts.Unreadable):
            self.c.facts.read_mounts(self.file(self.path('mountinfo'), 'x 1 8:1 / / rw - ext4 /dev/sda1 rw\n'), proc=None)

    def test_filesystem_types_are_read_from_the_mount_list(self):
        """#624: the type of each line (after the "-"), unescaped; the cleaner's own list without a type on a line
        is a list it cannot use. Only the real list is the cleaner's own: the mount check against the kernel is
        made for that one only."""
        info = self.file(self.path('mountinfo'), ''.join(line + '\n' for line in (
            '22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw',
            '90 22 0:40 / /srv/a rw shared:2 - overlay overlay rw,lowerdir=/l,upperdir=/u,workdir=/w',
            r'91 22 0:41 / /srv/b rw - fuse.bind\040fs /src rw')))
        got = self.c.facts.read_mounts(info, proc=None)
        self.assertEqual(got.types, ['ext4', 'overlay', 'fuse.bind fs'])
        self.assertFalse(got.own)
        index = got.held('/srv/a/x')
        self.assertEqual((got.type_of(index), got.id_of(index)), ('overlay', 90))
        self.assertEqual(self.c.facts.Mounts(lines=got.lines).type_of(index), None)
        with self.assertRaises(ValueError):
            self.c.facts.Mounts(lines=got.lines, types=['ext4'])
        real = self.c.facts.read_mounts()
        self.assertTrue(real.own)
        self.assertEqual(len(real.types), len(real.lines))
        self.assertTrue(all(real.types))
        with self.assertRaises(self.c.facts.Unreadable):
            self.c.facts.read_mounts(self.file(self.path('mountinfo'),
                                               '22 1 8:1 / / rw a:1 b:2 c:3 -\n'), proc=None)
        with self.assertRaises(self.c.facts.Unreadable):
            self.c.facts.read_mounts(self.file(self.path('mountinfo'), '22 1 8:1 / / rw a:1 b:2 -  x\n'), proc=None)

    def test_the_mount_id_of_an_open_folder(self):
        """#624: the kernel names the mount an open folder is on (mnt_id in fdinfo); no answer raises."""
        fd = os.open(self.dir, os.O_PATH | os.O_DIRECTORY)
        try:
            got = self.c.facts.mount_id_of(fd)
            real = self.c.facts.read_mounts()
            self.assertIn(got, [one for one, _ in real.ids])
            self.assertEqual(got, real.id_of(real.held(os.path.realpath(self.dir))))
            proc = self.path('proc')
            for text in (None, 'pos:\t0\nflags:\t010000000\n', 'mnt_id:\tx\n'):
                with self.subTest(text=text), self.assertRaises(self.c.facts.Unreadable):
                    if text is not None:
                        self.file(os.path.join(proc, 'self', 'fdinfo', str(fd)), text)
                    self.c.facts.mount_id_of(fd, proc)
            self.file(os.path.join(proc, 'self', 'fdinfo', str(fd)), 'pos:\t0\nmnt_id:\t31\n')
            self.assertEqual(self.c.facts.mount_id_of(fd, proc), 31)
            # Only a whole line `mnt_id: <number>` counts: not a longer name that ends in it, not a number with
            # more after it.
            self.file(os.path.join(proc, 'self', 'fdinfo', str(fd)), 'pos:\t0\nino_mnt_id:\t7\nmnt_id:\t31\n')
            self.assertEqual(self.c.facts.mount_id_of(fd, proc), 31)
            self.file(os.path.join(proc, 'self', 'fdinfo', str(fd)), 'pos:\t0\nmnt_id:\t31x\n')
            with self.assertRaises(self.c.facts.Unreadable):
                self.c.facts.mount_id_of(fd, proc)
        finally:
            os.close(fd)

    def test_the_mount_list_read_again(self):
        """#624: `own_mounts` reads this process's own list again with its ids and types, as `read_mounts` does,
        for the check at the end of the walk above a folder: the same lines for the same folders when nothing changed."""
        real, again = self.c.facts.read_mounts(), self.c.facts.own_mounts()
        self.assertTrue(again.own)
        here = os.path.realpath(self.dir)
        for of in ('/', here):      # the lines that hold them (other lines may come and go meanwhile)
            i, j = again.held(of), real.held(of)
            self.assertEqual((again.lines[i], again.ids[i], again.type_of(i)), (real.lines[j], real.ids[j], real.type_of(j)))
        with self.assertRaises(self.c.facts.Unreadable):
            self.c.facts.own_mounts(self.path('gone'))

    def test_another_owner(self):
        d = self.folder('tmp', 'job-1')
        inner = self.file(self.path('tmp', 'job-2', 'deep', 'theirs.bin'))
        real = self.c.guard.owner
        for other, candidate in ((d, d), (inner, self.path('tmp', 'job-2'))):
            with mock.patch.object(self.c.guard, 'owner', lambda st, ino=os.lstat(other).st_ino: 1 if st.st_ino == ino else real(st)):
                self.refused(candidate, 'another owner')
        self.allowed(d)

    def test_credential_looking_names(self):
        for name in ('.env', '.env.local', 'prod.env', 'id_rsa', 'id_ed25519.pub', 'server.pem', 'signing.key',
                     'api-token.txt', 'credentials.json', 'db-password', 'client_secret.json', '.netrc', 'store.p12'):
            with self.subTest(name=name):
                self.refused(self.file(self.path('tmp', name)), 'credential name')
                self.file(self.path('tmp', 'holds-' + name, 'a', 'b', name))
                self.refused(self.path('tmp', 'holds-' + name), 'credential name', name)
        self.allowed(self.file(self.path('tmp', 'notes.txt')))

    def test_only_plain_files_and_folders(self):
        fifo = self.path('tmp', 'pipe')
        os.mkfifo(fifo)
        self.refused(fifo, 'not a file or folder')
        self.refused(self.path('tmp', 'gone'), 'could not read')

    @unittest.skipIf(os.getuid() == 0, 'root reads every folder')
    def test_a_folder_it_cannot_read_means_keep(self):
        d = self.folder('tmp', 'job-1')
        os.chmod(self.folder('tmp', 'job-1', 'closed'), 0)
        self.refused(d, 'could not read')

    def test_the_source_of_a_bind_mount_is_kept(self):
        """A folder a container or a sandbox shows through a bind mount: the mount is in another mount namespace,
        and only its source (device and folder of that filesystem) says it is this one."""
        d = self.folder('tmp', 'job-1')
        neighbour = self.folder('tmp', 'job-10')
        st = os.lstat(d)
        dev = f'{os.major(st.st_dev)}:{os.minor(st.st_dev)}'
        self.mount_lines = [('/', dev, '/')]
        for source in (d, os.path.join(d, 'deep', 'er')):
            with self.subTest(source=source):
                self.bind_sources = {(dev, source)}
                self.refused(d, 'in use', 'bind mount')
                self.allowed(neighbour)
        self.bind_sources = {('0:999', d)}                            # another filesystem's folder of that name
        self.allowed(d)
        # The filesystem is mounted at self.tmp, showing its folder /export: the source names it from there.
        self.mount_lines = [('/', '0:998', '/'), (self.tmp, dev, '/export')]
        self.bind_sources = {(dev, '/export/job-1/data')}
        self.refused(d, 'in use', '/export/job-1/data')
        self.allowed(neighbour)

    def test_bind_mount_sources_are_read_from_every_mount_namespace_it_can_read(self):
        own = '22 1 8:1 / / rw shared:1 - ext4 /dev/sda1 rw\n'
        info = self.file(self.path('mountinfo'), own + '30 22 8:1 /srv/own /mnt/own rw - ext4 /dev/sda1 rw\n')
        proc = self.mkdir('fakeproc')
        for pid, space, line in (('10', 'mnt:[1]', '40 22 8:1 /home/u/tmp/job-1 /work rw - ext4 /dev/sda1 rw'),
                                 ('11', 'mnt:[1]', '41 22 8:1 /same/space /x rw - ext4 /dev/sda1 rw'),
                                 ('12', 'mnt:[2]', '42 22 0:5 /var/lib/box /data rw - ext4 /dev/sdb1 rw'),
                                 ('13', None, '43 22 8:1 /hidden /y rw - ext4 /dev/sda1 rw')):
            os.makedirs(os.path.join(proc, pid, 'ns'))
            if space:
                os.symlink(space, os.path.join(proc, pid, 'ns', 'mnt'))
            self.file(os.path.join(proc, pid, 'mountinfo'), own + line + '\n')
        self.file(os.path.join(proc, 'self'), '')
        got = self.c.facts.read_mounts(info, proc)
        self.assertEqual(got.points, {'/', '/mnt/own'})
        self.assertEqual(got.sources, {('8:1', '/srv/own'), ('8:1', '/home/u/tmp/job-1'), ('0:5', '/var/lib/box')})
        self.assertEqual(got.lines, [('/', '8:1', '/'), ('/mnt/own', '8:1', '/srv/own')])


class GitFolders(GuardCase):
    """A folder that is, or holds, a git repository: only when nothing in it exists there alone."""

    def job(self, name='job-1'):
        """A clone in tmp/<name>/repo: clean, everything pushed."""
        d = self.mkdir('tmp', name)
        return d, self.clone('repo', into=d)

    def test_a_clean_clone_with_everything_pushed_may_go(self):
        d, repo = self.job()
        self.allowed(d)
        self.allowed(self.clone('clone-1', into=self.tmp))
        self.commit(repo)
        self.push(repo)
        self.allowed(d)

    def test_uncommitted_and_untracked_changes(self):
        d, repo = self.job()
        self.file(os.path.join(repo, 'README.md'), 'changed\n')
        self.refused(d, 'git: uncommitted or untracked')
        d, repo = self.job('job-2')
        self.file(os.path.join(repo, 'new.txt'))
        self.refused(d, 'git: uncommitted or untracked')
        self.refused(repo, 'git: uncommitted or untracked')

    def test_unpushed_commits(self):
        d, repo = self.job()
        self.commit(repo)
        self.refused(d, 'git: unpushed commits')
        self.push(repo)
        self.allowed(d)
        self.git(repo, 'checkout', '-q', '-b', 'side')
        self.commit(repo)
        self.git(repo, 'checkout', '-q', 'main')
        self.refused(d, 'git: unpushed commits')

    def test_a_commit_only_the_reflog_still_has(self):
        d, repo = self.job()
        self.commit(repo)
        self.git(repo, 'reset', '-q', '--hard', 'origin/main')
        self.refused(d, 'git: unpushed commits')

    def test_a_repository_that_never_had_a_remote(self):
        d = self.mkdir('tmp', 'job-1')
        self.git(d, 'init', '-q')
        self.allowed(d)                              # nothing in it yet
        self.commit(d)
        self.refused(d, 'git: unpushed commits')
        bare = self.mkdir('tmp', 'job-2', 'store.git')
        self.git(d, 'clone', '-q', '--bare', d, bare)
        self.git(bare, 'remote', 'remove', 'origin')
        self.refused(self.path('tmp', 'job-2'), 'git: unpushed commits')

    def test_stash_entries(self):
        d, repo = self.job()
        self.file(os.path.join(repo, 'README.md'), 'half done\n')
        self.git(repo, 'stash')
        self.assertEqual(self.git(repo, 'status', '--porcelain'), '')
        self.refused(d, 'git: stash entries')

    def test_a_clone_other_worktrees_hang_off(self):
        d, repo = self.job()
        self.worktree(repo, 'side', into=self.mkdir('elsewhere'))
        self.refused(d, 'git: worktrees')

    def test_a_commit_only_a_stale_tracking_ref_names(self):
        """The branch was deleted on GitHub after the push: origin/side still names the commit, GitHub does not."""
        d, repo = self.job()
        self.git(repo, 'checkout', '-q', '-b', 'side')
        lost = self.commit(repo)
        self.push(repo)
        self.git(repo, 'checkout', '-q', 'main')
        self.git(repo, 'branch', '-q', '-D', 'side')
        self.git(self.origin(), 'branch', '-q', '-D', 'side')
        self.assertEqual(self.git(repo, 'rev-parse', 'origin/side'), lost)
        self.refused(d, 'git: unpushed commits', lost[:10])
        self.github_commits(lost)
        self.allowed(d)

    def test_a_remote_on_this_machine_does_not_count(self):
        src = self.mkdir('tmp', 'job-1', 'src')
        self.git(src, 'init', '-q')
        self.commit(src)
        copy = os.path.join(self.mkdir('tmp', 'job-2'), 'copy')
        self.git(self.dir, 'clone', '-q', src, copy)
        self.refused(self.path('tmp', 'job-2'), 'git: unpushed commits')       # src may be the next to go
        self.git(copy, 'remote', 'set-url', 'origin', 'file://' + src)
        self.refused(self.path('tmp', 'job-2'), 'git: unpushed commits')

    def test_local_tags(self):
        for how in (('-a', '-m', 'release notes only here'), ()):
            with self.subTest(annotated=bool(how)):
                d, repo = self.job(f'job-{len(how)}')
                self.git(repo, 'tag', *how, f'v-local-{len(how)}')
                self.refused(d, 'git: tags not pushed', f'v-local-{len(how)}')
                self.git(repo, 'push', '-q', 'origin', f'v-local-{len(how)}')
                self.allowed(d)
        d, repo = self.job('job-moved')
        self.git(repo, 'tag', 'moved')
        self.git(repo, 'push', '-q', 'origin', 'moved')
        self.commit(repo)
        self.push(repo)
        self.git(repo, 'tag', '-f', 'moved')                                    # the same name, another commit
        self.refused(d, 'git: tags not pushed', 'moved')

    def orphan(self, name='agent-tree', into=None):
        """A worktree in the temp folder whose main repository was removed: its .git file names a git folder that is
        gone, with the history (a commit made in it too) that only that folder had."""
        clone = self.clone(f'main-of-{name}', into=self.mkdir('elsewhere'))
        tree = self.worktree(clone, name, into=into or self.tmp)
        self.commit(tree)
        shutil.rmtree(clone)
        return self.age(tree, 30)

    def test_an_orphaned_worktree_in_the_temp_folder_holds_no_commit_and_goes_by_age(self):
        """#519: its commits, index and HEAD were in the git folder that is gone; the folder holds only files. The tmp
        rule takes it like a plain folder of the pattern, once nothing in it changed for the pattern's days."""
        tree = self.orphan()
        cfg = self.tmp_cfg({'agent-*': 7})
        item = self.assertDeletes(self.plan(cfg), tree, 'tmp')
        self.assertIn('orphaned worktree', item.why)
        self.file(os.path.join(tree, 'new.txt'))                    # changed today: too new
        self.assertNotCandidate(self.plan(cfg), tree)
        self.age(tree, 30)
        self.assertNotCandidate(self.plan(self.tmp_cfg({'job-*': 7})), tree)      # no pattern takes it
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(tree))
        code, lines = self.run_cleaner(cfg)                         # runs again: nothing left
        self.assertEqual(code, 0, lines)
        self.assertEqual([line for line in lines if line.startswith('deleted ')], [])

    def test_an_orphaned_worktree_inside_a_temp_entry_goes_too(self):
        job = self.mkdir('tmp', 'job-1')
        self.orphan('tree', into=job)
        self.age(job, 30)
        self.assertDeletes(self.plan(self.tmp_cfg({'job-*': 7})), job, 'tmp')

    def test_every_other_refusal_still_keeps_an_orphaned_worktree(self):
        tree = self.orphan()
        inner = self.clone('inner', into=tree)                      # a clone of its own inside, with a commit only here
        self.commit(inner)
        self.age(tree, 30)
        cfg = self.tmp_cfg({'agent-*': 7})
        self.assertKept(self.plan(cfg), tree, 'git: unpushed commits', 'inner')
        self.push(inner)
        self.age(tree, 30)
        self.assertDeletes(self.plan(cfg), tree)
        for name, code in (('KEEP', 'KEEP file'), ('.env', 'credential name')):
            with self.subTest(name=name):
                self.file(os.path.join(tree, name), 'mine\n')
                self.age(tree, 30)
                try:
                    self.assertKept(self.plan(cfg), tree, code)
                finally:
                    os.unlink(os.path.join(tree, name))
                    self.age(tree, 30)
        self.busy.update(self.c.facts.ancestors(os.path.join(tree, 'README.md')))
        self.assertKept(self.plan(cfg), tree, 'in use')

    def test_the_guard_alone_keeps_an_orphaned_worktree(self):
        """Only the tmp rule passes an orphaned worktree; the guard's own answer (agent-scratch asks it so) keeps it."""
        tree = self.orphan()
        self.refused(tree, 'orphaned worktree', 'is gone')

    # --- #524: only a provably orphaned worktree goes ----------------------------------------------------------
    def detached_work(self, name='agent-x', parent=None):
        """(clone, tree): a worktree in the temp folder, of a clone in `parent` (elsewhere/), with a detached commit
        made in it and never pushed: only the clone's admin entry for the worktree (its HEAD and reflog) names it."""
        plain = name.replace('\r', '-')                             # no branch can have a line break in its name
        clone = self.clone(f'main-of-{plain}', into=parent or self.mkdir('elsewhere'))
        tree = self.worktree(clone, name, plain, into=self.tmp)
        self.git(tree, 'checkout', '-q', '--detach')
        self.commit(tree, 'only-here.txt')
        return clone, tree

    def test_a_worktree_whose_repository_was_moved_is_kept(self):
        """The review's repro: the repository was renamed, not removed; its admin entry for the worktree still holds
        the detached commit. Deleting the folder would let `git worktree prune` (gc) drop that commit for good."""
        for name in ('agent-x', 'agent-\rx'):
            with self.subTest(name=name):
                self.moved_repository(name)

    def moved_repository(self, name):
        clone, tree = self.detached_work(name)
        lost = self.head(tree)
        os.rename(clone, clone + '-moved')
        self.age(tree, 30)
        cfg = self.tmp_cfg({'agent-*': 7})
        self.assertKept(self.plan(cfg), tree, 'unknown parent', 'was moved or renamed (git worktree repair there)')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)                            # no error: it is kept, and says why
        self.assertTrue(os.path.isdir(tree))
        self.git(clone + '-moved', 'worktree', 'repair', tree)     # the way back: git judges it again
        self.assertEqual(self.head(tree), lost)
        self.age(tree, 30)
        self.assertKept(self.plan(cfg), tree, 'git: worktrees')

    def test_a_repository_moved_into_a_configured_folder_keeps_its_worktree(self):
        clone, tree = self.detached_work()
        os.rename(clone, os.path.join(self.trees, 'moved'))
        self.age(tree, 30)
        cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'agent-*': 7}},
                       worktrees={'repos': [{'root': self.trees, 'github': fx.REPO}]})
        self.assertKept(self.plan(cfg), tree, 'unknown parent', 'was moved or renamed')

    def test_a_drive_that_is_not_mounted_now_keeps_the_worktree(self):
        drive = self.mkdir('elsewhere', 'drive')
        _, tree = self.detached_work(parent=drive)
        shutil.rmtree(drive)                                        # not mounted: the empty mount point is left
        os.mkdir(drive)
        self.age(tree, 30)
        cfg = self.tmp_cfg({'agent-*': 7})
        self.fstab_points = {drive}
        self.assertKept(self.plan(cfg), tree, 'unknown parent', 'is in /etc/fstab and is not mounted now')
        self.mount_points = {'/', drive}                            # mounted, and what was there is not
        self.assertKept(self.plan(cfg), tree, 'unknown parent', 'is a mount point')
        self.mount_points = {'/'}
        self.fstab_points = None
        self.assertKept(self.plan(cfg), tree, 'unknown parent', 'could not read /etc/fstab')

    def test_a_drive_place_with_nothing_mounted_keeps_the_worktree(self):
        """Under /mnt, /media or /run/media (WSL's /mnt/c, a USB drive), a missing folder may be a drive that is not
        mounted now. Only a drive mounted there now shows the folder is gone."""
        top = self.mkdir('elsewhere', 'mnt')
        _, tree = self.detached_work(parent=self.mkdir('elsewhere', 'mnt', 'd', 'repos'))
        shutil.rmtree(self.path('elsewhere', 'mnt', 'd'))
        self.age(tree, 30)
        cfg = self.tmp_cfg({'agent-*': 7})
        with mock.patch.object(self.c.facts, 'REMOVABLE', (top,)):
            self.assertKept(self.plan(cfg), tree, 'unknown parent', 'where drives are mounted')
            os.makedirs(self.path('elsewhere', 'mnt', 'd', 'repos'))
            self.age(tree, 30)
            self.mount_points = {'/', self.path('elsewhere', 'mnt', 'd')}      # the drive is there: the repo is gone
            self.assertDeletes(self.plan(cfg), tree, 'tmp')

    def test_a_link_on_the_way_keeps_the_worktree(self):
        """A broken link (a drive or folder a link leads to is not there now), or a relative gitdir: line."""
        real = self.mkdir('elsewhere', 'real')
        clone, tree = self.detached_work(parent=real)
        os.symlink(real, self.path('elsewhere', 'link'))
        dot = os.path.join(tree, '.git')
        with open(dot) as f:
            named = f.read().split('gitdir: ', 1)[1].strip()
        with open(dot, 'w') as f:
            f.write('gitdir: ' + named.replace(real, self.path('elsewhere', 'link'), 1) + '\n')
        os.rename(real, real + '-elsewhere')                       # the link now leads nowhere
        self.age(tree, 30)
        cfg = self.tmp_cfg({'agent-*': 7})
        self.assertKept(self.plan(cfg), tree, 'unknown parent', 'a broken link')
        with open(dot, 'w') as f:
            f.write('gitdir: ../gone/.git/worktrees/agent-x\n')
        self.age(tree, 30)
        self.assertKept(self.plan(cfg), tree, 'unknown parent', 'by a relative path')

    def test_another_filesystem_keeps_the_worktree(self):
        clone, tree = self.detached_work()
        shutil.rmtree(clone)
        self.age(tree, 30)
        there, real = os.path.dirname(clone), os.lstat

        def lstat(path, *args, **kw):
            st = real(path, *args, **kw)
            if path != there:
                return st
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, st.st_nlink, st.st_uid, st.st_gid,
                                   st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
        cfg = self.tmp_cfg({'agent-*': 7})
        with mock.patch.object(self.c.facts.os, 'lstat', lstat):
            self.assertKept(self.plan(cfg), tree, 'unknown parent', 'on another filesystem')
        self.assertDeletes(self.plan(cfg), tree, 'tmp')

    def test_a_pruned_entry_of_a_repository_that_is_there_is_an_orphan(self):
        """The repository is there and has no entry for the worktree (git worktree prune): nothing names its HEAD."""
        clone, tree = self.detached_work()
        shutil.rmtree(os.path.join(clone, '.git', 'worktrees', 'agent-x'))
        self.age(tree, 30)
        self.assertDeletes(self.plan(self.tmp_cfg({'agent-*': 7})), tree, 'tmp')

    def test_a_folder_it_cannot_search_means_keep(self):
        """Only root's folder it may not enter (/tmp/snap-private-tmp beside the repository that is gone, #1724) is
        passed over: no git of this user can reach a repository there, so it does not hide the orphan, run after run.
        Root's folder it may enter is read. Any other user's shut folder may hold the repository, renamed by a user
        who shared it and shut it, or open to this user's other logins by a newer group (#1736 review): keep."""
        clone, tree = self.detached_work()
        os.rename(clone, self.path('elsewhere', 'theirs'))
        self.age(tree, 30)
        cfg = self.tmp_cfg({'agent-*': 7})
        real = os.stat

        def owned(uid, *names):
            def stat(path, *args, **kw):
                st = real(path, *args, **kw)
                if path not in [self.path('elsewhere', name) for name in names]:
                    return st
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, uid, st.st_gid,
                                       st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
            return mock.patch.object(self.c.facts.os, 'stat', stat)
        with owned(0, 'theirs'):                                    # root's, that it may enter: read
            self.assertKept(self.plan(cfg), tree, 'unknown parent', 'was moved or renamed')
        os.chmod(self.path('elsewhere', 'theirs'), 0)
        try:
            if os.access(self.path('elsewhere', 'theirs'), os.X_OK):
                self.skipTest('runs as root: a folder of mode 0 can still be entered')
            with owned(os.geteuid() + 1, 'theirs'):                 # another user's, shut: it may be there
                self.assertKept(self.plan(cfg), tree, 'could not read', 'whether its git folder')
        finally:
            os.chmod(self.path('elsewhere', 'theirs'), 0o700)
        shutil.rmtree(self.path('elsewhere', 'theirs'))
        locked = self.mkdir('elsewhere', 'locked', '.git')
        os.chmod(os.path.dirname(locked), 0)
        self.addCleanup(os.chmod, os.path.dirname(locked), 0o700)
        self.age(tree, 30)
        self.assertKept(self.plan(cfg), tree, 'could not read', 'whether its git folder')     # its own, shut
        with owned(0, 'locked'):
            for _ in range(2):                                      # the same answer when run again
                self.assertDeletes(self.plan(cfg), tree, 'tmp')

    def settle(self):
        """Every folder and place the run reads is trusted at once, not only 2 s after its last change
        (facts.SETTLED_NS): a folder's ctime cannot be set back, so a test cannot age one."""
        patch = mock.patch.object(self.c.facts, 'SETTLED_NS', -fx.DAY * 10**9)
        patch.start()
        self.addCleanup(patch.stop)

    def earlier_ctime(self, folder):
        # On coarse filesystems both renames can land in one tick. Give the first read an older ctime.
        real = os.stat

        def earlier(path, *args, **kw):
            st = real(path, *args, **kw)
            if path != folder:
                return st
            return os.stat_result(st, dict(st_mtime_ns=st.st_mtime_ns, st_ctime_ns=st.st_ctime_ns - 10**10))

        return mock.patch.object(self.c.facts.os, 'stat', earlier)

    def test_the_folders_beside_are_read_once_a_run(self):
        """#1736 review: about 60k entries in /tmp, read again for each of about 730 orphaned worktrees and again
        before each delete, took minutes. Each entry beside the gone repository is read once a run."""
        one, two = self.orphan('agent-1'), self.orphan('agent-2')
        for n in range(3):
            self.mkdir('elsewhere', f'other-{n}')
        self.settle()                                               # a place changed just now is read each check
        real, reads = self.c.facts._read_place, []

        def read(place):
            reads.append(place)
            return real(place)
        with mock.patch.object(self.c.facts, '_read_place', read):
            code, lines = self.run_cleaner(self.tmp_cfg({'agent-*': 7}))
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(one) or os.path.lexists(two), lines)
        beside = sorted(place for place in reads if os.path.dirname(place) == self.path('elsewhere'))
        self.assertEqual(beside, [self.path('elsewhere', f'other-{n}') for n in range(3)])

    def test_a_repository_moved_in_after_the_read_keeps_its_worktree(self):
        """What the run read once is checked again before each answer: a repository renamed in beside the gone one
        after that read (between the plan and the delete) is found."""
        clone, tree = self.detached_work()
        os.rename(clone, self.path('aside'))
        self.age(tree, 30)
        self.settle()
        cfg = self.tmp_cfg({'agent-*': 7})
        facts = self.facts(cfg)
        with self.earlier_ctime(os.path.dirname(clone)):
            self.assertDeletes(self.c.rules.plan(cfg, facts), tree, 'tmp')
        os.rename(self.path('aside'), clone + '-moved')
        self.assertKept(self.c.rules.plan(cfg, facts), tree, 'unknown parent', 'was moved or renamed')

    def test_a_git_folder_moved_into_a_listed_folder_keeps_its_worktree(self):
        """#1736 round 2: a `.git` folder moved after the read into a folder beside the gone repository that was
        already listed (so the list beside it did not change) is found before the delete."""
        clone, tree = self.detached_work()
        holder = self.mkdir('elsewhere', 'holder')
        os.rename(clone, self.path('aside'))
        self.age(tree, 30)
        self.settle()
        cfg = self.tmp_cfg({'agent-*': 7})
        facts = self.facts(cfg)
        self.assertDeletes(self.c.rules.plan(cfg, facts), tree, 'tmp')
        os.rename(self.path('aside', '.git'), os.path.join(holder, '.git'))
        facts.forget()                                              # as the engine does before each delete
        self.assertKept(self.c.rules.plan(cfg, facts), tree, 'unknown parent', 'was moved or renamed')

    def test_a_second_orphan_of_another_folder_is_swept_too(self):
        """#1736 round 3: each orphan in one entry has its own folders beside its gone repository; the last check
        before a delete checks the places of every one of them, whichever git folder is judged first (the walk
        judges the entry's own one before the one inside it)."""
        for outer in ('gone', 'moved'):         # the worktree of the gone repository judged first, then last
            with self.subTest(outer=outer):
                a = self.clone('main-a', into=self.mkdir(outer, 'elsewhere'))     # really gone
                b = self.clone('main-b', into=self.mkdir(outer, 'other'))         # moved during the run
                box = self.worktree(a if outer == 'gone' else b, f'agent-box-{outer}', into=self.tmp)
                if outer == 'moved':
                    self.git(box, 'checkout', '-q', '--detach')
                self.commit(box, 'only-here.txt')
                inner = self.worktree(b if outer == 'gone' else a, 'inner', into=box)
                if outer == 'gone':
                    self.git(inner, 'checkout', '-q', '--detach')
                self.commit(inner, 'only-here.txt')
                shutil.rmtree(a)
                self.mkdir(outer, 'elsewhere', 'unrelated')         # a place beside the gone repository too
                holder = self.mkdir(outer, 'other', 'holder')
                os.rename(b, self.path(outer, 'aside-b'))
                self.age(box, 30)
                self.settle()
                cfg = self.tmp_cfg({f'agent-box-{outer}': 7}); facts = self.facts(cfg)     # this box only
                self.assertDeletes(self.c.rules.plan(cfg, facts), box, 'tmp')
                os.rename(self.path(outer, 'aside-b', '.git'), os.path.join(holder, '.git'))
                facts.forget()                                      # as the engine does before each delete
                self.assertKept(self.c.rules.plan(cfg, facts), box, 'unknown parent', 'was moved or renamed')

    def test_a_folder_whose_mtime_was_set_back_is_listed_again(self):
        """#1736 round 3: a tool that sets a folder's mtime back after a repository was renamed into it (cp -a,
        rsync -a, touch -r) cannot set its ctime back, so the folder is listed again and the repository found."""
        clone, tree = self.detached_work()
        os.rename(clone, self.path('aside'))
        self.age(tree, 30)
        self.settle()
        cfg = self.tmp_cfg({'agent-*': 7})
        facts = self.facts(cfg)
        with self.earlier_ctime(os.path.dirname(clone)):
            self.assertDeletes(self.c.rules.plan(cfg, facts), tree, 'tmp')
        there = os.stat(os.path.dirname(clone))
        os.rename(self.path('aside'), clone + '-moved')
        os.utime(os.path.dirname(clone), ns=(there.st_atime_ns, there.st_mtime_ns))
        facts.forget()
        self.assertKept(self.c.rules.plan(cfg, facts), tree, 'unknown parent', 'was moved or renamed')

    def test_fstab_is_read_with_its_escapes(self):
        tab = self.file(self.path('fstab'), '# comment\nUUID=1 / ext4 defaults 0 1\n/dev/sdb1 /mnt/my\\040drive auto noauto 0 0\n'
                                              '/swap.img none swap sw 0 0\n\n')
        self.assertEqual(self.c.facts.read_fstab(tab), {'/', '/mnt/my drive'})
        self.assertEqual(self.c.facts.read_fstab(self.path('no-fstab')), set())

    def test_a_git_link_is_never_passed_over(self):
        d, repo = self.job()
        work = self.mkdir('tmp', 'job-2', 'w')
        os.rename(os.path.join(repo, '.git'), os.path.join(self.mkdir('gitdirs'), 'repo.git'))
        os.symlink(self.path('gitdirs', 'repo.git'), os.path.join(work, '.git'))
        self.git(work, 'checkout', '-q', '-f', 'main')
        self.file(os.path.join(work, 'README.md'), 'changed\n')
        self.refused(self.path('tmp', 'job-2'), 'could not read', '.git is a symbolic link')

    def test_a_remote_it_cannot_ask_means_keep(self):
        d, repo = self.job()
        self.git(repo, 'remote', 'set-url', 'origin', 'https://github.com/acme/gone.git')
        self.refused(d, 'could not read', 'git')

    def test_git_that_cannot_answer_means_keep(self):
        d, repo = self.job()
        self.file(os.path.join(repo, '.git', 'HEAD'), 'not a ref\n')
        self.refused(d, 'could not read', 'git')
        d, repo = self.job('job-2')
        self.allowed(d)
        with mock.patch.object(self.c.facts, 'GIT', self.path('no-such-git')):
            self.refused(d, 'could not read', 'git')

    def test_strange_git_answers_mean_keep(self):
        d, repo = self.job()
        self.commit(repo)
        self.push(repo)
        self.allowed(d)
        real = self.c.facts.git
        for what, change in {'ls-remote': lambda out: out + 'not an object id\trefs/heads/x\n',
                             'cat-file': lambda out: out.replace('commit ' + self.head(repo) + '\n', '')}.items():
            def answer(cwd, *args, **kw):
                out = real(cwd, *args, **kw)
                return change(out) if args[0] == what else out
            with self.subTest(what=what), mock.patch.object(self.c.facts, 'git', answer):
                self.refused(d, 'could not read', what)

    def test_a_remote_is_judged_by_the_urls_git_really_uses(self):
        """url.<base>.insteadOf (in the user's global git config) can turn a GitHub URL into a folder on this
        machine, and a remote can have more URLs and push URLs. Each must be on another machine."""
        src = self.mkdir('tmp', 'job-1', 'src')
        self.git(src, 'init', '-q')
        self.commit(src)
        copy = os.path.join(self.mkdir('tmp', 'job-2'), 'copy')
        self.git(self.dir, 'clone', '-q', src, copy)
        job = self.path('tmp', 'job-2')
        self.git(copy, 'remote', 'set-url', 'origin', f'ssh://github.invalid{src}')     # through the ssh stub
        self.allowed(job)
        with open(self.path('gitconfig'), 'a') as f:
            f.write(f'[url "{src}"]\n\tinsteadOf = https://example.org/src.git\n')
        self.git(copy, 'remote', 'set-url', 'origin', 'https://example.org/src.git')
        self.refused(job, 'git: unpushed commits')
        self.git(copy, 'remote', 'set-url', 'origin', f'ssh://github.invalid{src}')
        self.git(copy, 'remote', 'set-url', '--add', 'origin', src)                      # a second URL
        self.refused(job, 'git: unpushed commits')
        self.git(copy, 'remote', 'set-url', '--delete', 'origin', '^/')
        self.allowed(job)
        self.git(copy, 'remote', 'set-url', '--push', 'origin', 'file://' + src)        # a push URL
        self.refused(job, 'git: unpushed commits')

    def test_what_counts_as_another_machine(self):
        host = __import__('socket').gethostname()
        for url, far in (('https://github.com/acme/widget.git', True), ('git@github.com:acme/widget.git', True),
                         ('ssh://git@github.com/acme/widget', True), ('ssh://[2001:db8::1]/x.git', True),
                         ('/srv/git/x.git', False), ('./x', False), ('file:///srv/x.git', False),
                         ('FILE://host/x', False), ('localhost:/srv/x.git', False), ('ssh://localhost/x', False),
                         ('git@127.0.0.1:x.git', False), ('ssh://127.0.0.2:22/x', False), ('[::1]:x.git', False),
                         ('ssh://[::1]/x', False), ('https://0.0.0.0/x', False), ('ssh://box.localhost/x', False),
                         (f'ssh://{host}/x', False), (f'{host}:x.git', False), ('ext::ssh github.com %S x', False),
                         ('no_push', False)):
            with self.subTest(url=url):
                self.assertEqual(self.c.facts.elsewhere(url), far)

    def test_a_deinitialised_submodule_keeps_its_history(self):
        """`git submodule deinit` empties the submodule's folder; its history, local commits too, stays in
        .git/modules/<name>, and goes with the folder that holds it."""
        d, repo = self.job()
        self.origin('acme/sub')
        self.git(repo, 'submodule', 'add', '-q', 'https://github.com/acme/sub.git', 'sub')
        self.git(repo, 'commit', '-q', '-m', 'add sub')
        self.push(repo)
        self.allowed(d)
        lost = self.commit(os.path.join(repo, 'sub'), 'only-here.txt')
        self.git(repo, 'submodule', 'deinit', '-q', '-f', 'sub')
        self.assertEqual(os.listdir(os.path.join(repo, 'sub')), [])
        self.assertEqual(self.git(repo, 'status', '--porcelain'), '')
        self.refused(d, 'git: unpushed commits', lost[:10])
        self.refused(d, 'git: unpushed commits', 'modules')
        self.git(os.path.join(repo, '.git', 'modules', 'sub'), 'push', '-q', 'origin', f'{lost}:refs/heads/kept')
        self.allowed(d)
        self.git(os.path.join(repo, '.git', 'modules', 'sub'), 'tag', 'v-sub')
        self.refused(d, 'git: tags not pushed', 'v-sub')

    def test_a_partial_clone_is_never_made_to_fetch(self):
        """In a partial clone, asking about an object it does not have would fetch it ("lazy fetch"). The cleaner
        only reads: a missing object is a missing object."""
        bare = self.origin()
        self.git(bare, 'config', 'uploadpack.allowFilter', 'true')
        d = self.mkdir('tmp', 'job-1')
        repo = os.path.join(d, 'repo')
        self.git(self.dir, 'clone', '-q', '--filter=blob:none', f'https://github.com/{fx.REPO}.git', repo)
        later = self.clone('later', into=self.mkdir('elsewhere'))
        newer = self.commit(later, 'newer.txt')
        self.git(later, 'push', '-q', 'origin', 'HEAD:refs/heads/other')    # GitHub has a commit the clone has not
        real = self.c.facts._run

        def offline(argv, what, cwd, env, stdin):
            if 'ls-remote' not in argv:
                self.assertIn('protocol.allow=never', argv)
                self.assertEqual(env.get('GIT_NO_LAZY_FETCH'), '1')
                self.assertNotIn(newer, ' '.join(argv) + (stdin or ''))
            return real(argv, what, cwd, env, stdin)

        with mock.patch.object(self.c.facts, '_run', offline):
            self.allowed(d)
        self.assertNotIn(newer, self.git(repo, 'cat-file', '--batch-all-objects', '--batch-check=%(objectname)'))


MUTATIONS = {
    'the top mount by mount ids': ('facts', 'if self.ids is not None:\n            return self._holding_by_ids(path)', 'if False:\n            pass',
                                   PathSafety, 'test_the_mount_on_top_is_found_by_mount_ids'),
    'a line on the way not reached is not known': ('facts', "if top is None or any(holds(line[0]) and i not in reached for i, line in enumerate(self.lines)):",
                                                   'if top is None:', PathSafety, 'test_the_mount_on_top_is_found_by_mount_ids'),
    'two mounts on one point on one mount': ('facts', "            if len(on) != 1:\n                return None                     # two mounts",
                                             "            if False:\n                return None                     # two mounts",
                                             PathSafety, 'test_the_mount_on_top_is_found_by_mount_ids'),
    'mount ids read': ('facts', '            ids.append((int(fields[0]), int(fields[1])))', '            ids.append((0, 0))',
                       PathSafety, 'test_mount_ids_are_read_from_the_mount_list'),
    'a whole btrfs subvolume is its subvol=': ('facts', 'if subvol == [root]:', 'if subvol:', PathSafety,
                                               'test_whole_btrfs_subvolumes_are_read_from_the_mount_list'),
    'the last mount on a point hides the others': ('facts', 'if best is None or len(point) >= len(self.lines[best][0]):',
                                                   'if best is None or len(point) > len(self.lines[best][0]):', PathSafety,
                                                   'test_the_mount_holding_a_path_and_where_a_folder_of_a_filesystem_is_shown'),
    'must keep: the built-in paths': ('guard', 'kept = must_keep_match(cfg.must_keep, path)', 'kept = None',
                                      MustKeep, 'test_transcripts_sessions_and_t3_data_are_never_deleted'),
    'must keep: the agent homes whole': ('config', "'~/.claude*', '~/.codex*',\n", "'~/.claude*/projects', '~/.codex*/sessions',\n",
                                         MustKeep, 'test_the_agent_homes_are_kept_whole'),
    'must keep: T3 development data': ('config', "T3_DATA = ('~/.t3*/userdata', '~/.t3*/dev')", "T3_DATA = ('~/.t3*/userdata',)", MustKeep, 'test_t3_development_data_and_other_agent_tools_are_kept'),
    'must keep: other agent tools': ('config', "'~/.gemini', ", '', MustKeep, 'test_t3_development_data_and_other_agent_tools_are_kept'),
    'must keep: through a link': ('config', 'for form in (self._expand(text), os.path.realpath(self._expand(text))):',
                                  'for form in (self._expand(text),):', MustKeep, 'test_a_must_keep_path_written_through_a_link'),
    'must keep: a name on the path': ('guard', 'if kept_name(cfg, part)', 'if False',
                                      MustKeep, 'test_a_log_archive_and_repair_backups_are_never_deleted_wherever_they_are'),
    'must keep: a name inside': ('guard', 'if kept_name(cfg, entry.name)', 'if False',
                                 MustKeep, 'test_a_log_archive_and_repair_backups_are_never_deleted_wherever_they_are'),
    'must keep: the config adds': ('config', "MUST_KEEP + tuple(values['mustKeep'])", 'MUST_KEEP',
                                   MustKeep, 'test_the_config_adds_to_the_list'),
    'must keep: the config cannot remove': ('config', "MUST_KEEP + tuple(values['mustKeep'])", "tuple(values['mustKeep'])",
                                            MustKeep, 'test_the_config_cannot_take_anything_off_the_list'),
    'in use: a process': ('guard', 'if processes.uses(path):', 'if False:', InUse, 'test_a_process_using_it_keeps_it'),
    'in use: a path with spaces in command text': ('facts', "return any(path in text and named.search(text) for text in self.plain)",
                                                   'return False', InUse, 'test_a_path_with_spaces_inside_command_text'),
    'in use: a quoted space': ('facts', "self.plain = [text.replace('\\\\ ', ' ') for text in self.texts]",
                               'self.plain = list(self.texts)', InUse, 'test_a_path_with_spaces_inside_command_text'),
    'in use: command text edges': ('facts', "named = re.compile(f'(?:^|(?<=[{EDGE}]))' + re.escape(path) + f'(?=$|[/{EDGE}])')",
                                   'named = re.compile(re.escape(path))', InUse, 'test_a_path_with_spaces_inside_command_text'),
    'in use: a deleted open file': ('facts', 'path = path[:-len(DELETED)]', 'pass', InUse, 'test_an_open_file_that_was_deleted_keeps_the_file_it_names'),
    'in use: the real process list': ('facts', 'paths.add(target)           # its folder, root or program', 'pass',
                                      InUse, 'test_a_process_using_it_keeps_it'),
    'in use: open files': ('facts', 'paths.add(target)           # an open file', 'pass',
                           InUse, 'test_the_real_process_list_sees_an_open_file_and_a_held_lock'),
    'in use: a socket': ('facts', 'paths.add(fields[7])', 'pass', InUse, 'test_a_socket_a_process_listens_on_keeps_it'),
    'in use: a held lock': ('guard', 'if held:  # locks', 'if False:', InUse, 'test_a_held_lock_inside_keeps_it'),
    'in use: a held lock on a file': ('guard', 'inodes = [(st.st_ino, name)]', 'inodes = []', InUse, 'test_a_held_lock_on_a_file_keeps_it'),
    'in use: no process list': ('guard', "return Refusal('could not read', f'the process list ({ex})')", 'processes = EMPTY',
                                InUse, 'test_no_process_list_means_keep'),
    'in use: our own process must be in the list': ('facts', 'if me not in reading.seen:', 'if False:', InUse, 'test_no_process_list_means_keep'),
    'in use: a systemd unit': ('guard', 'if path in units:', 'if False:', InUse, 'test_a_systemd_unit_that_names_it_keeps_it'),
    'in use: an unreadable unit': ('guard', "return Refusal('could not read', f'a systemd unit ({ex})')", 'units = ()',
                                   InUse, 'test_an_unreadable_unit_means_keep'),
    'KEEP file': ('guard', 'if plain and entry.name == KEEP_FILE and not stat.S_ISDIR(est.st_mode):', 'if False:',
                  InUse, 'test_a_keep_file_keeps_it_and_gives_the_reason'),
    'KEEP file deep inside': ('guard', 'if plain and entry.name == KEEP_FILE', 'if plain and here == path and entry.name == KEEP_FILE',
                              InUse, 'test_a_keep_file_deep_inside_keeps_the_whole_entry'),
    'lock file': ('guard', 'if matches(name, LOCK_NAMES):', 'if False:', InUse, 'test_a_lock_file_is_never_deleted'),
    'directly in a configured root': ('guard', 'if not (root in cfg.roots() or cfg.session_parent(root))', 'if False',
                                      PathSafety, 'test_only_what_is_directly_in_a_configured_root'),
    'a symbolic link': ('guard', 'if stat.S_ISLNK(st.st_mode):', 'if False:', PathSafety, 'test_a_symbolic_link_is_never_followed'),
    'a symbolic link on the path': ('guard', 'if os.path.realpath(root) != root:', 'if False:',
                                    PathSafety, 'test_a_symbolic_link_is_never_followed'),
    'another filesystem': ('guard', 'if device(st) != dev:', 'if False:', PathSafety, 'test_another_filesystem'),
    'another filesystem inside': ('guard', 'if device(est) != dev:', 'if False:', PathSafety, 'test_another_filesystem'),
    'a bind mount': ('guard', 'if inside:', 'if False:', PathSafety, 'test_a_bind_mount_inside'),
    'a bind mount: no mount list': ('guard', "return Refusal('could not read', f'the mount list ({ex})')", 'mounts = ()',
                                    PathSafety, 'test_a_bind_mount_inside'),
    'the mount list: escapes': ('facts', "return re.sub(r'\\\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), field)", 'return field',
                                PathSafety, 'test_the_mount_list_is_read_with_its_escapes'),
    'a bind mount two levels down': ('guard', "m.startswith(path + '/')", 'os.path.dirname(m) == path',
                                     PathSafety, 'test_a_bind_mount_inside'),
    'a bind mount source': ('guard', 'if source is not None:  # bind source', 'if False:',
                            PathSafety, 'test_the_source_of_a_bind_mount_is_kept'),
    'a bind mount source: where on its filesystem': ('facts', 'return os.path.normpath(os.path.join(best[1], rest))', 'return path',
                                                     PathSafety, 'test_the_source_of_a_bind_mount_is_kept'),
    'a bind mount source: other namespaces': ('facts', "sources.update((device, root) for _, device, root in other if root != '/')",
                                              'pass', PathSafety, 'test_bind_mount_sources_are_read_from_every_mount_namespace_it_can_read'),
    'a bind mount source: one read per namespace': ('facts', 'if space in seen:', 'if False:',
                                                    PathSafety, 'test_bind_mount_sources_are_read_from_every_mount_namespace_it_can_read'),
    'the mount list: a strange line': ("facts", "if len(fields) < 10 or '-' not in fields[6:] or not re.match(r'^\\d+:\\d+$', fields[2]):", 'if False:',
                                       PathSafety, 'test_the_mount_list_is_read_with_its_escapes'),
    'a device inside': ('guard', "return Refusal('not a file or folder', f'{shown} is a device')", 'pass', PathSafety, 'test_a_device_inside'),
    'another owner': ('guard', 'if owner(st) != uid:', 'if False:', PathSafety, 'test_another_owner'),
    'another owner inside': ('guard', 'if owner(est) != uid:', 'if False:', PathSafety, 'test_another_owner'),
    'credential name': ('guard', 'if matches(name, CREDENTIAL_NAMES):', 'if False:', PathSafety, 'test_credential_looking_names'),
    'credential name inside': ('guard', 'protected = sensitive or (names and matches(entry.name, CREDENTIAL_NAMES))', 'protected = False',
                               PathSafety, 'test_credential_looking_names'),
    'only plain files and folders': ('guard', 'if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):', 'if False:',
                                     PathSafety, 'test_only_plain_files_and_folders'),
    'an unreadable folder': ('guard', "return Refusal('could not read', f'{ex.filename or here}: {ex.strerror}')  # a folder", 'continue',
                             PathSafety, 'test_a_folder_it_cannot_read_means_keep'),
    'git: uncommitted or untracked': ('guard', "if not bare and git(where, 'status'", "if False and git(where, 'status'",
                                      GitFolders, 'test_uncommitted_and_untracked_changes'),
    'git: unpushed commits': ('guard', 'if alone:  # tmp', 'if False:', GitFolders, 'test_unpushed_commits'),
    'orphan: passed over only for the tmp rule': ('guard', 'if not orphans:', 'if False:', GitFolders,
                                                   'test_the_guard_alone_keeps_an_orphaned_worktree'),
    'orphan: the tmp rule passes it over': ('rules', "look = guard.examine(cfg, facts, path, 'path', orphans=True, folders=folders)",
                                            "look = guard.examine(cfg, facts, path, 'path', folders=folders)", GitFolders,
                                            'test_an_orphaned_worktree_in_the_temp_folder_holds_no_commit_and_goes_by_age'),
    'orphan: every other git folder is still judged': ('guard', 'look.orphans.append((os.path.relpath(where, path), gone))\n                continue',
                                                       'look.orphans.append((os.path.relpath(where, path), gone))\n                break',
                                                       GitFolders, 'test_every_other_refusal_still_keeps_an_orphaned_worktree'),
    'orphan: only when provable': ('guard', 'if doubt is not None:', 'if False:', GitFolders,
                                   'test_a_worktree_whose_repository_was_moved_is_kept'),
    'orphan: root\'s shut folder holds no repository': ('facts', '    if _shut(place):\n        return {}, True',
                                                          '    if False:\n        return {}, True', GitFolders,
                                                          'test_a_folder_it_cannot_search_means_keep'),
    'orphan: another user\'s shut folder may': ('facts', 'st.st_uid == 0 and not os.access', 'not os.access', GitFolders,
                                               'test_a_folder_it_cannot_search_means_keep'),
    'orphan: root\'s open folder is read': ('facts', ' and not os.access(folder, os.X_OK, effective_ids=True)', '',
                                            GitFolders, 'test_a_folder_it_cannot_search_means_keep'),
    'orphan: read once a run': ('guard', 'for repo in cfg.repos], facts.admins)', 'for repo in cfg.repos], None)',
                                GitFolders, 'test_the_folders_beside_are_read_once_a_run'),
    'orphan: a folder that changed is read again': ('facts',
                                                    'old[0] == stamp and old[1] - max(st.st_mtime_ns, st.st_ctime_ns) > SETTLED_NS',
                                                    'True',
                                                    GitFolders, 'test_a_repository_moved_in_after_the_read_keeps_its_worktree'),
    'orphan: a place that changed is read again': ('facts', 'or old[0] != _place_stamp(place):', 'or False:',
                                                   GitFolders, 'test_a_git_folder_moved_into_a_listed_folder_keeps_its_worktree'),
    'orphan: each check sweeps the places again': ('facts', '        self._prs = {}\n        self.admins.stale()', '        self._prs = {}',
                                                   GitFolders, 'test_a_git_folder_moved_into_a_listed_folder_keeps_its_worktree'),
    'orphan: each answer sweeps its own places': ('facts', 'not (place in self._swept or self._settled(place))',
                                                  'not (self._swept or self._settled(place))',
                                                  GitFolders, 'test_a_second_orphan_of_another_folder_is_swept_too'),
    'orphan: a folder list stamp has its ctime': ('facts',
                                                  'stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)',
                                                  'stamp = (st.st_dev, st.st_ino, st.st_mtime_ns)',
                                                  GitFolders, 'test_a_folder_whose_mtime_was_set_back_is_listed_again'),
    'orphan: a moved repository': ('facts', 'if entry is not None:', 'if False:', GitFolders,
                                   'test_a_worktree_whose_repository_was_moved_is_kept'),
    'orphan: the configured folders': ('facts', 'folders = [there, *sorted(set(roots) - {there})]', 'folders = [there]',
                                       GitFolders, 'test_a_repository_moved_into_a_configured_folder_keeps_its_worktree'),
    'orphan: a drive in fstab': ('facts', 'if point not in mounts.points and inside(gone, point):', 'if False:', GitFolders,
                                 'test_a_drive_that_is_not_mounted_now_keeps_the_worktree'),
    'orphan: a mount point': ('facts', 'if there in mounts.points:', 'if False:', GitFolders,
                              'test_a_drive_that_is_not_mounted_now_keeps_the_worktree'),
    'orphan: fstab unreadable': ('facts', 'if mounts.fstab is None:', 'if False:', GitFolders,
                                 'test_a_drive_that_is_not_mounted_now_keeps_the_worktree'),
    'orphan: a drive place': ('facts', 'if inside(gone, top) and not (holder != top and inside(holder, top)):', 'if False:',
                              GitFolders, 'test_a_drive_place_with_nothing_mounted_keeps_the_worktree'),
    'orphan: a mounted drive place': ('facts', 'if inside(gone, top) and not (holder != top and inside(holder, top)):',
                                      'if inside(gone, top):', GitFolders, 'test_a_drive_place_with_nothing_mounted_keeps_the_worktree'),
    'orphan: a link on the way': ('facts', "if stat.S_ISLNK(st.st_mode):\n        return f'{there} is a symbolic link to what is not there now (a broken link)'\n"
                                  "    if not stat.S_ISDIR(st.st_mode):\n        return f'{there} is not a folder'\n"
                                  "    if os.path.realpath(there) != there:\n        return f'{there} is reached through a link'\n", 'pass\n',
                                  GitFolders, 'test_a_link_on_the_way_keeps_the_worktree'),
    'orphan: a relative gitdir': ('facts', 'if not os.path.isabs(named):', 'if False:', GitFolders,
                                  'test_a_link_on_the_way_keeps_the_worktree'),
    'orphan: another filesystem': ('facts', 'if st.st_dev != own.st_dev:', 'if False:', GitFolders,
                                   'test_another_filesystem_keeps_the_worktree'),
    'orphan: unreadable means keep': ('guard', "return Refusal('could not read', f'{shown}: whether its git folder {gone} is gone ({ex})')",
                                      'doubt = None', GitFolders, 'test_a_folder_it_cannot_search_means_keep'),
    'git: reflog commits': ('facts', "lonely(cwd, ['--all', '--reflog'], has, bare)", "lonely(cwd, ['--all'], has, bare)",
                            GitFolders, 'test_a_commit_only_the_reflog_still_has'),
    'git: a live answer, not tracking refs': ('guard', "sorted(here)",
                                              "['--remotes']",
                                              GitFolders, 'test_a_commit_only_a_stale_tracking_ref_names'),
    'git: a remote on this machine': ('guard', 'if not all(elsewhere(url) for url in remote_urls(where, name, bare)):', 'if False:',
                                      GitFolders, 'test_a_remote_on_this_machine_does_not_count'),
    'git: the URLs git really uses': ('guard', 'if not all(elsewhere(url) for url in remote_urls(where, name, bare)):',
                                      "if not elsewhere(git(where, 'config', f'remote.{name}.url', bare=bare).strip()):",
                                      GitFolders, 'test_a_remote_is_judged_by_the_urls_git_really_uses'),
    'git: every URL and push URL': ('facts', "for push in ([], ['--push']):", 'for push in ([],):',
                                    GitFolders, 'test_a_remote_is_judged_by_the_urls_git_really_uses'),
    'git: a file:// remote': ('facts', "return found.group(1).lower() != 'file' and not this_machine(found.group(2))", 'return True',
                              GitFolders, 'test_a_remote_on_this_machine_does_not_count'),
    'git: a host that is this machine': ('facts', "return bool(found) and not this_machine(found.group(1))", 'return bool(found)',
                                         GitFolders, 'test_what_counts_as_another_machine'),
    'git: loopback addresses': ('facts', 'return address.is_loopback or address.is_unspecified', 'return False',
                                GitFolders, 'test_what_counts_as_another_machine'),
    'git: its own host name': ('facts', "return host in (name, name.split('.')[0])", 'return False',
                               GitFolders, 'test_what_counts_as_another_machine'),
    'git: a remote helper': ('facts', "if re.match(r'^[A-Za-z][A-Za-z0-9+.-]*::', url):", 'if False:',
                             GitFolders, 'test_what_counts_as_another_machine'),
    'git: deinitialised submodules (tmp)': ('guard', 'refusal = modules_refusal(facts, path, where if bare else os.path.join(where, \'.git\'))',
                                            'refusal = None', GitFolders, 'test_a_deinitialised_submodule_keeps_its_history'),
    'git: no lazy fetch': ('facts', "offline = args[0] != 'ls-remote'", 'offline = False',
                           GitFolders, 'test_a_partial_clone_is_never_made_to_fetch'),
    'git: local tags': ('guard', 'if missing:', 'if False:', GitFolders, 'test_local_tags'),
    'git: a moved tag': ('guard', 'if oid not in tags.get(ref, ())', 'if ref not in tags', GitFolders, 'test_local_tags'),
    'git: a .git link': ('guard', "return Refusal('could not read', f'{shown} is a symbolic link or not a folder: its git folder is not judged')",
                         'pass', GitFolders, 'test_a_git_link_is_never_passed_over'),
    'git: ls-remote line check': ('facts', 'if not OID.match(oid) or not tab or not ref:', 'if False:',
                                  GitFolders, 'test_strange_git_answers_mean_keep'),
    'git: cat-file lists the local tip': ('facts', 'if any(oid not in local for oid in required):', 'if False:',
                                          GitFolders, 'test_strange_git_answers_mean_keep'),
    'git: stash entries': ('guard', "if git_code(where, 'rev-parse', '-q', '--verify', 'refs/stash', bare=bare) == 0:", 'if False:',
                           GitFolders, 'test_stash_entries'),
    'git: worktrees': ('guard', 'if len(worktrees) > 1:', 'if False:', GitFolders, 'test_a_clone_other_worktrees_hang_off'),
    'git: no answer': ('guard', "return Refusal('could not read', f'git in {shown}: {ex}')", 'return None',
                       GitFolders, 'test_git_that_cannot_answer_means_keep'),
    'git: a folder inside is looked at': ('guard', 'gits.append((here, False))', 'pass', GitFolders, 'test_unpushed_commits'),
    'the filesystem types are read': ('facts', 'types.append(_unescape(rest[0]))', "types.append('ext4')",
                                      PathSafety, 'test_filesystem_types_are_read_from_the_mount_list'),
    'only the real list is its own': ('facts', 'own=path == OWN_MOUNTINFO)', 'own=True)',
                                      PathSafety, 'test_filesystem_types_are_read_from_the_mount_list'),
    'a line without a type': ('facts', 'if not rest or not rest[0]:', 'if not rest:',
                              PathSafety, 'test_filesystem_types_are_read_from_the_mount_list'),
    'the mount id is read from fdinfo': ('facts', "found = re.search(r'^mnt_id:\\s*(\\d+)\\s*$', text, re.M)",
                                         "found = re.search(r'^pos:\\s*(\\d+)\\s*$', text, re.M)",
                                         PathSafety, 'test_the_mount_id_of_an_open_folder'),
    'the mount id is a whole line (start)': ('facts', "found = re.search(r'^mnt_id:\\s*(\\d+)\\s*$', text, re.M)",
                                             "found = re.search(r'mnt_id:\\s*(\\d+)\\s*$', text, re.M)",
                                             PathSafety, 'test_the_mount_id_of_an_open_folder'),
    'the mount id is a whole line (end)': ('facts', "found = re.search(r'^mnt_id:\\s*(\\d+)\\s*$', text, re.M)",
                                           "found = re.search(r'^mnt_id:\\s*(\\d+)\\s*', text, re.M)",
                                           PathSafety, 'test_the_mount_id_of_an_open_folder'),
    'the list read again is its own': ('facts', 'return Mounts({point for point, _, _ in lines}, lines, ids=ids, types=types, own=True)',
                                       'return Mounts({point for point, _, _ in lines}, lines, ids=ids, types=None, own=True)',
                                       PathSafety, 'test_the_mount_list_read_again'),
}


class RedCheck(unittest.TestCase):
    def test_each_refusal_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
