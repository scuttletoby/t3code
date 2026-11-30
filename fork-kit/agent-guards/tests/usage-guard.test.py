"""The T3 start hook reads the requested instance's usage and recent typed stops."""
import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

GUARD = Path(__file__).resolve().parents[1] / 'bin' / 'usage-guard'
READER = GUARD.parents[2] / 'common' / 't3_codex_usage.py'
NOW = datetime.datetime.now(datetime.timezone.utc)


class UsageGuard(unittest.TestCase):
    def test_start_decisions(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            caches = home / 'caches'
            caches.mkdir()
            db = home / 'userdata' / 'statev2.sqlite'
            db.parent.mkdir()
            with sqlite3.connect(db) as conn:
                conn.executescript("""
                    CREATE TABLE orchestration_v2_projection_runs (
                        run_id TEXT PRIMARY KEY, provider_instance_id TEXT, status TEXT, completed_at TEXT,
                        payload_json TEXT);
                    CREATE TABLE orchestration_v2_projection_turn_items (
                        turn_item_id TEXT PRIMARY KEY, run_id TEXT, node_id TEXT, type TEXT, status TEXT,
                        updated_at TEXT, ordinal INTEGER, payload_json TEXT);
                """)
                for instance, failure, age in (
                    ('codex_spent', 'usage_limit', 1),
                    ('codex_old', 'usage_limit', 3),
                    ('codex_other_error', 'unknown', 1),
                ):
                    completed = (NOW - datetime.timedelta(hours=age)).isoformat()
                    conn.execute('INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, ?, ?, ?)',
                                 (instance, instance, 'failed', completed, '{"rootNodeId":"root"}'))
                    conn.execute('INSERT INTO orchestration_v2_projection_turn_items VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                                 (instance, instance, 'root', 'error', 'failed', completed, 1,
                                  json.dumps({'failure': {'class': failure}})))
            cfg = home / 'guard.json'
            cfg.write_text(json.dumps({
                'cacheDir': str(caches), 'stateDatabase': str(db), 'unsupportedCooldownHours': 2,
                'remoteCodexUsage': {'linked': [sys.executable, '-I', '-B', str(READER), '--t3-home', str(home)]},
            }))
            unsupported = {'unavailable': {'reason': 'unsupported'}}
            full = {'checkedAt': NOW.isoformat(), 'windows': [{'usedPercent': 99}]}
            for instance, limit, reason, env in (
                ('codex_new', unsupported, None, None),
                ('codex_spent', unsupported, 'usage limit until', 'linked'),
                ('codex_old', unsupported, None, None),
                ('codex_other_error', unsupported, None, None),
                ('codex_unknown', {'unavailable': {'reason': 'error'}}, 'no usage reading', None),
                ('codex_measured', full, 'is full', None),
                ('claudeAgent', full, 'is full', None),
            ):
                with self.subTest(instance=instance):
                    (caches / (instance + '.json')).write_text(json.dumps({'usageLimits': limit}))
                    event = {'tool_name': 'mcp__t3_code__delegate_task',
                             'tool_input': {'target': {'providerInstanceId': instance, 'environmentId': env}}}
                    result = subprocess.run([sys.executable, '-I', '-B', str(GUARD)], input=json.dumps(event),
                                            capture_output=True, text=True,
                                            env=dict(os.environ, USAGE_GUARD_CONFIG=str(cfg)))
                    self.assertEqual(result.returncode, 2 if reason else 0, result.stderr)
                    if reason:
                        self.assertIn(reason, result.stderr)


if __name__ == '__main__':
    unittest.main()
