"""Private temporary archives, including the two commit boundaries."""
import gzip
import io
import json
import os
import plistlib
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import archive
import install


class Archive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        self.home = Path(tmp.name)
        self.root = self.home / '.local/share/t3-log-archive/v2'
        self.queue = self.home / '.archive-v1'
        self.queue.mkdir()
        self.db = archive.producer(self.queue)
        self.addCleanup(self.db.close)
        self.now = int(time.time()*1000)
        self.day = archive.date(self.now)
        for kind in archive.KINDS:
            self.db.execute('INSERT INTO beats VALUES(?,?,1)', (kind, self.now))
            self.db.execute('INSERT INTO days VALUES(?,?,?,?,?)', (kind, self.day,
                            self.now - self.now % archive.DAY, self.now, int(kind == 'trace')))
        self.db.commit()
        space = patch.object(archive, 'RESERVE', 0)
        space.start()
        self.addCleanup(space.stop)

    def add(self, kind='provider', age=0):
        base = self.home / kind
        base.write_bytes(b'original')
        st = base.stat()
        key = f'{st.st_dev}-{st.st_ino}-1'
        pin = self.queue / (key + '.pin')
        os.link(base, pin)
        at = self.now - age * archive.DAY
        with self.db:
            self.db.execute("INSERT INTO pins(id,pos,reason) VALUES(?,8,'idle')", (key,))
            self.db.execute("""INSERT INTO receipts(stream,generation,kind,pin,lo,hi,reason,at,mtime)
                VALUES(?,1,?,?,0,8,'idle',?,?)""", (kind, kind, key, at, at))
        with base.open('ab') as f:
            f.write(b'new')
        return pin

    def collect(self):
        return archive.run(self.home, self.queue, self.root)

    def scheduled(self, command, status=0):
        output = io.StringIO()
        with (
            patch.object(Path, 'home', return_value=self.home),
            patch.object(sys, 'argv', command[2:]),
            redirect_stdout(output),
        ):
            self.assertEqual(archive.main(), status, output.getvalue())
        return json.loads(output.getvalue())

    def install_linux(self):
        folder = self.home / '.config/systemd/user'
        folder.mkdir(parents=True)
        service = folder / 't3-log-archive.service'
        service.write_text('[Service]\nType=oneshot\nExecStart=/bin/cp "%h/live" "%h/old copy"\n')
        command = [sys.executable, '-IB', archive.__file__, 'collect', '--logs', str(self.home)]
        with patch.object(subprocess, 'run'):
            install.linux(self.home, command)
            install.linux(self.home, command)
        dropin = folder / 't3-log-archive.service.d/90-receipts.conf'
        line = dropin.read_text().split('ExecStart=')[-1]
        return shlex.split(line.replace('%h', str(self.home)))

    def test_waiting_keeps_the_old_timer_command_across_reinstall(self):
        with self.db:
            self.db.execute('DELETE FROM beats')
            self.db.execute('DELETE FROM days')
        command = self.install_linux()
        (self.home / 'live').write_bytes(b'before')
        result = self.scheduled(command)
        self.assertEqual((self.home / 'old copy').read_bytes(), b'before')
        self.assertEqual(result['streams'], dict.fromkeys(archive.KINDS, 'waiting-for-first-writer'))
        self.assertTrue(archive.health(self.queue, self.root)['ok'])
        (self.home / 'live').unlink()
        self.assertFalse(self.scheduled(command, 1)['legacyOk'])

    def test_handoff_covers_partial_start_and_overlaps_once(self):
        command = self.install_linux()
        with self.db:
            self.db.execute("DELETE FROM beats WHERE kind='provider'")
        live = self.home / 'live'
        live.write_bytes(b'partial')
        self.add('trace')
        self.assertFalse(self.scheduled(command)['handoff'])
        self.assertEqual((self.home / 'old copy').read_bytes(), b'partial')
        with self.db:
            self.db.execute("INSERT INTO beats VALUES('provider',?,1)", (self.now,))
        self.add('provider')
        live.write_bytes(b'boundary')
        self.assertTrue(self.scheduled(command)['handoff'])
        live.write_bytes(b'after')
        self.assertEqual(self.scheduled(command)['receipts'], 2)
        self.assertEqual((self.home / 'old copy').read_bytes(), b'boundary')
        for path in ('trace/1.gz', 'provider/2.gz'):
            self.assertEqual(gzip.decompress((self.root / path).read_bytes()), b'original')

    def test_stopped_writer_resumes_old_collection_but_fails_service(self):
        command = self.install_linux()
        live = self.home / 'live'
        live.write_bytes(b'first')
        self.assertTrue(self.scheduled(command)['handoff'])
        with self.db:
            self.db.execute("UPDATE beats SET running=0 WHERE kind='trace'")
            self.db.execute("UPDATE beats SET at=at-180001 WHERE kind='provider'")
        live.write_bytes(b'rollback')
        self.assertFalse(archive.health(self.queue, self.root)['ok'])
        result = self.scheduled(command, 1)
        self.assertEqual(result['streams'], dict.fromkeys(archive.KINDS, 'outage'))
        self.assertEqual((self.home / 'old copy').read_bytes(), b'rollback')

    def test_launch_agent_retries_interrupted_switch_without_losing_old_command(self):
        folder = self.home / 'Library/LaunchAgents'
        folder.mkdir(parents=True)
        label = 'local.t3-log-archive'
        original = folder / (label + '.plist')
        legacy = ['/bin/cp', str(self.home / 'live'), str(self.home / 'old copy')]
        original.write_bytes(plistlib.dumps({'Label': label, 'ProgramArguments': legacy}))
        kit = self.home / '.local/share/fork-kit/log-archive'
        kit.mkdir(parents=True)
        command = [sys.executable, '-IB', archive.__file__, 'collect', '--logs', str(self.home)]
        loaded = {label}

        def launchctl(args, **kwargs):
            action, target = args[1:3]
            name = target.split('/')[-1]
            if action == 'print':
                return subprocess.CompletedProcess(args, int(name not in loaded))
            if action == 'bootstrap':
                loaded.add(args[3].stem)
                raise InterruptedErrorForTest
            self.assertEqual(action, 'bootout')
            loaded.remove(name)
            self.assertTrue(loaded)

        with patch.object(subprocess, 'run', side_effect=launchctl):
            with self.assertRaises(InterruptedErrorForTest):
                install.mac(self.home, command)
            self.assertTrue(original.exists())
            install.mac(self.home, command)
            install.mac(self.home, command)
        (agent,) = folder.glob('*.plist')
        self.assertEqual(loaded, {agent.stem})
        self.assertEqual(
            plistlib.loads(agent.read_bytes())['ProgramArguments'], [*command, '--legacy', *legacy]
        )

    def test_collector_provisions_once_and_recovers_interrupted_setup(self):
        source = self.queue / 'producer.sqlite'
        self.db.close()
        source.unlink()
        interrupted = archive.PRODUCER_SCHEMA[:2] + ('INVALID',)
        with patch.object(archive, 'PRODUCER_SCHEMA', interrupted), self.assertRaises(sqlite3.OperationalError):
            self.collect()
        self.assertEqual(source.stat().st_mode & 0o777, 0o600)
        self.assertEqual(source.stat().st_uid, os.getuid())
        db = sqlite3.connect(source)
        self.addCleanup(db.close)
        self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 0)
        self.assertFalse(db.execute('SELECT name FROM sqlite_master').fetchall())
        self.assertTrue(self.collect()['ok'])  # No writer heartbeat yet.
        self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
        with db:
            db.execute("INSERT INTO pins(id,pos) VALUES('keep',42)")
        archive.producer(self.queue).close()
        self.assertEqual(db.execute('SELECT pos FROM pins').fetchone()[0], 42)
        db.execute('PRAGMA user_version=9')
        with self.assertRaises(ValueError):
            self.collect()
        self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 9)

    def test_failed_open_overrides_a_recent_running_heartbeat(self):
        self.assertTrue(self.collect()['ok'])
        outage = self.queue / 'provider.outage'
        outage.touch()
        check = subprocess.run([sys.executable, '-IB', archive.__file__, 'health',
                                '--logs', str(self.home)], env={'HOME': str(self.home)},
                               capture_output=True, check=False)
        self.assertEqual(check.returncode, 1)
        cached = json.loads(check.stdout)
        self.assertFalse(cached['ok'])
        self.assertEqual(cached['streams']['provider'], 'outage')
        result = self.collect()
        self.assertFalse(result['ok'])
        self.assertEqual(result['streams']['provider'], 'outage')
        self.assertIn(self.day, result['incomplete'])
        outage.unlink()
        self.assertTrue(self.collect()['ok'])

    def test_idle_outage_old_index_and_empty_days(self):
        health = self.collect()
        self.assertTrue(health['ok'])
        self.assertEqual(health['streams'], {'trace': 'no-rotations', 'provider': 'no-workload'})
        self.assertEqual(len(health['incomplete']), 29)

        midnight = self.now - self.now % archive.DAY + archive.DAY
        tomorrow = archive.date(midnight)
        with patch.object(time, 'time', return_value=midnight // 1000 + 6) as clock:
            with self.db:
                self.db.execute('UPDATE beats SET at=?', (midnight - 30000,))
                self.db.execute('UPDATE days SET last=?', (midnight - 30000,))
            health = self.collect()
            self.assertTrue(health['ok'])
            self.assertEqual(health['streams'], dict.fromkeys(archive.KINDS, 'no-workload'))
            self.assertNotIn(tomorrow, health['incomplete'])

            with self.db:
                self.db.execute('UPDATE beats SET at=?', (midnight - 180000,))
            health = self.collect()
            self.assertFalse(health['ok'])
            self.assertEqual(health['streams'], dict.fromkeys(archive.KINDS, 'outage'))
            self.assertIn(tomorrow, health['incomplete'])

            clock.return_value = midnight // 1000 + 181
            with self.db:
                self.db.execute('UPDATE beats SET at=?', (midnight + 180000,))
            self.assertEqual(self.collect()['streams']['trace'], 'outage')

        index = self.home / '.local/state/t3-log-archive/archived.sha256'
        index.parent.mkdir(parents=True)
        index.write_text('a'*64)
        with self.db:
            self.db.execute('UPDATE beats SET running=0, at=?', (self.now,))
        health = self.collect()
        self.assertFalse(health['ok'])
        self.assertEqual(health['legacyMissing'], 1)
        self.assertEqual(health['streams']['trace'], 'outage')
        self.assertIn(self.day, health['incomplete'])

    def test_busy_ack_resumes_from_published_copy(self):
        pin = self.add()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.assertTrue(self.collect()['busy'])
            self.assertEqual(self.db.execute('SELECT ack FROM receipts').fetchone()[0], 0)
            self.assertTrue(pin.exists())
            out = self.root / 'provider/1.gz'
            inode = out.stat().st_ino
        finally:
            self.db.rollback()
        result = self.collect()
        self.assertTrue(result['ok'])
        self.assertNotIn(self.day, result['incomplete'])
        self.assertEqual(self.db.execute('SELECT ack FROM receipts').fetchone()[0], 1)
        self.assertEqual(self.collect()['bytes'], 8)
        self.assertEqual(out.stat().st_ino, inode)

    def test_crash_after_link_and_after_index(self):
        self.add()
        out = self.root / 'provider/1.gz'
        with patch.object(archive, 'publish', side_effect=self.interrupt(archive.publish)):
            with self.assertRaises(InterruptedErrorForTest):
                self.collect()
        self.assertEqual(gzip.decompress(out.read_bytes()), b'original')
        inode = out.stat().st_ino
        with self.db:
            self.db.execute("""CREATE TRIGGER stop BEFORE UPDATE ON receipts
                               BEGIN SELECT RAISE(FAIL,'crash'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.collect()
        with self.db:
            self.db.execute('DROP TRIGGER stop')
        self.assertEqual(self.collect()['receipts'], 1)
        self.assertEqual(out.stat().st_ino, inode)
        self.assertEqual(self.collect()['bytes'], 8)
        self.assertEqual(out.stat().st_mode & 0o077, 0)
        (self.root / 'inventory.sqlite').unlink()
        self.assertEqual(self.collect()['bytes'], 8)
        out.unlink()
        self.assertTrue(self.collect()['ok'])
        self.assertEqual(gzip.decompress(out.read_bytes()), b'original')

    @staticmethod
    def interrupt(fn):
        def stop(*args):
            fn(*args)
            raise InterruptedErrorForTest
        return stop

    def test_backpressure_and_lost_acknowledged_object(self):
        pin = self.add()
        with patch.object(archive, 'RESERVE', 2**62):
            self.assertTrue(self.collect()['pressure'])
            self.assertEqual(self.db.execute('SELECT ack FROM receipts').fetchone()[0], 0)
        self.assertTrue(pin.exists())
        self.assertTrue(self.collect()['ok'])
        pin.unlink()
        (self.root / 'provider/1.gz').unlink()
        health = self.collect()
        self.assertFalse(health['ok'])
        self.assertEqual(health['bytes'], 8)
        self.assertIn(self.day, health['incomplete'])

    def test_log_that_grows_without_a_seal_fails(self):
        # Never sealed: no pins row, and every other fact looks healthy.
        live = self.home / 'server.trace.ndjson'
        live.touch()
        st = live.stat()
        os.link(live, self.queue / f'{st.st_dev}-{st.st_ino}-1.pin')
        self.assertTrue(self.collect()['ok'])
        os.truncate(live, archive.STUCK + 1)
        result = self.collect()
        self.assertEqual((result['ok'], result['stuck']), (False, 1))
        self.assertEqual(result['streams']['trace'], 'no-rotations')
        # Its last name goes without a receipt: never silent, and the pin stays.
        os.truncate(live, 1)
        self.assertEqual(self.collect()['errors'], 0)
        live.unlink()
        self.assertEqual(self.collect()['errors'], 1)
        self.assertEqual(len(list(self.queue.glob('*.pin'))), 1)

    def test_only_a_shrinking_backlog_passes(self):
        def queue(count):
            with self.db:
                for _ in range(count):
                    self.db.execute("""INSERT INTO receipts(stream,generation,kind,pin,lo,hi,reason,at,mtime)
                        SELECT stream,max(generation)+1,kind,pin,0,8,'idle',at,mtime FROM receipts""")
        self.add()
        queue(3)
        with patch.object(archive, 'BATCH', 1):
            first, second = self.collect(), self.collect()
            self.assertEqual([(r['ok'], r['draining'], r['pending']) for r in (first, second)],
                             [(True, True, 3), (True, True, 2)])
            queue(1)
            stalled = self.collect()
            self.assertEqual((stalled['ok'], stalled['pending']), (False, 2))
        self.assertTrue(self.collect()['ok'])

    def test_interrupted_retirement_releases_only_acknowledged_pins(self):
        pin = self.add()
        (self.home / 'provider').unlink()
        with pin.open('r+b') as handle:
            handle.truncate(8)
        with self.db:
            self.db.execute("UPDATE pins SET reason='evict'")
            self.db.execute("CREATE TRIGGER stop BEFORE DELETE ON pins BEGIN SELECT RAISE(FAIL,'crash'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.collect()
        self.assertFalse(pin.exists())
        with self.db:
            self.db.execute('DROP TRIGGER stop')
        self.assertTrue(self.collect()['ok'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM pins').fetchone()[0], 0)
        self.assertEqual(gzip.decompress((self.root / 'provider/1.gz').read_bytes()), b'original')

    def test_only_new_trace_objects_expire(self):
        self.add('provider', 40)
        self.add('trace', 40)
        self.collect()
        old = self.root / 'trace/legacy.zst'
        old.touch()
        self.assertEqual(self.collect()['receipts'], 2)
        self.assertTrue((self.root / 'provider/1.gz').is_file())
        self.assertFalse((self.root / 'trace/2.gz').exists())
        self.assertTrue(old.exists())


class InterruptedErrorForTest(Exception):
    pass


if __name__ == '__main__':
    unittest.main()
