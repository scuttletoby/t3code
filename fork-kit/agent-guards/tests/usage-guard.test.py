"""The T3 start hook reads the requested instance's usage and recent typed stops."""
from contextlib import closing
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
NOW = datetime.datetime(2026, 11, 21, 12, 0, tzinfo=datetime.timezone.utc)
RUN_GUARD = """
import datetime, runpy, sys

class PinnedClock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromisoformat(sys.argv[2]).astimezone(tz)

datetime.datetime = PinnedClock
runpy.run_path(sys.argv[1], run_name="__main__")
"""


class UsageGuard(unittest.TestCase):
    def test_start_decisions(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / '.t3'
            caches = home / 'caches'
            caches.mkdir(parents=True)
            db = home / 'userdata' / 'statev2.sqlite'
            db.parent.mkdir()
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript("""
                    PRAGMA journal_mode = WAL;
                    CREATE TABLE orchestration_v2_projection_runs (
                        run_id TEXT PRIMARY KEY, provider_instance_id TEXT, status TEXT, completed_at TEXT,
                        payload_json TEXT);
                    CREATE TABLE orchestration_v2_projection_turn_items (
                        turn_item_id TEXT PRIMARY KEY, run_id TEXT, node_id TEXT, type TEXT, status TEXT,
                        updated_at TEXT, ordinal INTEGER, payload_json TEXT);
                """)
                for instance, failure, offset in (
                    ('codex_spent', 'usage_limit', -3600),
                    ('codex_old', 'usage_limit', -10800),
                    ('codex_other_error', 'unknown', -3600),
                    ('codex_skewed', 'usage_limit', 1),
                    ('codex_future', 'usage_limit', 3600),
                ):
                    completed = (NOW + datetime.timedelta(seconds=offset)).isoformat()
                    conn.execute('INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, ?, ?, ?)',
                                 (instance, instance, 'failed', completed, '{"rootNodeId":"root"}'))
                    conn.execute('INSERT INTO orchestration_v2_projection_turn_items VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                                 (instance, instance, 'root', 'error', 'failed', completed, 1,
                                  json.dumps({'failure': {'class': failure}})))
            cfg = home / 'guard.json'
            config = {
                'stateDatabase': str(db), 'unsupportedCooldownHours': 2,
                'inheritByConfigDir': {str(home / 'claude'): 'claudeAgent_alt'},
                'remoteCodexUsage': {'linked': [sys.executable, '-I', '-B', str(READER), '--t3-home', str(home)]},
            }
            unsupported = {'unavailable': {'reason': 'unsupported'}}
            full = {'checkedAt': NOW.isoformat(), 'windows': [{'usedPercent': 100}]}
            future_read = {'checkedAt': (NOW + datetime.timedelta(minutes=5)).isoformat(),
                           'windows': [{'usedPercent': 10}]}
            missing_pct = {'checkedAt': NOW.isoformat(), 'windows': [{'id': 'primary'}]}
            for instance, limit in (
                ('codex_new', unsupported), ('codex_spent', unsupported), ('codex_old', unsupported),
                ('codex_other_error', unsupported), ('codex_skewed', unsupported), ('codex_future', unsupported),
                ('codex_unknown', {'unavailable': {'reason': 'error'}}), ('codex', full),
                ('codex_ahead_clock', future_read), ('codex_missing_pct', missing_pct),
                ('custom_instance', full), ('claudeAgent', full),
                ('claudeAgent_alt', {'checkedAt': NOW.isoformat(), 'windows': [{'usedPercent': 10}]}),
            ):
                (caches / (instance + '.json')).write_text(json.dumps({'usageLimits': limit}))

            delegate = 'mcp__t3_code__delegate_task'
            launch = 'mcp__t3_code__t3_thread_launch'
            for label, tool, inp, cache, reason in (
                ('new', delegate, {'target': {'providerInstanceId': 'codex_new'}}, {}, None),
                ('spent', delegate, {'target': {'providerInstanceId': 'codex_spent', 'environmentId': 'linked'}},
                 {}, 'usage limit until'),
                ('old', delegate, {'target': {'providerInstanceId': 'codex_old'}}, {}, None),
                ('other error', delegate, {'target': {'providerInstanceId': 'codex_other_error'}}, {}, None),
                ('clock skew', delegate, {'target': {'providerInstanceId': 'codex_skewed', 'environmentId': 'linked'}},
                 {}, 'usage limit until'),
                ('far future', delegate, {'target': {'providerInstanceId': 'codex_future'}}, {}, None),
                ('unknown', delegate, {'target': {'providerInstanceId': 'codex_unknown'}}, {}, 'no usage reading'),
                ('ahead of clock', delegate, {'target': {'providerInstanceId': 'codex_ahead_clock'}}, {}, 'ahead of clock'),
                ('missing usedPercent', delegate, {'target': {'providerInstanceId': 'codex_missing_pct'}}, {}, 'corrupt'),
                ('measured', delegate, {'target': {'providerInstanceId': 'codex'}}, {}, 'is full'),
                ('model provider', launch, {'modelSelection': {'provider': 'codex', 'model': 'test-model'}},
                 {}, 'codex is full'),
                ('JSON target', delegate, {'target': '{"providerInstanceId":"custom_instance","driverKind":"codex"}'},
                 {}, 'custom_instance is full'),
                ('malformed target', delegate, {'target': '{'}, {}, 'target'),
                ('non-object target', delegate, {'target': 'null'}, {}, 'target'),
                ('absolute path', delegate, {'target': {'providerInstanceId': 'claudeAgent'}},
                 {'cacheDir': str(caches)}, 'claudeAgent_alt 10%'),
                ('tilde path', delegate, {'target': {'providerInstanceId': 'claudeAgent'}},
                 {'cacheDir': '~/.t3/caches'}, 'claudeAgent_alt 10%'),
                ('omitted path', delegate, {'target': {'providerInstanceId': 'claudeAgent'}}, {}, 'claudeAgent_alt 10%'),
                ('null path', delegate, {'target': {'providerInstanceId': 'claudeAgent'}},
                 {'cacheDir': None}, 'claudeAgent_alt 10%'),
                ('invalid path', delegate, {'target': {'providerInstanceId': 'claudeAgent'}},
                 {'cacheDir': 42}, 'cacheDir'),
            ):
                with self.subTest(case=label):
                    cfg.write_text(json.dumps({**config, **cache}))
                    event = {'tool_name': tool, 'tool_input': inp}
                    result = subprocess.run(
                        [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                        input=json.dumps(event), capture_output=True, text=True,
                        env=dict(os.environ, HOME=folder, CLAUDE_CONFIG_DIR=str(home / 'claude'),
                                 USAGE_GUARD_CONFIG=str(cfg)),
                    )
                    self.assertEqual(result.returncode, 2 if reason else 0, result.stderr)
                    if reason:
                        self.assertIn(reason, result.stderr)


if __name__ == '__main__':
    unittest.main()
