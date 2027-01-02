"""offsite-backup run, verify and login-check against fake restic, unshare and mount, in a temporary folder. No root.

  python3 -I -B fork-kit/offsite-backup/tests/offsite.test.py
"""
import datetime, fcntl, hashlib, io, json, os, sqlite3, sys, tempfile, time, unittest
from contextlib import contextmanager, redirect_stdout
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, 'lib'))
from offsitebackup import cli, config, login  # noqa: E402

FAKE_RESTIC = r'''#!/usr/bin/python3 -I
import json, os, shutil, sys
d = os.path.dirname(os.path.realpath(__file__))
with open(os.path.join(d, 'calls.jsonl'), 'a') as f:
    f.write(json.dumps({'argv': sys.argv[1:], 'repo': os.environ.get('RESTIC_REPOSITORY')}) + '\n')
code = int(open(os.path.join(d, 'exit')).read()) if os.path.exists(os.path.join(d, 'exit')) else 0
a = sys.argv[1:]
if a[0] == 'cat':
    said = open(os.path.join(d, 'says')).read()
    if said == 'hang':
        import time
        time.sleep(30)
    print(said, file=sys.stderr if code else sys.stdout)
elif a[0] == 'backup' and code in (0, 3):
    print(json.dumps({'message_type': 'status', 'percent_done': 0.5}))
    print(json.dumps({'message_type': 'summary', 'snapshot_id': 'abcdef0123', 'files_new': 2,
                      'files_changed': 0, 'total_files_processed': 2, 'data_added': 10, 'total_duration': 1}))
elif a[0] == 'snapshots':
    print(json.dumps(json.load(open(os.path.join(d, 'snapshots.json')))))
elif a[0] == 'restore':
    target = a[a.index('--target') + 1]
    for i, x in enumerate(a):
        if x == '--include':
            src = os.path.join(d, 'repo-content') + a[i + 1]
            os.makedirs(os.path.dirname(target + a[i + 1]), exist_ok=True)
            if os.path.isdir(src):
                shutil.copytree(src, target + a[i + 1])
            elif os.path.exists(src):   # restic restores nothing for an absent path and still exits 0
                shutil.copy(src, target + a[i + 1])
sys.exit(code)
'''
FAKE_UNSHARE = '#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done; shift; exec "$@"\n'
FAKE_MOUNT = '#!/bin/sh\necho "$@" >> "$(dirname "$0")/mounts.txt"\n'


