"""offsite-backup run and verify against fake restic, unshare and mount, in a temporary folder. No root.

  python3 -I -B fork-kit/offsite-backup/tests/offsite.test.py
"""
import datetime, hashlib, io, json, os, sqlite3, sys, tempfile, unittest
from contextlib import contextmanager, redirect_stdout
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, 'lib'))
from offsitebackup import cli, config  # noqa: E402

FAKE_RESTIC = r'''#!/usr/bin/python3 -I
import json, os, shutil, sys
d = os.path.dirname(os.path.realpath(__file__))
with open(os.path.join(d, 'calls.jsonl'), 'a') as f:
    f.write(json.dumps({'argv': sys.argv[1:], 'repo': os.environ.get('RESTIC_REPOSITORY')}) + '\n')
code = int(open(os.path.join(d, 'exit')).read()) if os.path.exists(os.path.join(d, 'exit')) else 0
a = sys.argv[1:]
if a[0] == 'backup' and code in (0, 3):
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


if __name__ == '__main__':
    unittest.main()
