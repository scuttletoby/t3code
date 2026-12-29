"""Tests for fork-kit/common/measurement.py: opt-in private outbox, allowlist projection, rotation, torn writes,
lock contention and disk-full resilience.

  python3 -I -B fork-kit/common/tests/measurement.test.py
"""
import fcntl
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

COMMON = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, COMMON)
import measurement  # noqa: E402


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='measurement-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.log = os.path.join(self.tmp, 'measured.jsonl')
        self.outbox = os.path.join(self.tmp, '.measurements')

    def _make_outbox(self, mode=0o700):
        os.mkdir(self.outbox, mode)
        os.chmod(self.outbox, mode)

    def test_opt_in_does_nothing_without_folder_and_refuses_non_private_or_symlink(self):
        measurement.record(self.log, {'at': '2026-12-27T00:00:00Z', 'kind': 'build', 'peakMb': 512})
        self.assertFalse(os.path.exists(self.outbox))

        # World/group readable directory is refused cleanly without raising.
        self._make_outbox(0o755)
        with mock.patch('sys.stderr'):
            measurement.record(self.log, {'at': '2026-12-27T00:00:00Z', 'kind': 'build', 'peakMb': 512})
        self.assertEqual(os.listdir(self.outbox), [])

        # Symlink is refused cleanly.
        shutil.rmtree(self.outbox)
        target = os.path.join(self.tmp, 'real')
        os.mkdir(target, 0o700)
        os.symlink(target, self.outbox)
        with mock.patch('sys.stderr'):
            measurement.record(self.log, {'at': '2026-12-27T00:00:00Z', 'kind': 'build', 'peakMb': 512})
        self.assertEqual(os.listdir(target), [])

    def test_projection_allowlists_only_metadata_and_strips_secrets_and_paths(self):
        raw = {
            'at': '2026-12-27T10:00:00Z',
            'id': '0123456789abcdef',
            'kind': 'build',
            'peakMb': 900,
            'seconds': 12.5,
            'project': 'owner/private-repo',
            'commit': 'a' * 40,
            'argv': ['secret-cmd', '--token=supersecret'],
            'prompt': 'user prompt text must never enter outbox',
            'cwd': '/home/alice/secret/path',
            'refused': {'memory': {'n': 2, 's': 4.5}, 'bad_reason': {'s': 9}},
        }
        out = measurement.project('runs', raw)
        self.assertEqual(out['call'], '0123456789abcdef')
        self.assertEqual(out['peakMb'], 900)
        self.assertEqual(out['commit'], 'a' * 40)
        self.assertNotEqual(out['project'], 'owner/private-repo')
        self.assertEqual(len(out['project']), 24)
        for forbidden in ('argv', 'prompt', 'cwd', 'secret', 'alice'):
            self.assertNotIn(forbidden, json.dumps(out))

        wait = measurement.project('waits', raw)
        self.assertEqual(wait['refused_memory'], 4.5)
        self.assertNotIn('refused_bad_reason', wait)

        # Growth handles both new format (growMb + otherGrowMb), legacy (growMb only), and scope read error (None).
        self.assertEqual(measurement.project('growth', {'atS': 100, 'growMb': [10, 20], 'otherGrowMb': [5]})['growthMb'], 35)
        self.assertEqual(measurement.project('growth', {'atS': 100, 'growMb': [10, 20]})['growing'], 2)
        self.assertNotIn('growthMb', measurement.project('growth', {'atS': 100, 'growMb': None, 'otherGrowMb': None}))

        # Slot-filler links pseudonymize machine names and track failures.
        links = measurement.project('links', {'at': '2026-12-27T10:00:00Z', 'ms': {'host-1': 42, 'host-2': 99}, 'failed': ['host-2']})
        self.assertNotIn('host-1', json.dumps(links))
        self.assertEqual(sorted(links['ms'].values()), [[42, False], [99, True]])

    def test_rotation_crash_between_link_and_unlink_and_torn_tail_recovery(self):
        self._make_outbox()
        with mock.patch.object(measurement, 'LIMIT', 1):
            for i in range(4):
                measurement.record(self.log, {'at': f'2026-12-27T10:00:0{i}Z', 'kind': 'test', 'peakMb': 100 + i})
        ready = sorted(n for n in os.listdir(self.outbox) if n.endswith('.ready'))
        opens = [n for n in os.listdir(self.outbox) if n.endswith('.open')]
        self.assertEqual(len(ready), 3)
        self.assertEqual(len(opens), 1)
        # All 4 rows share one generation and strictly consecutive sequences 1..4.
        rows = []
        for name in ready + opens:
            with open(os.path.join(self.outbox, name), 'rb') as f:
                rows.extend(json.loads(ln) for ln in f.read().splitlines())
        rows.sort(key=lambda r: r['seq'])
        self.assertEqual([r['seq'] for r in rows], [1, 2, 3, 4])
        self.assertEqual(len({r['gen'] for r in rows}), 1)
        # Permissions stay private (0600).
        st = os.stat(os.path.join(self.outbox, opens[0]))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)

        # Simulate a crash right after os.link(active, sealed) before os.unlink(active):
        active_path = os.path.join(self.outbox, opens[0])
        with open(active_path, 'rb') as f:
            last = json.loads(f.read().splitlines()[-1])
        st = os.stat(active_path)
        sealed_name = f"runs.0.{last['gen']}.{st.st_ino}.{last['seq']}.ready"
        os.link(active_path, os.path.join(self.outbox, sealed_name))
        measurement.record(self.log, {'at': '2026-12-27T10:00:05Z', 'kind': 'test', 'peakMb': 105})
        with open(active_path, 'rb') as f:
            nxt = json.loads(f.read().splitlines()[-1])
        self.assertEqual((nxt['gen'], nxt['seq'], nxt['first']), (last['gen'], 5, 5))

        # Simulate a torn write on the active segment: next write seals damaged file and starts a fresh generation.
        with open(active_path, 'ab') as f:
            f.write(b'{"v":1,"gen":"torn')
        measurement.record(self.log, {'at': '2026-12-27T10:00:06Z', 'kind': 'test', 'peakMb': 106})
        with open(active_path, 'rb') as f:
            fresh = json.loads(f.read().splitlines()[-1])
        self.assertNotEqual(fresh['gen'], last['gen'])
        self.assertEqual((fresh['seq'], fresh['first']), (1, 1))

    def test_busy_lane_uses_next_lane_and_disk_full_never_raises(self):
        self._make_outbox()
        lock0 = os.path.join(self.outbox, 'runs.0.lock')
        with open(lock0, 'wb') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            measurement.record(self.log, {'at': '2026-12-27T10:00:00Z', 'kind': 'test', 'peakMb': 50})
        self.assertTrue(os.path.exists(os.path.join(self.outbox, 'runs.1.open')))

        # Disk full or OSError prints warning to stderr and never raises to caller.
        with mock.patch.object(measurement, 'append', side_effect=OSError(28, 'No space left on device')):
            with mock.patch('sys.stderr') as err:
                measurement.record(self.log, {'at': '2026-12-27T10:00:01Z', 'kind': 'test', 'peakMb': 51})
                self.assertTrue(err.write.called)


if __name__ == '__main__':
    unittest.main()