class Temp(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp))
        self.fake = os.path.join(self.tmp, 'fake')
        os.makedirs(self.fake)
        for name, body in (('restic', FAKE_RESTIC), ('unshare', FAKE_UNSHARE), ('mount', FAKE_MOUNT)):
            p = os.path.join(self.fake, name)
            with open(p, 'w') as f:
                f.write(body)
            os.chmod(p, 0o755)
        self.snaps = os.path.join(self.tmp, 'snaps')
        self.data = os.path.join(self.tmp, 'data')
        os.makedirs(self.data)
        self.snap_named(datetime.datetime.now() - datetime.timedelta(minutes=30))
        self.cfg = config.load({
            'repository': 'rclone:remote:repo', 'passwordFile': 'file:/nonexistent/pw',
            'stampFile': os.path.join(self.tmp, 'state', 'last-ok'), 'lockFile': os.path.join(self.tmp, 'lock'),
            'snapshots': [{'mount': self.data, 'dir': self.snaps, 'prefix': '@data.', 'maxAgeHours': 2}],
            'paths': [self.data], 'exclude': [self.data + '/cache'],
            'mustExist': [{'path': self.data + '/app.sqlite', 'minBytes': 100}],
            'limitUploadKiB': 4096})
        for k, v in (('RESTIC', 'restic'), ('UNSHARE', 'unshare'), ('MOUNT', 'mount')):
            setattr(cli, k, os.path.join(self.fake, v))
        cli.VERIFY_TMP = self.tmp

    def snap_named(self, when):
        self.snap = os.path.join(self.snaps, '@data.' + when.strftime('%Y%m%dT%H%M'))
        os.makedirs(self.snap)
        db = sqlite3.connect(os.path.join(self.snap, 'app.sqlite'))
        db.execute('create table t(x)')
        db.executemany('insert into t values (?)', [('x' * 50,)] * 20)
        db.commit()
        db.close()

    def run_cmd(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            if argv[0] == 'run':
                code = cli.cmd_run(self.cfg)
            else:
                code = cli.cmd_verify(self.cfg, list(argv[1:]))
        return code, out.getvalue()

    def calls(self):
        p = os.path.join(self.fake, 'calls.jsonl')
        return [json.loads(x) for x in open(p)] if os.path.exists(p) else []


class Run(Temp):

    def test_a_good_run_binds_the_newest_snapshot_read_only_backs_up_and_writes_the_stamp(self):
        code, out = self.run_cmd('run')
        self.assertEqual(code, 0, out)
        mounts = open(os.path.join(self.fake, 'mounts.txt')).read().split('\n')
        self.assertEqual(mounts[0], f'--bind {self.snap} {self.data}')
        self.assertEqual(mounts[1], f'-o remount,bind,ro {self.data}')
        (call,) = self.calls()
        argv = call['argv']
        self.assertEqual(argv[0], 'backup')
        self.assertEqual(argv[argv.index('--limit-upload') + 1], '4096')
        self.assertIn('source:%s=%s' % (self.data, os.path.basename(self.snap)), argv)
        self.assertTrue(os.path.exists(self.cfg['stampFile']))
        self.assertIn('files 2 new 2', out)

    def test_nested_subvolume_uses_its_own_snapshot_and_releases_it_even_on_refusal(self):
        child = self.data + '/nested'
        os.mkdir(child)
        folder = self.tmp + '/private'
        section = dict({k: v for k, v in self.cfg.items() if v is not None}, passwordFile='file:/unused', paths=[self.data, child],
                       snapshots=[{'mount': child, 'dir': folder, 'onDemand': True}, *self.cfg['snapshots']],
                       mustExist=[{'path': child + '/db', 'minBytes': 4}])
        with self.assertRaises(config.MachineFileError):
            config.load(dict(section, paths=[self.data]))
        with self.assertRaises(config.MachineFileError):
            config.load(dict(section, mustExist=[]))
        self.cfg = config.load(section)
        snapshot = folder + '/fresh'
        os.makedirs(snapshot)
        released = []

        @contextmanager
        def take(snap):
            try:
                yield 'fresh', snapshot
            finally:
                released.append(snap['mount'])

        with mock.patch.object(cli, 'temporary_snapshot', take):
            # Neither a healthy live file nor an old parent copy can stand in for the new snapshot.
            os.mkdir(self.snap + '/nested')
            for root in (child, self.snap + '/nested'):
                with open(root + '/db', 'wb') as f:
                    f.write(b'good')
            self.assertEqual(self.run_cmd('run')[0], 2)
            with open(snapshot + '/db', 'wb'):
                pass
            self.assertEqual(self.run_cmd('run')[0], 2)
            self.assertFalse(os.path.exists(self.cfg['stampFile']))
            self.assertEqual(self.calls(), [])
            with open(snapshot + '/db', 'wb') as f:
                f.write(b'good')
            self.assertEqual(self.run_cmd('run')[0], 0)
        self.assertEqual(released, [child] * 3)
        with open(self.fake + '/mounts.txt') as f:
            self.assertEqual(f.read().splitlines()[::2], [f'--bind {self.snap} {self.data}',
                                                         f'--bind {snapshot} {child}'])

    def test_recovery_checks_all_entries_before_removing_only_our_read_only_snapshots(self):
        names = ['offsite-' + x * 32 for x in 'ab']
        source, other = b's' * 16, b'x' * 16
        good = (1, other, source)
        with mock.patch.object(os, 'listdir', return_value=names), mock.patch.object(os, 'open', return_value=9), \
                mock.patch.object(os, 'close'), mock.patch.object(os, 'fstat', return_value=mock.Mock(st_ino=256)), \
                mock.patch.object(cli, 'subvolume_info') as info, mock.patch.object(cli, 'destroy_snapshot') as drop:
            for bad in ((0, other, source), (1, other, other)):
                info.side_effect = [(0, source, other), good, bad]
                with self.assertRaises(SystemExit):
                    cli.recover_snapshots(7, 8, self.tmp)
                drop.assert_not_called()
            info.side_effect = [(0, source, other), good, good]
            cli.recover_snapshots(7, 8, self.tmp)
            self.assertEqual(drop.call_args_list, [mock.call(7, n) for n in names])

    def test_the_run_never_forgets_prunes_or_creates_a_repository(self):
        self.run_cmd('run')
        for call in self.calls():
            self.assertNotIn(call['argv'][0], ('forget', 'prune', 'init', 'unlock'))
        with open(os.path.join(KIT, 'lib', 'offsitebackup', 'cli.py')) as f:
            src = f.read()
        for word in ("'forget'", "'prune'", "'unlock'"):
            self.assertNotIn(word, src)

    def test_an_old_snapshot_a_missing_or_tiny_database_or_a_failed_restic_writes_no_stamp(self):
        os.rename(self.snap, os.path.join(self.snaps, '@data.20200101T0000'))
        with self.assertRaises(SystemExit) as e:
            self.run_cmd('run')
        self.assertIn('not running', str(e.exception))
        self.snap_named(datetime.datetime.now())
        os.truncate(os.path.join(self.snap, 'app.sqlite'), 10)
        code, out = self.run_cmd('run')
        self.assertEqual(code, 2)
        self.assertIn('less than 100', out)
        os.remove(os.path.join(self.snap, 'app.sqlite'))
        self.assertEqual(self.run_cmd('run')[0], 2)
        self.assertEqual(self.calls(), [])
        self.snap_named(datetime.datetime.now() + datetime.timedelta(minutes=1))
        with open(os.path.join(self.fake, 'exit'), 'w') as f:
            f.write('3')
        code, out = self.run_cmd('run')
        self.assertEqual(code, 3)
        self.assertIn('incomplete', out)
        self.assertFalse(os.path.exists(self.cfg['stampFile']))


class Example(unittest.TestCase):

    def test_the_example_machine_file_section_loads(self):
        with open(os.path.join(os.path.dirname(KIT), 'common', 'machine.example.json')) as f:
            cfg = config.load(json.load(f)['offsite-backup'])
        self.assertEqual(cfg['passwordFile'], '/etc/offsite-backup/restic-password')


class Verify(Temp):

    def put_backup(self, content_from):
        repo = os.path.join(self.fake, 'repo-content') + self.data
        if content_from:
            os.makedirs(repo)
            import shutil
            shutil.copy(os.path.join(content_from, 'app.sqlite'), repo)
        with open(os.path.join(self.fake, 'snapshots.json'), 'w') as f:
            json.dump([{'id': 'f' * 64, 'short_id': 'ffffffff', 'time': '2026-12-22T03:20:00.0Z',
                        'tags': ['offsite-backup', 'source:%s=%s' % (self.data, os.path.basename(self.snap))]}],
                      f)

    def test_verify_compares_with_the_source_snapshot_and_opens_the_database(self):
        self.put_backup(self.snap)
        code, out = self.run_cmd('verify', self.data + '/app.sqlite')
        self.assertEqual(code, 0, out)
        self.assertIn('sha256 same as the source', out)
        self.assertIn('quick_check ok', out)
        self.assertEqual([x for x in os.listdir(self.tmp) if x.startswith('offsite-verify-')], [])

    def test_verify_keeps_a_restored_wal_file_while_it_checks_the_database(self):
        live = os.path.join(self.snap, 'wal.sqlite')
        db = sqlite3.connect(live)
        db.execute('pragma journal_mode=wal')
        db.execute('create table t(x)')
        db.execute("insert into t values ('y')")
        db.commit()
        repo = os.path.join(self.fake, 'repo-content') + self.data
        os.makedirs(repo)
        import shutil
        for name in ('wal.sqlite', 'wal.sqlite-wal'):
            shutil.copy(os.path.join(self.snap, name), repo)
        db.close()   # the source keeps its copy: compare against the files as they were copied
        for name in ('wal.sqlite', 'wal.sqlite-wal'):
            shutil.copy(os.path.join(repo, name), self.snap)
        self.put_backup(None)
        code, out = self.run_cmd('verify', self.data + '/wal.sqlite', self.data + '/wal.sqlite-wal')
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count('sha256 same as the source'), 2, out)

    def test_verify_fails_when_the_restored_copy_differs(self):
        other = os.path.join(self.tmp, 'other')
        os.makedirs(other)
        db = sqlite3.connect(os.path.join(other, 'app.sqlite'))
        db.execute('create table other(y)')
        db.commit()
        db.close()
        self.put_backup(other)
        code, out = self.run_cmd('verify', self.data + '/app.sqlite')
        self.assertEqual(code, 1, out)
        self.assertIn('DIFFERS', out)

    def test_verify_calls_an_absent_path_fine_only_while_its_source_snapshot_can_be_looked_in(self):
        self.put_backup(self.snap)
        absent = self.data + '/app.sqlite-wal'
        code, out = self.run_cmd('verify', self.data + '/app.sqlite', absent)
        self.assertEqual(code, 0, out)
        self.assertIn(f'OK {absent}: not in the source snapshot either', out)
        with open(os.path.join(self.snap, 'app.sqlite-wal'), 'w') as f:
            f.write('x')
        code, out = self.run_cmd('verify', absent)
        self.assertEqual(code, 1, out)
        self.assertIn(f'MISSING {absent}', out)
        os.rename(self.snap, self.snap + '-gone')   # as after every on-demand run, or aged out
        for _ in range(2):
            code, out = self.run_cmd('verify', self.data + '/app.sqlite', absent)
            self.assertEqual(code, 1, out)
            self.assertIn(f'MISSING {absent}', out)
            self.assertIn('source gone (snapshot aged out)', out)   # what was restored is still checked

    def test_verify_of_a_folder_fails_when_a_required_file_below_it_is_absent(self):
        self.put_backup(self.snap)
        repo = os.path.join(self.fake, 'repo-content') + self.data
        self.assertEqual(self.run_cmd('verify', self.data)[0], 0)
        os.unlink(repo + '/app.sqlite')   # an exclusion dropped it
        code, out = self.run_cmd('verify', self.data)
        self.assertEqual((code, out.count('MISSING')), (1, 1), out)
        with open(repo + '/note.txt', 'w') as f:
            f.write('x')   # another file in the folder does not stand in for it
        code, out = self.run_cmd('verify', self.data)
        self.assertEqual(code, 1, out)
        self.assertIn(f'MISSING {self.data}/app.sqlite: required', out)


