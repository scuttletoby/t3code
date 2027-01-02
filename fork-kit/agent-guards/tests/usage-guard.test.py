"""The T3 start hook reads the requested instance's usage and recent typed stops."""
from concurrent.futures import ThreadPoolExecutor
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
sys.path.insert(0, str(GUARD.parents[2] / 'common' / 'tests'))
import guard_env  # noqa: E402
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
                                 USAGE_GUARD_CONFIG=str(cfg), USAGE_GUARD_MODEL_POLICY=''),
                    )
                    self.assertEqual(result.returncode, 2 if reason else 0, result.stderr)
                    if reason:
                        self.assertIn(reason, result.stderr)

    def test_reserve_mode(self):
        """At or above the reserve line only important starts pass; an untrusted reading counts as reserve; the
        reset ends it; the same input gives the same answer every run."""
        with tempfile.TemporaryDirectory() as folder:
            caches = Path(folder) / 'caches'
            caches.mkdir()
            cfg, log = Path(folder) / 'guard.json', Path(folder) / 'state' / 'reserve.jsonl'
            config = {'cacheDir': str(caches), 'maxAgeMinutes': 90,
                      'inheritByConfigDir': {str(Path(folder) / 'claude'): 'claudeAgent'},
                      'reserve': {'usedPercentByAccount': {'claudeAgent': 60}, 'log': str(log)}}

            def reading(used, age_min=5, resets=60):
                at = lambda m: (NOW + datetime.timedelta(minutes=m)).isoformat()  # noqa: E731
                return json.dumps({'usageLimits': {'checkedAt': at(-age_min), 'windows': [
                    {'id': 'seven_day', 'usedPercent': used, 'resetsAt': at(resets)},
                    {'id': 'seven_day_fable', 'usedPercent': 99, 'resetsAt': at(resets)}]}})

            def run(tool, inp, cache=None, conf=None, project=None, cwd=None):
                path = caches / 'claudeAgent.json'
                if cache is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(cache)
                if conf is None:
                    cfg.unlink(missing_ok=True)
                else:
                    cfg.write_text(conf if isinstance(conf, str) else json.dumps(conf))
                env = dict(os.environ, HOME=folder, CLAUDE_CONFIG_DIR=str(Path(folder) / 'claude'),
                           USAGE_GUARD_CONFIG=str(cfg), USAGE_GUARD_MODEL_POLICY='')
                env.pop('CLAUDE_PROJECT_DIR', None)
                if project:
                    env['CLAUDE_PROJECT_DIR'] = project
                ev = {'tool_name': tool, 'tool_input': inp, 'session_id': 's1', **({'cwd': cwd} if cwd else {})}
                return subprocess.run(
                    [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                    input=json.dumps(ev), capture_output=True, text=True, env=env)

            plain = {'description': 'tidy docs', 'prompt': 'Tidy the docs.'}
            red = {'description': 'fix main', 'prompt': 'Fix it.\n[important:red-main] main CI red since run 12345678'}
            delegate = 'mcp__t3-code__delegate_task'
            in_reserve = reading(62)
            for label, tool, inp, cache, conf, reason in (
                ('below the line', 'Agent', plain, reading(59), config, None),
                ('at the line', 'Agent', plain, in_reserve, config, 'reserve mode: claudeAgent at 38% left; only '
                 'important work starts; queue it for after the weekly reset'),
                ('marked important', 'Agent', red, in_reserve, config, None),
                ('older tool name', 'Task', plain, in_reserve, config, 'at 38% left'),
                ('read-only type', 'Agent', dict(plain, subagent_type='Explore'), in_reserve, config, None),
                ('unknown kind', 'Agent', dict(plain, prompt='[important:nice] it would be nice to have'),
                 in_reserve, config, 'kind nice is not one of'),
                ('short reason', 'Agent', dict(plain, prompt='[important:deploy] down'), in_reserve, config,
                 'needs a reason'),
                ('PR not named', 'Agent', dict(plain, prompt='[important:open-pr] finish the fix round'),
                 in_reserve, config, 'evidence'),
                ('PR named', 'Agent', dict(plain, prompt='[important:open-pr] fix round of PR #42 after review'),
                 in_reserve, config, None),
                ('a number is no PR', 'Agent', dict(plain, prompt='[important:open-pr] #1 priority this week'),
                 in_reserve, config, 'evidence'),
                ('red main needs a reference', 'Agent', dict(plain, prompt='[important:red-main] main is red again'),
                 in_reserve, config, 'evidence'),
                ('any case, numbered', 'Agent',
                 dict(plain, prompt='1. [IMPORTANT:Red-Main] main CI red since run 12345678'), in_reserve, config, None),
                ('read-only is never declared', 'Agent',
                 dict(plain, prompt='[important:read-only] refactor the whole module and push'), in_reserve, config,
                 'kind read-only is not one of'),
                ('delegate in plan mode', delegate, {'task': 'Look.', 'interactionMode': 'plan'}, in_reserve, config,
                 None),
                ('outsideInput is not read-only', 'mcp__t3-code__t3_thread_launch',
                 {'title': 'look', 'message': 'Read.', 'outsideInput': True}, in_reserve, config, 'at 38% left'),
                ('every thread important', 'mcp__t3-code__create_threads',
                 {'threads': [{'prompt': red['prompt']}, {'prompt': red['prompt']}]}, in_reserve, config, None),
                ('input not an object', 'Agent', ['x'], in_reserve, config, 'not an object'),
                ('delegate', delegate, {'task': 'Tidy.'}, in_reserve, config, 'at 38% left'),
                ('delegate marked', delegate, {'task': '[important:security] token leaked in the CI log'},
                 in_reserve, config, None),
                ('one thread not important', 'mcp__t3-code__create_threads',
                 {'threads': [{'prompt': red['prompt']}, {'prompt': 'Tidy.'}]}, in_reserve, config, 'at 38% left'),
                ('old reading over the line', 'Agent', plain, reading(62, age_min=600), config, 'at 38% left'),
                ('old reading near the line', 'Agent', plain, reading(55, age_min=600), config,
                 'usage unknown (usage reading is 600 min old (limit 90) and was within 10 points'),
                ('old reading, important', 'Agent', red, reading(55, age_min=600), config, None),
                ('old reading far below', 'Agent', plain, reading(50, age_min=200), config, None),
                ('very old reading far below', 'Agent', plain, reading(30, age_min=600), config,
                 'usage unknown (usage reading is 600 min old (limit 240))'),
                ('old reading, own margin', 'Agent', plain, reading(40, age_min=600),
                 {**config, 'reserve': {**config['reserve'], 'staleMarginPoints': 30}}, 'usage unknown'),
                ('odd window id', 'Agent', plain, json.dumps({'usageLimits': {'checkedAt': NOW.isoformat(),
                                                                               'windows': [{'id': ['seven_day']}]}}),
                 config, 'has no seven_day window'),
                ('no reading', 'Agent', plain, None, config, 'usage unknown (no usage reading'),
                ('no reading, important', 'Agent', red, None, config, None),
                ('empty reading', 'Agent', plain, '', config, 'usage unknown'),
                ('no weekly window', 'Agent', plain, json.dumps({'usageLimits': {'checkedAt': NOW.isoformat(),
                                                                                  'windows': []}}),
                 config, 'has no seven_day window'),
                ('window reset', 'Agent', plain, reading(99, resets=-1), config, None),
                ('reset, reading old', 'Agent', plain, reading(99, age_min=600, resets=-1), config, None),
                ('reset long ago, no new reading', 'Agent', plain, reading(99, age_min=900, resets=-600), config,
                 'usage unknown (usage reading is 600 min old'),
                ('no reserve line', 'Agent', plain, in_reserve, {**config, 'reserve': {'log': str(log)}}, None),
                ('no guard config', 'Agent', plain, in_reserve, None, None),
                ('broken guard config', 'Agent', plain, in_reserve, '{', 'usage unknown (config'),
                ('broken config, important', 'Agent', red, in_reserve, '{', None),
                ('bad reserve line', 'Agent', plain, reading(10), {**config, 'reserve': {
                    'usedPercentByAccount': {'claudeAgent': 'sixty'}, 'log': str(log)}}, 'usedPercentByAccount'),
                ('misspelt reserve key', 'Agent', plain, reading(10), {**config, 'reserve': {
                    'usedPercentByAcount': {'claudeAgent': 60}}}, 'unknown key usedPercentByAcount'),
                ('reserve lines not a map', 'Agent', plain, reading(10), {**config, 'reserve': {
                    'usedPercentByAccount': []}}, 'usedPercentByAccount'),
                ('bad evidence pattern', 'Agent', plain, reading(10), {**config, 'reserve': {
                    **config['reserve'], 'importantKinds': {'hotfix': {'evidence': '('}}}}, 'not a valid pattern'),
                ('own kind adds to the built-in', 'Agent', red, in_reserve, {**config, 'reserve': {
                    **config['reserve'], 'importantKinds': {'hotfix': {'about': 'a hotfix', 'evidence': '#\\d+'}}}},
                 None),
                ('a kind removed', 'Agent', red, in_reserve, {**config, 'reserve': {
                    **config['reserve'], 'importantKinds': {'red-main': None}}}, 'kind red-main is not one of'),
                ('other tools pass', 'Bash', {'command': 'ls'}, in_reserve, config, None),
            ):
                with self.subTest(case=label):
                    for _ in range(2):          # runs again: the same answer, nothing kept between runs
                        result = run(tool, inp, cache, conf)
                        self.assertEqual(result.returncode, 2 if reason else 0, result.stderr)
                        if reason:
                            self.assertIn(reason, result.stderr)
            # reserve.exemptProjects: a start in an exempt project passes plain; every other project, no list, an
            # empty list or a list that does not validate keeps the reserve; the hard stop holds for every project
            game, other = str(Path(folder) / 'game'), str(Path(folder) / 'tools')
            exempt = {**config, 'reserve': {**config['reserve'], 'exemptProjects': [
                {'name': 'game', 'paths': [game], 'projectIds': ['p-game']}]}}
            launch = 'mcp__t3-code__t3_thread_launch'
            for label, tool, inp, cache, conf, project, cwd, reason in (
                ('child of the exempt project', 'Agent', plain, in_reserve, exempt, game, None, None),
                ('below its folder, after a cd elsewhere', delegate, {'task': 'Tidy.'}, in_reserve, exempt,
                 game + '/wt/a', other, None),
                ('no session folder: the hook cwd', 'Agent', plain, in_reserve, exempt, None, game, None),
                ('another project', 'Agent', plain, in_reserve, exempt, other, None, 'at 38% left'),
                ('a cd into it does not count', 'Agent', plain, in_reserve, exempt, other, game, 'at 38% left'),
                ('a folder that only starts alike', 'Agent', plain, in_reserve, exempt, game + '-x', None,
                 'at 38% left'),
                ('launch names the exempt project', launch, {'title': 't', 'message': 'Go.', 'projectId': 'p-game'},
                 in_reserve, exempt, other, None, None),
                ('launch from it into another project', launch, {'title': 't', 'message': 'Go.',
                 'projectId': 'p-tools'}, in_reserve, exempt, game, None, 'at 38% left'),
                ('launch from it to scratch', launch, {'title': 't', 'message': 'Go.', 'scratch': True},
                 in_reserve, exempt, game, None, 'at 38% left'),
                ('no list', 'Agent', plain, in_reserve, config, game, None, 'at 38% left'),
                ('empty list', 'Agent', plain, in_reserve, {**config, 'reserve': {
                    **config['reserve'], 'exemptProjects': []}}, game, None, 'at 38% left'),
                ('list that does not validate', 'Agent', plain, in_reserve, {**config, 'reserve': {
                    **config['reserve'], 'exemptProjects': [{'name': 'game', 'paths': ['game']}]}}, game, None,
                 'usage unknown (reserve.exemptProjects[0].paths'),
                ('the hard stop still holds', delegate, {'task': 'Tidy.'}, reading(96), exempt, game, None,
                 'is full'),
            ):
                with self.subTest(case=label):
                    for _ in range(2):
                        result = run(tool, inp, cache, conf, project, cwd)
                        self.assertEqual(result.returncode, 2 if reason else 0, result.stderr)
                        if reason:
                            self.assertIn(reason, result.stderr)
            lines = [json.loads(x) for x in log.read_text().splitlines()]
            self.assertTrue(any(x['kind'] == 'exempt-project' and x['reason'] == 'project game' and x['started']
                                for x in lines))
            self.assertIn({'tool': 'Agent', 'started': True, 'kind': 'red-main', 'account': 'claudeAgent',
                           'left': 38, 'reason': 'main CI red since run 12345678', 'session': 's1'},
                          [{k: x[k] for k in ('tool', 'started', 'kind', 'account', 'left', 'reason', 'session')}
                           for x in lines])
            self.assertTrue(any(not x['started'] and x['title'] == 'tidy docs' for x in lines))
            # create_threads is refused whole: its important thread is logged as not started too
            self.assertTrue(any(x['tool'].endswith('create_threads') and x['kind'] == 'red-main'
                                and not x['started'] for x in lines))

    def test_reserve_per_provider(self):
        """Reserve mode gates only the target provider's account; another provider below its line (or with no
        reserve configured) passes; unknown targets fail closed to the parent's account."""
        with tempfile.TemporaryDirectory() as folder:
            caches = Path(folder) / 'caches'
            caches.mkdir()
            cfg, log = Path(folder) / 'guard.json', Path(folder) / 'state' / 'reserve.jsonl'
            at = lambda m: (NOW + datetime.timedelta(minutes=m)).isoformat()  # noqa: E731

            def claude_reading(used):
                return json.dumps({'usageLimits': {'checkedAt': at(-5), 'windows': [
                    {'id': 'seven_day', 'kind': 'weekly', 'usedPercent': used, 'resetsAt': at(60)}]}})

            def neon_reading(weekly, session=25, third_party=100):
                return json.dumps({'usageLimits': {'checkedAt': at(-5), 'windows': [
                    {'id': 'gemini-5h', 'kind': 'session', 'usedPercent': session, 'resetsAt': at(60)},
                    {'id': 'gemini-weekly', 'kind': 'weekly', 'usedPercent': weekly, 'resetsAt': at(60)},
                    {'id': '3p-weekly', 'kind': 'weekly', 'usedPercent': third_party, 'resetsAt': at(60)}]}})

            both_cfg = {
                'cacheDir': str(caches), 'maxAgeMinutes': 90,
                'inheritByConfigDir': {str(Path(folder) / 'claude'): 'claudeAgent'},
                'reserve': {'usedPercentByAccount': {'claudeAgent': 60, 'antigravity': 60}, 'log': str(log)},
            }
            claude_only_cfg = {
                **both_cfg,
                'reserve': {'usedPercentByAccount': {'claudeAgent': 60}, 'log': str(log)},
            }

            def run(tool, inp, claude_cache, neon_cache, conf):
                for name, content in (('claudeAgent', claude_cache), ('antigravity', neon_cache)):
                    p = caches / (name + '.json')
                    if content is None:
                        p.unlink(missing_ok=True)
                    else:
                        p.write_text(content)
                cfg.write_text(json.dumps(conf))
                env = dict(os.environ, HOME=folder, CLAUDE_CONFIG_DIR=str(Path(folder) / 'claude'),
                           USAGE_GUARD_CONFIG=str(cfg), USAGE_GUARD_MODEL_POLICY='')
                env.pop('CLAUDE_PROJECT_DIR', None)
                ev = {'tool_name': tool, 'tool_input': inp, 'session_id': 's2'}
                return subprocess.run(
                    [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                    input=json.dumps(ev), capture_output=True, text=True, env=env)

            delegate = 'mcp__t3-code__delegate_task'
            launch = 'mcp__t3-code__t3_thread_launch'
            create = 'mcp__t3-code__create_threads'
            plain_agent = {'description': 'tidy docs', 'prompt': 'Tidy the docs.'}
            important_neon = {'task': '[important:red-main] main CI red since run 12345678',
                              'target': {'providerInstanceId': 'antigravity', 'model': 'gemini-4-neon'}}
            claude_hi, claude_lo = claude_reading(62), claude_reading(20)
            neon_hi, neon_lo = neon_reading(65), neon_reading(20)

            for label, tool, inp, c_cache, n_cache, conf, reason in (
                # Claude at reserve + Neon target below line -> allowed
                ('claude reserve + neon instance below line', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'antigravity', 'model': 'gemini-4-neon'}},
                 claude_hi, neon_lo, both_cfg, None),
                ('claude reserve + neon driverKind below line', delegate,
                 {'task': 'Work.', 'target': {'driverKind': 'antigravity', 'model': 'gemini-4-neon'}},
                 claude_hi, neon_lo, both_cfg, None),
                ('claude reserve + neon model below line', delegate,
                 {'task': 'Work.', 'target': {'model': 'gemini-4-neon'}},
                 claude_hi, neon_lo, both_cfg, None),
                ('claude reserve + neon t3_thread_launch below line', launch,
                 {'title': 'w', 'message': 'Work.',
                  'modelSelection': {'instanceId': 'antigravity', 'model': 'gemini-4-neon'}},
                 claude_hi, neon_lo, both_cfg, None),
                ('claude reserve + neon create_threads below line', create,
                 {'threads': [{'prompt': 'Work.', 'target': {'providerInstanceId': 'antigravity'}}]},
                 claude_hi, neon_lo, both_cfg, None),
                ('claude reserve + neon with old config (no antigravity entry)', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'antigravity', 'model': 'gemini-4-neon'}},
                 claude_hi, None, claude_only_cfg, None),
                # Claude at reserve + Claude target -> refused
                ('claude reserve + claude instance', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'claudeAgent'}},
                 claude_hi, neon_lo, both_cfg, 'claudeAgent at 38% left'),
                ('claude reserve + native Agent', 'Agent', plain_agent,
                 claude_hi, neon_lo, both_cfg, 'claudeAgent at 38% left'),
                ('claude reserve + mixed create_threads refuses whole', create,
                 {'threads': [{'prompt': 'Work.', 'target': {'providerInstanceId': 'antigravity'}},
                              {'prompt': 'Work.', 'target': {'providerInstanceId': 'claudeAgent'}}]},
                 claude_hi, neon_lo, both_cfg, 'claudeAgent at 38% left'),
                # Neon at reserve + Neon target -> refused (while Claude below line still allowed)
                ('neon reserve + neon target refused', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'antigravity', 'model': 'gemini-4-neon'}},
                 claude_lo, neon_hi, both_cfg, 'antigravity at 35% left'),
                ('neon reserve + neon driverKind refused', delegate,
                 {'task': 'Work.', 'target': {'driverKind': 'antigravity'}},
                 claude_lo, neon_hi, both_cfg, 'antigravity at 35% left'),
                ('neon reserve + neon marked important allowed', delegate, important_neon,
                 claude_lo, neon_hi, both_cfg, None),
                ('neon reserve + claude target below line allowed', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'claudeAgent'}},
                 claude_lo, neon_hi, both_cfg, None),
                ('neon missing cache fails closed for neon only', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'antigravity'}},
                 claude_lo, None, both_cfg, 'antigravity usage unknown'),
                ('neon empty cache fails closed for neon only', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'antigravity'}},
                 claude_lo, '', both_cfg, 'antigravity usage unknown'),
                # Unknown target -> fails closed to parent's account (as today)
                ('unknown target: omitted inherits parent', delegate, {'task': 'Work.'},
                 claude_hi, neon_lo, both_cfg, 'claudeAgent at 38% left'),
                ('unknown target: unrecognized providerInstanceId', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'mystery'}},
                 claude_hi, neon_lo, both_cfg, 'claudeAgent at 38% left'),
                ('unknown target: unrecognized driverKind', delegate,
                 {'task': 'Work.', 'target': {'driverKind': 'mystery'}},
                 claude_hi, neon_lo, both_cfg, 'claudeAgent at 38% left'),
                ('unknown target: unrecognized model', delegate,
                 {'task': 'Work.', 'target': {'model': 'mystery-9000'}},
                 claude_hi, neon_lo, both_cfg, 'claudeAgent at 38% left'),
            ):
                with self.subTest(case=label):
                    result = run(tool, inp, c_cache, n_cache, conf)
                    self.assertEqual(result.returncode, 2 if reason else 0, result.stderr)
                    if reason:
                        self.assertIn(reason, result.stderr)

    def test_missing_default_config_is_inactive_but_explicit_missing_refuses_mcp(self):
        """When wired in managed settings, users without ~/.config/usage-guard/config.json pass silently; an
        explicitly set USAGE_GUARD_CONFIG pointing to a missing file still refuses MCP starts."""
        with tempfile.TemporaryDirectory() as folder:
            base_env = {k: v for k, v in os.environ.items() if k != 'USAGE_GUARD_CONFIG'}
            base_env['HOME'] = folder
            for tool, inp in (('Agent', {'description': 'w', 'prompt': 'Work.'}),
                              ('mcp__t3-code__delegate_task', {'task': 'Work.'})):
                r = subprocess.run(
                    [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                    input=json.dumps({'tool_name': tool, 'tool_input': inp}), capture_output=True, text=True,
                    env=base_env)
                self.assertEqual(r.returncode, 0, r.stderr)
            explicit_env = dict(base_env, USAGE_GUARD_CONFIG=str(Path(folder) / 'missing.json'))
            r = subprocess.run(
                [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                input=json.dumps({'tool_name': 'mcp__t3-code__delegate_task', 'tool_input': {'task': 'Work.'}}),
                capture_output=True, text=True, env=explicit_env)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn('unreadable (missing)', r.stderr)

    def test_project_max_used_percent(self):
        """An optional maxUsedPercent (number or per-account map) on a reserve.exemptProjects entry replaces the
        global hard stop for starts matched to that project; unmatched starts and omitted/empty overrides keep the
        global limit; invalid values fail closed."""
        with tempfile.TemporaryDirectory() as folder:
            caches = Path(folder) / 'caches'
            caches.mkdir()
            cfg, log = Path(folder) / 'guard.json', Path(folder) / 'state' / 'reserve.jsonl'
            game, other = str(Path(folder) / 'game'), str(Path(folder) / 'tools')
            at = lambda m: (NOW + datetime.timedelta(minutes=m)).isoformat()  # noqa: E731

            def reading(used):
                return json.dumps({'usageLimits': {'checkedAt': at(-5), 'windows': [
                    {'id': 'seven_day', 'usedPercent': used, 'resetsAt': at(60)}]}})

            base = {
                'maxUsedPercent': 95, 'maxAgeMinutes': 90, 'cacheDir': str(caches),
                'inheritByConfigDir': {str(Path(folder) / 'claude'): 'claudeAgent'},
            }

            def with_entry(entry, extra=None):
                c = {**base, **(extra or {}), 'reserve': {
                    'usedPercentByAccount': {'claudeAgent': 60}, 'log': str(log),
                    'exemptProjects': [entry],
                }}
                return c

            entry_100 = {'name': 'game', 'paths': [game], 'projectIds': ['p-game'], 'maxUsedPercent': 100}
            entry_map = {'name': 'game', 'paths': [game], 'projectIds': ['p-game'],
                         'maxUsedPercent': {'claudeAgent': 100}}
            entry_plain = {'name': 'game', 'paths': [game], 'projectIds': ['p-game']}
            delegate = 'mcp__t3-code__delegate_task'
            launch = 'mcp__t3-code__t3_thread_launch'

            for label, tool, inp, used, conf, project, cwd, reason in (
                ('matched project path at 96% with override 100 -> allowed', delegate, {'task': 'Work.'},
                 96, with_entry(entry_100), game, None, None),
                ('matched project subpath at 96% with override 100 -> allowed', delegate, {'task': 'Work.'},
                 96, with_entry(entry_100), game + '/wt/a', other, None),
                ('matched projectId launch at 96% with override 100 -> allowed', launch,
                 {'title': 't', 'message': 'Go.', 'projectId': 'p-game'},
                 96, with_entry(entry_100), other, None, None),
                ('matched project replaces global maxUsedPercentByAccount', delegate, {'task': 'Work.'},
                 96, with_entry(entry_100, {'maxUsedPercentByAccount': {'claudeAgent': 90}}), game, None, None),
                ('matched project at 100% with override 100 -> refused', delegate, {'task': 'Work.'},
                 100, with_entry(entry_100), game, None, 'is full'),
                ('unmatched project at 96% -> refused', delegate, {'task': 'Work.'},
                 96, with_entry(entry_100), other, None, 'is full'),
                ('scratch launch from matched project at 96% -> refused', launch,
                 {'title': 't', 'message': 'Go.', 'scratch': True},
                 96, with_entry(entry_100), game, None, 'is full'),
                ('per-account override allows named account at 96%', delegate, {'task': 'Work.'},
                 96, with_entry(entry_map), game, None, None),
                ('per-account override keeps global limit for other account', delegate,
                 {'task': 'Work.', 'target': {'providerInstanceId': 'claudeAgent_alt'}},
                 96, with_entry(entry_map), game, None, 'is full'),
                ('empty per-account override keeps global limit', delegate, {'task': 'Work.'},
                 96, with_entry({**entry_plain, 'maxUsedPercent': {}}), game, None, 'is full'),
                ('entry without override keeps global limit', delegate, {'task': 'Work.'},
                 96, with_entry(entry_plain), game, None, 'is full'),
                ('config without reserve keeps global limit', delegate, {'task': 'Work.'},
                 96, base, game, None, 'is full'),
                ('bad maxUsedPercent string fails closed even at low usage', delegate, {'task': 'Work.'},
                 10, with_entry({**entry_plain, 'maxUsedPercent': '100'}), game, None, 'maxUsedPercent'),
                ('bad maxUsedPercent > 100 fails closed', delegate, {'task': 'Work.'},
                 10, with_entry({**entry_plain, 'maxUsedPercent': 101}), game, None, 'maxUsedPercent'),
                ('bad maxUsedPercent bool fails closed', delegate, {'task': 'Work.'},
                 10, with_entry({**entry_plain, 'maxUsedPercent': True}), game, None, 'maxUsedPercent'),
                ('bad maxUsedPercent null fails closed', delegate, {'task': 'Work.'},
                 10, with_entry({**entry_plain, 'maxUsedPercent': None}), game, None, 'maxUsedPercent'),
                ('bad per-account maxUsedPercent value fails closed', delegate, {'task': 'Work.'},
                 10, with_entry({**entry_plain, 'maxUsedPercent': {'claudeAgent': -1}}), game, None, 'maxUsedPercent'),
            ):
                with self.subTest(case=label):
                    for acct in ('claudeAgent', 'claudeAgent_alt'):
                        (caches / f'{acct}.json').write_text(reading(used))
                    cfg.write_text(json.dumps(conf))
                    env = dict(os.environ, HOME=folder, CLAUDE_CONFIG_DIR=str(Path(folder) / 'claude'),
                               USAGE_GUARD_CONFIG=str(cfg), USAGE_GUARD_MODEL_POLICY='')
                    env.pop('CLAUDE_PROJECT_DIR', None)
                    if project:
                        env['CLAUDE_PROJECT_DIR'] = project
                    ev = {'tool_name': tool, 'tool_input': inp, 'session_id': 's3',
                          **({'cwd': cwd} if cwd else {})}
                    result = subprocess.run(
                        [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                        input=json.dumps(ev), capture_output=True, text=True, env=env)
                    self.assertEqual(result.returncode, 2 if reason else 0, result.stderr)
                    if reason:
                        self.assertIn(reason, result.stderr)

    def test_an_account_with_limit_0_is_closed(self):
        """#3303: a limit of 0 closes an account for agents: at any usage and with any reading, in every project, for
        every provider and start tool; no hint names it. Without one the same config starts as before."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            caches, policy = root / 'caches', root / 'policy.json'
            caches.mkdir()
            game = str(root / 'game')
            policy.write_text(json.dumps({'mode': 'enforce', 'allow': [
                {'driver': 'claudeAgent', 'model': 'claude-opus-5-5', 'defaultEffort': 'high'},
                {'driver': 'antigravity', 'model': 'gemini-4-neon', 'defaultEffort': 'high'},
                {'driver': 'codex', 'model': 'gpt-6.3-astra', 'defaultEffort': 'high'}]}))
            accounts = {'claudeAgent': 'seven_day', 'claudeAgent_alt': 'seven_day', 'codex_a': 'primary',
                        'codex_b': 'primary', 'antigravity': 'gemini-weekly'}

            def readings(used, age=5, gone=(), full=None):
                for name, window in accounts.items():
                    (caches / f'{name}.json').write_text(json.dumps({'usageLimits': {
                        'checkedAt': (NOW - datetime.timedelta(minutes=age)).isoformat(),
                        'windows': [{'id': window, 'kind': 'weekly', 'usedPercent': 100 if name == full else used,
                                     'resetsAt': (NOW + datetime.timedelta(hours=5)).isoformat()}]}}))
                for name in gone:
                    (caches / f'{name}.json').unlink()

            def run(tool, inp, limits, project=None, cfg=root / 'guard.json'):
                cfg.write_text(json.dumps({
                    'cacheDir': str(caches), 'maxUsedPercent': 95, 'maxAgeMinutes': 90, 'modelPolicyFile': str(policy),
                    'maxUsedPercentByAccount': limits, 'remoteAccounts': {'env-b': {'claudeAgent': 'claudeAgent_alt'}},
                    'inheritByConfigDir': {str(root / 'claude'): 'claudeAgent'},
                    'reserve': {'log': str(root / 'reserve.jsonl'), 'exemptProjects': [
                        {'name': 'game', 'paths': [game], **({} if project is None else {'maxUsedPercent': project})}]}}))
                env = dict(os.environ, HOME=folder, CLAUDE_CONFIG_DIR=str(root / 'claude'), USAGE_GUARD_CONFIG=str(cfg),
                           CLAUDE_PROJECT_DIR=game)
                return subprocess.run(
                    [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                    input=json.dumps({'tool_name': tool, 'tool_input': inp, 'session_id': 's-closed'}),
                    capture_output=True, text=True, env=env)

            delegate = 'mcp__t3-code__delegate_task'
            to = lambda **target: {'task': 'Work.', 'target': target}  # noqa: E731
            codex, claude = to(providerInstanceId='codex_a'), to(providerInstanceId='claudeAgent')
            linked = to(providerInstanceId='claudeAgent', environmentId='env-b')   # mapped to claudeAgent_alt
            starts = (
                ('codex_a', delegate, codex),
                ('codex_a', delegate, to(providerInstanceId='codex_a', environmentId='env-b')),
                ('claudeAgent', delegate, claude),
                ('claudeAgent', delegate, {'task': 'Work.'}),
                ('claudeAgent', 'Agent', {'description': 'work', 'prompt': 'Do the work.'}),
                ('claudeAgent_alt', delegate, linked),
                ('antigravity', delegate, to(providerInstanceId='antigravity')),
                ('antigravity', delegate, to(driverKind='antigravity')),
                ('codex_a', 'mcp__t3-code__create_threads', {'threads': [claude, codex]}),
            )
            for state, used, age in (('just reset', 0, 5), ('65%', 65, 5), ('stale', 65, 900), ('missing', 0, 5)):
                readings(used, age, gone=accounts if state == 'missing' else [])
                cases = [(account, tool, inp, project) for account, tool, inp in starts
                         for project in (None, 100, {account: 100})]
                with ThreadPoolExecutor(4) as pool:
                    results = list(pool.map(lambda i: run(*cases[i][1:3], {cases[i][0]: 0}, cases[i][3],
                                                          root / f'guard-{i}.json'), range(len(cases))))
                for (account, tool, inp, project), res in zip(cases, results):
                    with self.subTest(state=state, account=account, tool=tool, inp=inp, project=project):
                        self.assertEqual(res.returncode, 2, res.stderr)
                        self.assertIn(f'{account} is closed for agents', res.stderr)
                        self.assertNotIn(f'use {account} ', res.stderr)
                        self.assertNotIn('is full', res.stderr)

            readings(65)
            for project in (0, {'codex_a': 0}):   # closed for this project only
                self.assertIn('codex_a is closed', run(delegate, codex, {}, project).stderr)
            for label, inp, limits in (('no closed account', codex, {}), ('another is closed', claude, {'codex_a': 0}),
                                       ('the mapped account is open', linked, {'claudeAgent': 0})):
                with self.subTest(label):
                    res = run(delegate, inp, limits)
                    self.assertEqual(res.returncode, 0, res.stderr)

            # A hint about another, full account names the open ones only, also when the closed one has no reading.
            for gone in ([], ['codex_a']):
                readings(65, gone=gone, full='claudeAgent')
                res = run(delegate, claude, {'codex_a': 0, 'claudeAgent_alt': 0}, 100)
                self.assertIn('claudeAgent is full', res.stderr)
                self.assertIn('use codex_b gpt-6.3-astra high: 35% left', res.stderr)
                self.assertNotIn('codex_a', res.stderr)
                self.assertNotIn('claudeAgent_alt', res.stderr)
            res = run(delegate, claude, dict.fromkeys(accounts, 0))
            self.assertIn('Every policy provider is closed for agents', res.stderr)

    def test_refusal_routes_to_policy_providers_or_queues(self):
        """A usage refusal (reserve or full) names available policy providers best-first (with stale/missing as
        'try, unknown', never free), or queues for the earliest reset when every policy provider is out."""
        with tempfile.TemporaryDirectory() as folder:
            caches = Path(folder) / 'caches'
            caches.mkdir()
            cfg = Path(folder) / 'guard.json'
            policy = Path(folder) / 'model-policy.json'
            log = Path(folder) / 'state' / 'reserve.jsonl'
            at = lambda m: (NOW + datetime.timedelta(minutes=m)).isoformat()  # noqa: E731
            policy.write_text(json.dumps({
                'mode': 'enforce',
                'allow': [
                    {'driver': 'claudeAgent', 'model': 'claude-opus-5-5', 'defaultEffort': 'high'},
                    # limited to named jobs (model-guard "roles"), so never named as a stand-in
                    {'driver': 'antigravity', 'model': 'gemini-small', 'defaultEffort': 'high', 'roles': ['title']},
                    {'driver': 'antigravity', 'model': 'gemini-4-neon', 'defaultEffort': 'high'},
                    {'driver': 'codex', 'model': 'gpt-6.3-astra', 'defaultEffort': 'high'},
                ],
            }))
            config = {
                'cacheDir': str(caches), 'maxUsedPercent': 95, 'maxAgeMinutes': 90,
                'modelPolicyFile': str(policy),
                'inheritByConfigDir': {str(Path(folder) / 'claude'): 'claudeAgent'},
                'reserve': {'usedPercentByAccount': {'claudeAgent': 60}, 'log': str(log)},
            }
            cfg.write_text(json.dumps(config))

            def write_caches(files):
                for p in caches.glob('*.json'):
                    p.unlink()
                for name, body in files.items():
                    (caches / f'{name}.json').write_text(json.dumps(body))

            def run(tool, inp):
                env = {k: v for k, v in os.environ.items() if k not in ('CLAUDE_PROJECT_DIR', 'USAGE_GUARD_MODEL_POLICY')}
                env.update(HOME=folder, CLAUDE_CONFIG_DIR=str(Path(folder) / 'claude'), USAGE_GUARD_CONFIG=str(cfg))
                return subprocess.run(
                    [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                    input=json.dumps({'tool_name': tool, 'tool_input': inp, 'session_id': 's4'}),
                    capture_output=True, text=True, env=env)

            claude_reserve = {'enabled': True, 'status': 'ready', 'usageLimits': {
                'checkedAt': at(-5), 'windows': [{'id': 'seven_day', 'label': 'Weekly', 'usedPercent': 62, 'resetsAt': at(180)}]}}
            claude_full = {'enabled': True, 'status': 'ready', 'usageLimits': {
                'checkedAt': at(-5), 'windows': [{'id': 'seven_day', 'label': 'Weekly', 'usedPercent': 99, 'resetsAt': at(180)}]}}
            neon_23 = {'enabled': True, 'status': 'ready', 'usageLimits': {'checkedAt': at(-5), 'windows': [
                {'id': 'gemini-5h', 'kind': 'session', 'usedPercent': 14, 'resetsAt': at(60)},
                {'id': '3p-weekly', 'kind': 'weekly', 'usedPercent': 100, 'resetsAt': at(240)},
                {'id': 'gemini-weekly', 'kind': 'weekly', 'usedPercent': 76.6, 'resetsAt': at(300)},
            ]}}
            neon_40 = {'enabled': True, 'status': 'ready', 'usageLimits': {'checkedAt': at(-5), 'windows': [
                {'id': 'gemini-weekly', 'kind': 'weekly', 'usedPercent': 60.4, 'resetsAt': at(300)},
            ]}}
            neon_full = {'enabled': True, 'status': 'ready', 'usageLimits': {'checkedAt': at(-5), 'windows': [
                {'id': 'gemini-weekly', 'kind': 'weekly', 'usedPercent': 100, 'resetsAt': at(300)},
            ]}}
            codex_disabled = {'enabled': False, 'status': 'disabled', 'usageLimits': None}
            codex_full = {'enabled': True, 'status': 'ready', 'usageLimits': {'checkedAt': at(-5), 'windows': [
                {'id': 'primary', 'kind': 'session', 'label': 'Session', 'usedPercent': 100, 'resetsAt': at(60)},
                {'id': 'secondary', 'kind': 'weekly', 'label': 'Weekly', 'usedPercent': 100, 'resetsAt': at(240)},
            ]}}
            codex_stale = {'enabled': True, 'status': 'ready', 'usageLimits': {'checkedAt': at(-200), 'windows': [
                {'id': 'secondary', 'kind': 'weekly', 'label': 'Weekly', 'usedPercent': 10, 'resetsAt': at(240)},
            ]}}

            delegate = 'mcp__t3-code__delegate_task'
            # 1. Reserve on Claude + room on Antigravity (3p-weekly 100% ignored, best-first order, full/disabled omitted)
            write_caches({'claudeAgent': claude_reserve, 'antigravity': neon_23, 'antigravity_alt': neon_40,
                          'codex': codex_disabled, 'codex_2': codex_full})
            res = run('Agent', {'description': 'work', 'prompt': 'Do the work.'})
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertIn('use antigravity_alt gemini-4-neon high: 40% left; use antigravity gemini-4-neon high: 23% left',
                          res.stderr)
            self.assertNotIn('use codex', res.stderr)
            self.assertNotIn('use claudeAgent', res.stderr)

            # 2. Full on Codex and full on Claude both name the available provider
            res = run(delegate, {'task': 'Work.', 'target': {'providerInstanceId': 'codex_2', 'model': 'gpt-6.3-astra'}})
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertIn('codex_2 is full', res.stderr)
            self.assertIn('use antigravity_alt gemini-4-neon high: 40% left; use antigravity gemini-4-neon high: 23% left',
                          res.stderr)

            write_caches({'claudeAgent': claude_full, 'antigravity': neon_23, 'codex_2': codex_full})
            res = run(delegate, {'task': 'Work.', 'target': {'providerInstanceId': 'claudeAgent'}})
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertIn('account claudeAgent is full', res.stderr)
            self.assertIn('use antigravity gemini-4-neon high: 23% left', res.stderr)

            # 3. Stale or missing usage counts as 'try, unknown', never as free, ranked after confirmed room
            write_caches({'claudeAgent': claude_reserve, 'antigravity': neon_23, 'codex_2': codex_stale})
            res = run('Agent', {'description': 'work', 'prompt': 'Do the work.'})
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertIn('use antigravity gemini-4-neon high: 23% left; use codex_2 gpt-6.3-astra high: try, unknown',
                          res.stderr)
            self.assertNotIn('90% left', res.stderr)

            write_caches({'claudeAgent': claude_reserve, 'codex_2': codex_full})
            res = run('Agent', {'description': 'work', 'prompt': 'Do the work.'})
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertIn('use antigravity gemini-4-neon high: try, unknown', res.stderr)

            # 4. All providers out -> queue message with earliest unblock reset (claudeAgent +180m = 15:00Z, not codex session +60m)
            write_caches({'claudeAgent': claude_reserve, 'antigravity': neon_full, 'codex_2': codex_full})
            for tool, inp in (
                ('Agent', {'description': 'work', 'prompt': 'Do the work.'}),
                (delegate, {'task': 'Work.', 'target': {'providerInstanceId': 'codex_2', 'model': 'gpt-6.3-astra'}}),
            ):
                res = run(tool, inp)
                self.assertEqual(res.returncode, 2, res.stderr)
                self.assertIn('queue it for the earliest reset (2026-11-21T15:00:00Z)', res.stderr)
                self.assertNotIn('use antigravity', res.stderr)
                self.assertNotIn('use codex', res.stderr)

    def test_owner_override_hard_stop_reserve_single_use_and_ceiling(self):
        """Issue #2382: verified server-memory UI override passes reserve and <100% hard stop once;
        never past 100%, agent cannot self-grant on disk, expired is refused."""
        import http.server
        import threading

        approvals = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('content-length') or 0)
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                key = (body.get('guard'), body.get('threadId'), body.get('inputSha256'))
                entry = approvals.get(key)
                if entry is None:
                    ans = {'approved': False, 'reason': 'none'}
                elif entry.get('expired'):
                    ans = {'approved': False, 'reason': 'expired', 'id': entry['id']}
                elif entry.get('used'):
                    ans = {'approved': False, 'reason': 'used', 'id': entry['id']}
                else:
                    entry['used'] = True
                    ans = {
                        'approved': True,
                        'id': entry['id'],
                        'guard': entry['guard'],
                        'title': entry['title'],
                        'approvedAt': 1_700_000_000_000,
                        'expiresAt': 1_700_000_900_000,
                    }
                raw = json.dumps(ans).encode('utf-8')
                self.send_response(200)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        run_with_machine = """
import datetime, os, runpy, sys
sys.path.insert(0, sys.argv[4])
import machine_file
machine_file.default_path = lambda platform=None: sys.argv[3]
_orig_read_file = machine_file.read_file
machine_file.read_file = lambda path=None, owner_uid=0, optional=False: _orig_read_file(
    path, owner_uid=os.getuid(), optional=optional
)
class PinnedClock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromisoformat(sys.argv[2]).astimezone(tz)
datetime.datetime = PinnedClock
runpy.run_path(sys.argv[1], run_name="__main__")
"""
        common_dir = str(GUARD.parents[2] / 'common')
        sys.path.insert(0, common_dir)
        import guard_override

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            caches = root / 'caches'
            caches.mkdir()
            approvals_dir = root / 'userdata' / 'guard-approvals'
            approvals_dir.mkdir(parents=True)
            machine = root / 'machine.json'
            log_path = root / 'uses.jsonl'
            machine.write_text(json.dumps({
                'version': 1,
                'guard-override': {'serverUrl': f'http://127.0.0.1:{port}', 'log': str(log_path)},
            }))
            os.chmod(machine, 0o600)
            cfg = root / 'guard.json'
            cfg.write_text(json.dumps({
                'cacheDir': str(caches),
                'maxUsedPercent': 95,
                'maxAgeMinutes': 90,
                'inheritByConfigDir': {str(root / 'claude'): 'claudeAgent'},
                'reserve': {'usedPercentByAccount': {'claudeAgent': 80}, 'log': str(root / 'reserve.jsonl')},
            }))

            def write_usage(pct, age_minutes=0):
                resets = (NOW + datetime.timedelta(hours=5)).isoformat()
                (caches / 'claudeAgent.json').write_text(json.dumps({
                    'usageLimits': {
                        'checkedAt': (NOW - datetime.timedelta(minutes=age_minutes)).isoformat(),
                        'windows': [{'id': 'seven_day', 'label': 'Weekly', 'usedPercent': pct, 'resetsAt': resets}],
                    },
                }))

            def run_call(tool, inp, tool_use_id='tu_1'):
                env = dict(os.environ, HOME=folder, CLAUDE_CONFIG_DIR=str(root / 'claude'),
                           USAGE_GUARD_CONFIG=str(cfg), USAGE_GUARD_MODEL_POLICY='',
                           T3CODE_GUARD_APPROVALS_DIR=str(approvals_dir),
                           T3CODE_THREAD_ID='thread-override', **{guard_env.MACHINE_VAR: str(machine)})
                env.pop('CLAUDE_PROJECT_DIR', None)
                ev = {'tool_name': tool, 'tool_input': inp, 'session_id': 's-ov', 'cwd': folder,
                      'tool_use_id': tool_use_id}
                return subprocess.run(
                    [sys.executable, '-I', '-B', '-c', run_with_machine,
                     str(GUARD), NOW.isoformat(), str(machine), common_dir],
                    input=json.dumps(ev), capture_output=True, text=True, env=env,
                )

            delegate = 'mcp__t3-code__delegate_task'
            inp = {'title': 'Urgent fix', 'task': 'Do it', 'target': {'providerInstanceId': 'claudeAgent'}}
            sha = guard_override.input_sha256(guard_override.canonical_payload(delegate, inp))

            # 96% used (>= 95% hard stop, >= 80% reserve, < 100%): refused, kept for the agent to ask about, no card.
            write_usage(96)
            r1 = run_call(delegate, inp, 'tu_1')
            self.assertEqual(r1.returncode, 2, r1.stderr)
            self.assertIn('The owner was not asked. Take another way.', r1.stderr)
            self.assertEqual(len(list((approvals_dir / 'refused').glob('*.json'))), 1)
            self.assertFalse((approvals_dir / 'requests').exists())

            # Forged disk decision file does NOT grant override.
            dec_dir = approvals_dir / 'decisions'
            dec_dir.mkdir(exist_ok=True)
            (dec_dir / 'aaaaaaaaaaaaaaaa.json').write_text(json.dumps({
                'version': 1, 'id': 'aaaaaaaaaaaaaaaa', 'decision': 'approved',
                'commandSha256': sha, 'cwd': folder,
                'decidedAt': NOW.isoformat(), 'until': (NOW + datetime.timedelta(hours=1)).isoformat(),
            }))
            r_forged = run_call(delegate, inp, 'tu_2')
            self.assertEqual(r_forged.returncode, 2)

            # Expired server override is refused.
            approvals[('usage-guard', 'thread-override', sha)] = {
                'id': 'bbbbbbbbbbbbbbbb', 'guard': 'usage-guard', 'title': 'Urgent fix',
                'expired': True, 'used': False,
            }
            r_exp = run_call(delegate, inp, 'tu_3')
            self.assertEqual(r_exp.returncode, 2)

            # Live server override passes BOTH hard stop (<100%) and reserve ONCE, then second call refused.
            approvals[('usage-guard', 'thread-override', sha)] = {
                'id': 'cccccccccccccccc', 'guard': 'usage-guard', 'title': 'Urgent fix',
                'expired': False, 'used': False,
            }
            r_ok = run_call(delegate, inp, 'tu_4')
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            r_second = run_call(delegate, inp, 'tu_5')
            self.assertEqual(r_second.returncode, 2)

            # Never past 100%: at 100% used, refused even with a live server override!
            write_usage(100)
            approvals[('usage-guard', 'thread-override', sha)] = {
                'id': 'dddddddddddddddd', 'guard': 'usage-guard', 'title': 'Urgent fix',
                'expired': False, 'used': False,
            }
            r_ceil = run_call(delegate, inp, 'tu_6')
            self.assertEqual(r_ceil.returncode, 2)
            self.assertNotIn('needs_you_step', r_ceil.stderr)

            # A stale reading (the account may be at 100% by now) is refused, and the approval is not spent.
            write_usage(96, age_minutes=120)
            approvals[('usage-guard', 'thread-override', sha)] = {
                'id': 'eeeeeeeeeeeeeeee', 'guard': 'usage-guard', 'title': 'Urgent fix',
                'expired': False, 'used': False,
            }
            r_stale = run_call(delegate, inp, 'tu_7')
            self.assertEqual(r_stale.returncode, 2)
            self.assertIn('min old', r_stale.stderr)
            self.assertFalse(approvals[('usage-guard', 'thread-override', sha)]['used'])

            # #3303: an account closed in the config (limit 0) is never offered to the owner; a click never opens it.
            write_usage(65)
            open_cfg = cfg.read_text()
            cfg.write_text(json.dumps(dict(json.loads(open_cfg), maxUsedPercentByAccount={'claudeAgent': 0})))
            for p in (approvals_dir / 'refused').glob('*.json'):
                p.unlink()
            for tool, call in ((delegate, inp), ('Agent', {'description': 'Urgent fix', 'prompt': 'Do it'})):
                key = ('usage-guard', 'thread-override',
                       guard_override.input_sha256(guard_override.canonical_payload(tool, call)))
                approvals[key] = {'id': 'abababababababab', 'guard': 'usage-guard', 'title': 'Urgent fix',
                                  'expired': False, 'used': False}
                r_closed = run_call(tool, call, f'tu_closed_{tool}')
                self.assertEqual(r_closed.returncode, 2)
                self.assertIn('claudeAgent is closed for agents', r_closed.stderr)
                self.assertNotIn('needs_you_step', r_closed.stderr)
                self.assertFalse(approvals.pop(key)['used'])
            self.assertEqual(list((approvals_dir / 'refused').glob('*.json')), [])
            cfg.write_text(open_cfg)

            # One click is not spent when another start of the same call is refused outright.
            write_usage(96)
            create = 'mcp__t3-code__create_threads'
            both = {'threads': [inp, {'title': 'Codex', 'target': {'driverKind': 'codex'}}]}
            both_sha = guard_override.input_sha256(guard_override.canonical_payload(create, both))
            approvals[('usage-guard', 'thread-override', both_sha)] = {
                'id': 'ffffffffffffffff', 'guard': 'usage-guard', 'title': 'Urgent fix',
                'expired': False, 'used': False,
            }
            r_both = run_call(create, both, 'tu_8')
            self.assertEqual(r_both.returncode, 2)
            self.assertIn('providerInstanceId', r_both.stderr)
            self.assertFalse(approvals[('usage-guard', 'thread-override', both_sha)]['used'])

            # #3377: no refusal asks the owner, other route or not; the same work started another way takes the
            # agent's own ask back.
            policy = root / 'model-policy.json'
            policy.write_text(json.dumps({'mode': 'enforce', 'allow': [
                {'driver': 'claudeAgent', 'model': 'claude-opus-5-5', 'defaultEffort': 'high'},
                {'driver': 'antigravity', 'model': 'gemini-4-neon', 'defaultEffort': 'high'}]}))
            cfg.write_text(json.dumps(dict(json.loads(cfg.read_text()), modelPolicyFile=str(policy))))

            def start(title, prov='claudeAgent', task=None):
                call = {'title': title, 'task': task or f'{title}: do it', 'target': {'providerInstanceId': prov}}
                return run_call(delegate, call, f'tu_{title}_{prov}')

            def titles(folder_name):
                return sorted(json.loads(json.loads(p.read_text())['command'])['input']['title']
                              for p in (approvals_dir / folder_name).glob('*.json'))

            for p in (approvals_dir / 'refused').glob('*.json'):
                p.unlink()
            for name, pct, neon_used in (('full-room', 96, 10), ('reserve-room', 85, 10), ('full-full', 96, 100),
                                         ('reserve-full', 85, 100)):
                with self.subTest(name):
                    write_usage(pct)
                    (caches / 'antigravity.json').write_text(json.dumps({'usageLimits': {
                        'checkedAt': NOW.isoformat(),
                        'windows': [{'id': 'gemini-weekly', 'usedPercent': neon_used,
                                     'resetsAt': (NOW + datetime.timedelta(hours=9)).isoformat()}]}}))
                    r = start(name)
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertIn('The owner was not asked.', r.stderr)
            self.assertEqual(titles('refused'), ['full-full', 'full-room', 'reserve-full', 'reserve-room'])
            self.assertFalse((approvals_dir / 'requests').exists())

            (approvals_dir / 'refused').rename(approvals_dir / 'requests')   # the agents asked for all four
            neon = json.loads((caches / 'antigravity.json').read_text())
            neon['usageLimits']['windows'][0]['usedPercent'] = 10
            (caches / 'antigravity.json').write_text(json.dumps(neon))
            self.assertEqual(start('Other name', 'antigravity', task='full-full:  do it').returncode, 0)
            self.assertEqual(start('new work', 'antigravity').returncode, 0)
            self.assertEqual(titles('requests'), ['full-room', 'reserve-full', 'reserve-room'])

    def test_pace_mode(self):
        """#2388: with `pacing` set, a start whose account is ahead of its weekly pace counts as reserve mode (only
        important or read-only work starts), with no reserve line needed. Behind pace, a reset week, pacing off for
        the account: full speed. A stale reading that is not ahead is usage unknown. The refusal does not route to
        another account that is ahead of its own pace."""
        with tempfile.TemporaryDirectory() as folder:
            caches = Path(folder) / 'caches'
            caches.mkdir()
            cfg, log = Path(folder) / 'guard.json', Path(folder) / 'state' / 'reserve.jsonl'
            policy = Path(folder) / 'model-policy.json'
            policy.write_text(json.dumps({'mode': 'enforce', 'allow': [
                {'driver': 'claudeAgent', 'model': 'claude-opus-5-5', 'defaultEffort': 'high'}]}))
            at = lambda m: (NOW + datetime.timedelta(minutes=m)).isoformat()  # noqa: E731
            half_week = 7 * 24 * 60 // 2       # the week is half gone: the even pace is 50%
            base = {'cacheDir': str(caches), 'maxAgeMinutes': 90, 'modelPolicyFile': str(policy),
                    'inheritByConfigDir': {str(Path(folder) / 'claude'): 'claudeAgent'},
                    'reserve': {'log': str(log)}, 'pacing': {'enabled': True}}

            def reading(used, age=5, resets=half_week):
                return {'usageLimits': {'checkedAt': at(-age), 'windows': [
                    {'id': 'seven_day', 'kind': 'weekly', 'label': 'Weekly', 'usedPercent': used,
                     'resetsAt': at(resets), 'windowDurationMins': 10080},
                    {'id': 'seven_day_fable', 'kind': 'weekly', 'label': 'Fable', 'usedPercent': 99,
                     'resetsAt': at(resets), 'windowDurationMins': 10080}]}}

            def run(tool, inp, readings, conf=base):
                for p in caches.glob('*.json'):
                    p.unlink()
                for name, body in readings.items():
                    (caches / f'{name}.json').write_text(json.dumps(body))
                cfg.write_text(json.dumps(conf))
                env = {k: v for k, v in os.environ.items() if k not in ('CLAUDE_PROJECT_DIR', 'USAGE_GUARD_MODEL_POLICY')}
                env.update(HOME=folder, CLAUDE_CONFIG_DIR=str(Path(folder) / 'claude'), USAGE_GUARD_CONFIG=str(cfg))
                return subprocess.run(
                    [sys.executable, '-I', '-B', '-c', RUN_GUARD, str(GUARD), NOW.isoformat()],
                    input=json.dumps({'tool_name': tool, 'tool_input': inp, 'session_id': 's9'}),
                    capture_output=True, text=True, env=env)

            plain = {'description': 'tidy docs', 'prompt': 'Tidy the docs.'}
            red = {'description': 'fix main', 'prompt': 'Fix it.\n[important:red-main] main CI red since run 12345678'}
            delegate = 'mcp__t3-code__delegate_task'
            to_claude = dict(plain, target={'providerInstanceId': 'claudeAgent'})
            no_pacing = {k: v for k, v in base.items() if k != 'pacing'}
            account_off = dict(base, pacing={'enabled': True, 'accounts': {'claudeAgent': {'enabled': False}}})
            for label, tool, inp, readings, conf, refused in (
                ('ahead: a native child waits', 'Agent', plain, {'claudeAgent': reading(70)}, base,
                 'pace mode: claudeAgent is ahead of usage pace (Weekly 70% used, pace 50%)'),
                ('ahead: a T3 child waits', delegate, to_claude, {'claudeAgent': reading(70)}, base, 'pace mode'),
                ('ahead: important work starts', 'Agent', red, {'claudeAgent': reading(70)}, base, None),
                ('ahead: read-only work starts', 'Agent', dict(plain, subagent_type='Explore'),
                 {'claudeAgent': reading(70)}, base, None),
                ('within the band', 'Agent', plain, {'claudeAgent': reading(54)}, base, None),
                ('behind pace', 'Agent', plain, {'claudeAgent': reading(30)}, base, None),
                ('pacing not set', 'Agent', plain, {'claudeAgent': reading(70)}, no_pacing, None),
                ('pacing off for the account', 'Agent', plain, {'claudeAgent': reading(70)}, account_off, None),
                ('the week reset', 'Agent', plain, {'claudeAgent': reading(70, resets=-10)}, base, None),
                ('stale and ahead', 'Agent', plain, {'claudeAgent': reading(70, age=300)}, base, 'ahead of usage pace'),
                ('stale, not ahead: unknown', 'Agent', plain, {'claudeAgent': reading(30, age=300)}, base,
                 'usage unknown'),
                ('no reading: unknown', 'Agent', plain, {}, base, 'usage unknown'),
                ('routes only to an account within pace', delegate, to_claude,
                 {'claudeAgent': reading(70), 'claudeAgent_b': reading(60), 'claudeAgent_c': reading(20)}, base,
                 'use claudeAgent_c claude-opus-5-5 high: 80% left'),
            ):
                with self.subTest(case=label):
                    r = run(tool, inp, readings, conf)
                    self.assertEqual(r.returncode, 2 if refused else 0, r.stderr)
                    if refused:
                        self.assertIn(refused, r.stderr)
                        self.assertNotIn('claudeAgent_b', r.stderr)
                        r_again = run(tool, inp, readings, conf)
                        self.assertEqual((r_again.returncode, r_again.stderr), (r.returncode, r.stderr))
            logged = [json.loads(ln) for ln in log.read_text().splitlines()]
            self.assertTrue(any(e['started'] and e['kind'] == 'red-main' for e in logged))
            self.assertTrue(any(not e['started'] and 'ahead of usage pace' in (e.get('pace') or '') for e in logged))


if __name__ == '__main__':
    unittest.main()