FAKE_ALERT = '''#!/usr/bin/python3 -I
import os, sys
d = os.path.dirname(os.path.realpath(__file__))
if os.path.exists(os.path.join(d, 'alert-down')):
    sys.exit(1)
with open(os.path.join(d, 'alerts'), 'a') as f:
    f.write(os.environ['FORK_KIT_ALERT_EVENT'] + ' ' + sys.stdin.read() + '\\n')
'''
# what rclone 1.60 under restic 0.16 prints; both lines ask "maybe it has expired?"
TOKEN = ('rclone: Failed to create file system for "private-name:repo": Get "https://storage.example/root": couldn\'t '
         'fetch token - maybe it has expired? - refresh with "rclone config reconnect private-name:": ')
REVOKED = TOKEN + 'oauth2: "invalid_grant" "Token has been expired or revoked."'
OFFLINE = TOKEN + 'Post "https://login.example/t": dial tcp: lookup login.example: no such host'


class LoginCheck(Temp):

    def setUp(self):
        super().setUp()
        alert = os.path.join(self.fake, 'alert')
        self.put(alert, FAKE_ALERT)
        os.chmod(alert, 0o755)
        self.machine = os.path.join(self.tmp, 'machine.json')
        self.put(self.machine, json.dumps({'version': 1, 'alert': {'command': [alert]}}))
        os.chmod(self.machine, 0o644)
        for target, name, value in ((config, 'MACHINE_PATH', self.machine), (config, 'OWNER_UID', os.getuid()),
                                    (login, 'PAUSE_SECONDS', 0), (config, 'load', lambda: self.cfg)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        # the last backup's stamp: no check may touch it
        os.makedirs(os.path.dirname(self.cfg['stampFile']))
        self.put(self.cfg['stampFile'], 'yesterday')

    def put(self, path, text):
        with open(path, 'w') as f:
            f.write(text)

    def check(self, says, code=1):
        self.put(os.path.join(self.fake, 'says'), says)
        self.put(os.path.join(self.fake, 'exit'), str(code))
        out = io.StringIO()
        with redirect_stdout(out):
            result = cli.main(['login-check'])
        self.assertNotIn('private-name', out.getvalue())
        with open(self.cfg['stampFile']) as f:
            self.assertEqual(f.read(), 'yesterday')
        return result

    def works(self):
        return self.check('{"version": 2, "id": "abc"}', 0)

    def events(self):
        p = os.path.join(self.fake, 'alerts')
        if not os.path.exists(p):
            return []
        with open(p) as f:
            text = f.read()
        self.assertNotIn('private-name', text)
        return [line.split()[0] for line in text.splitlines()]

    def test_a_rejected_login_is_told_once_and_so_is_its_recovery(self):
        self.assertEqual(self.works(), 0)
        self.assertEqual(self.events(), [])
        self.assertEqual(self.check(REVOKED), 0)
        self.assertEqual(len(self.calls()), 2)    # a rejected login is not tried again
        self.assertEqual(self.check(REVOKED), 0)
        self.assertEqual(self.events(), ['login-rejected'])
        self.works()
        self.works()
        self.assertEqual(self.events(), ['login-rejected', 'login-recovered'])
        self.check(REVOKED)                       # a new failure is told again
        self.assertEqual(self.events()[2:], ['login-rejected'])
        for call in self.calls():                 # only the small read, without a lock in the repository
            self.assertEqual(call['argv'], ['cat', 'config', '--no-lock', '--no-cache'])

    def test_no_network_and_a_timeout_are_not_a_rejected_login(self):
        self.check(OFFLINE)
        self.assertEqual(len(self.calls()), login.TRIES)
        with mock.patch.object(login, 'TRY_SECONDS', 0.3):
            start = time.monotonic()
            self.assertEqual(self.check('hang'), 0)
            self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(self.events(), ['login-network'])
        self.check(REVOKED)                       # another cause needs another action: told too
        self.check(OFFLINE)
        self.assertEqual(self.events(), ['login-network', 'login-rejected'])

    def test_an_empty_answer_or_an_unknown_error_is_a_failure_of_its_own(self):
        self.check('', 0)
        self.check('Fatal: wrong password or no key found')
        self.assertEqual(self.events(), ['login-other'])

    def test_a_check_that_stops_half_way_or_cannot_tell_leaves_it_to_the_next_one(self):
        for target, name in ((login, 'read_once'), (os, 'replace')):   # before the answer, and after the alert
            with mock.patch.object(target, name, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.check(REVOKED)
        self.assertEqual(self.events(), ['login-rejected'])
        down = os.path.join(self.fake, 'alert-down')
        self.put(down, '')
        self.assertEqual(self.check(REVOKED), 1)
        os.remove(down)
        self.check(REVOKED)
        self.assertEqual(self.events(), ['login-rejected'] * 2)
        self.put(down, '')
        self.assertEqual(self.works(), 1)         # the recovery is not lost either
        os.remove(down)
        self.works()
        self.assertEqual(self.events()[2:], ['login-recovered'])

    def test_a_second_check_at_once_stops_and_no_alert_channel_is_an_error(self):
        with open(os.path.join(os.path.dirname(self.cfg['stampFile']), 'login-check.lock'), 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.check(REVOKED), 0)
        self.put(self.machine, '{"version": 1}')
        self.assertEqual(self.check(REVOKED), 2)
        self.assertEqual(self.calls(), [])


if __name__ == '__main__':
    unittest.main()
