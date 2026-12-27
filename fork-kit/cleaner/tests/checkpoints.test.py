"""The `checkpoints` rule (lib/cleaner/checkpoints.py): prune T3 checkpoint refs (`refs/t3/...`) in configured git
repositories while keeping every ref any live thread can still restore to. Real git repositories and real SQLite T3
databases in a temporary folder. RedCheck breaks each safety guard and shows its test fails.

  python3 -I -B fork-kit/cleaner/tests/checkpoints.test.py
"""
import datetime, json, os, select, sqlite3, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')


class Case(fx.Case):
    c = fx.load()

    def setUp(self):
        super().setUp()
        self.repo = self.mkdir('projects', 'demo')
        self.git(self.repo, 'init', '-q')
        self.git(self.repo, 'config', 'user.email', 'test@example.invalid')
        self.git(self.repo, 'config', 'user.name', 'Test')
        self.db_path = self.path('home', '.t3', 'userdata', 'statev2.sqlite')

    def create_v2_db(self, path=None):
        path = path or self.db_path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        db = sqlite3.connect(path)
        db.executescript('''
            CREATE TABLE IF NOT EXISTS orchestration_v2_projection_threads (
                thread_id TEXT PRIMARY KEY,
                updated_at TEXT,
                archived_at TEXT,
                deleted_at TEXT,
                active_provider_thread_id TEXT,
                payload_json TEXT
            );
            CREATE TABLE IF NOT EXISTS orchestration_v2_projection_checkpoint_scopes (
                scope_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                payload_json TEXT
            );
            CREATE TABLE IF NOT EXISTS orchestration_v2_projection_checkpoints (
                checkpoint_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                run_id TEXT,
                parent_checkpoint_id TEXT,
                ordinal_within_scope INTEGER NOT NULL,
                captured_at TEXT
            );
            CREATE TABLE IF NOT EXISTS orchestration_v2_projection_runs (
                run_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                provider_thread_id TEXT
            );
            CREATE TABLE IF NOT EXISTS orchestration_v2_effect_outbox (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                status TEXT NOT NULL
            );
        ''')
        db.commit()
        return db

    def add_thread(self, db, tid, *, days_ago=10, archived=False, deleted=False, settled=False,
                   settled_override=False, active_pt=None, forked_from=None):
        ts = _iso(self.now - days_ago * fx.DAY)
        payload = {}
        if settled:
            payload['settledAt'] = ts
        if settled_override:
            payload['settledOverride'] = 'settled'
        if forked_from is not None:
            payload['forkedFrom'] = {'type': 'run', 'threadId': forked_from}
        db.execute(
            'INSERT OR REPLACE INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)',
            (tid, ts, ts if archived else None, ts if deleted else None, active_pt, json.dumps(payload)),
        )
        db.commit()

    def add_scope(self, db, sid, tid):
        db.execute(
            'INSERT OR REPLACE INTO orchestration_v2_projection_checkpoint_scopes VALUES (?, ?, ?)',
            (sid, tid, '{}'),
        )
        db.commit()

    def add_cp(self, db, cid, tid, sid, ordinal, *, run_id=None, parent_id=None, pt_id=None, days_ago=10):
        ts = _iso(self.now - days_ago * fx.DAY)
        db.execute(
            'INSERT OR REPLACE INTO orchestration_v2_projection_checkpoints VALUES (?, ?, ?, ?, ?, ?, ?)',
            (cid, tid, sid, run_id, parent_id, ordinal, ts),
        )
        if run_id is not None:
            db.execute(
                'INSERT OR REPLACE INTO orchestration_v2_projection_runs VALUES (?, ?, ?)',
                (run_id, tid, pt_id),
            )
        db.commit()

    def write_ref(self, ref, *, days_ago=10, content='snap'):
        stamp = f'@{int(self.now - days_ago * fx.DAY)} +0000'
        env = {'GIT_COMMITTER_DATE': stamp, 'GIT_AUTHOR_DATE': stamp}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            blob = self.git(self.repo, 'hash-object', '-w', '--stdin', input=f'{content}-{ref}\n').strip()
            tree = self.git(self.repo, 'mktree', input=f'100644 blob {blob}\tfile.txt\n').strip()
            oid = self.git(self.repo, 'commit-tree', tree, '-m', f't3 checkpoint {ref}').strip()
            self.git(self.repo, 'update-ref', ref, oid)
            return oid
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def git(self, cwd, *args, input=None):
        import subprocess
        done = subprocess.run(['git', *args], cwd=cwd, input=input, capture_output=True, text=True, check=True)
        return done.stdout

    def list_t3_refs(self):
        out = self.git(self.repo, 'for-each-ref', '--format=%(refname)', 'refs/t3/')
        return sorted(line for line in out.splitlines() if line)

    def v2_ref(self, sid, ordinal):
        return f'refs/t3/orchestration-v2/checkpoints/{self.c.checkpoints.scope_key(sid)}/ordinal/{ordinal}'

    def v1_ref(self, tid, turn):
        return f'refs/t3/checkpoints/{self.c.checkpoints.thread_key(tid)}/turn/{turn}'

    def cp_cfg(self, repos=None, **over):
        return self.cfg(checkpoints={'repos': [self.repo] if repos is None else repos, **over})


class Checkpoints(Case):
    def test_command_timeout_stops_git_and_its_child(self):
        # The child holds a pipe open. EOF proves it exited even if init has not reaped it yet.
        fifo = self.path('child')
        os.mkfifo(fifo)
        script = self.file(self.path('fake-git'), '#!/bin/sh\nsleep 10 > child &\nwait\n')
        os.chmod(script, 0o755)
        with open(fifo, 'rb', buffering=0, opener=lambda p, f: os.open(p, f | os.O_NONBLOCK)) as reader, \
                mock.patch.object(self.c.facts, 'GIT', script), mock.patch.object(self.c.facts, 'COMMAND_SECONDS', 1):
            with self.assertRaisesRegex(self.c.facts.Unreadable, 'gave no answer'):
                self.c.facts.git(self.dir, 'status')
            self.assertTrue(select.select([reader], [], [], 1)[0], 'git child still running')
            self.assertEqual(reader.read(), b'')

    def test_no_repos_means_nothing_is_looked_at(self):
        self.write_ref(self.v2_ref('scope:unused', 1), days_ago=30)
        read = AssertionError('checkpoint state was read')
        with mock.patch.object(self.c.checkpoints, 'read_checkpoint_state', side_effect=read):
            plan = self.plan(self.cfg())
            self.assertEqual((plan.items, plan.kept), ([], []))
            self.assertEqual(self.run_cleaner(self.cfg())[0], 0)

    def test_full_run_counts_for_hourly_retention(self):
        cfg = self.cp_cfg()
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertEqual(self.c.daily.read_status(cfg, self.c.daily.CHECKPOINT_FILE), {'day': _iso(self.now)[:10]})

    def test_healthy_disk_retries_checkpoint_retention_then_waits_until_tomorrow(self):
        ref = self.v2_ref('scope', 1)
        self.write_ref(ref)
        job = self.old_dir('unfinished')
        other = self.old_dir('eligible')
        cfg = self.tmp_cfg(checkpoints={'repos': [self.repo]}, daily={'mode': 'run'})
        journal = [{'kind': 'path', 'path': job, 'rule': 'tmp'}]
        os.makedirs(os.path.dirname(cfg.journal_file), exist_ok=True)
        self.c.engine.write_journal(cfg, journal)

        def tick(day=0):
            return self.c.daily.daily(cfg, lambda line: None, facts=self.facts, hourly=True,
                                      free=lambda path: 1000, now=lambda: self.now + day * fx.DAY)

        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        with open(self.db_path, 'w') as f:
            f.write('broken')
        self.assertEqual(tick(), 1)
        self.assertEqual(self.list_t3_refs(), [ref])
        os.unlink(self.db_path)
        db = self.create_v2_db()
        self.add_thread(db, 'old', settled=True)
        self.add_scope(db, 'scope', 'old')
        db.close()
        self.assertEqual(tick(), 0)
        self.assertEqual(self.list_t3_refs(), [])
        self.write_ref(ref)
        self.assertEqual(tick(), 0)
        self.assertEqual(self.list_t3_refs(), [ref])
        self.assertEqual(tick(day=1), 0)
        self.assertEqual(self.list_t3_refs(), [])
        self.assertTrue(os.path.isdir(job) and os.path.isdir(other))
        self.assertEqual(self.c.engine.read_journal(cfg), journal)
        self.assertEqual(self.c.daily.read_status(cfg), {})

    def test_prunes_old_settled_archived_deleted_and_keeps_live_and_recent(self):
        db = self.create_v2_db()
        self.add_thread(db, 't-deleted', days_ago=0, deleted=True)
        self.add_thread(db, 't-settled-old', days_ago=10, settled=True)
        self.add_thread(db, 't-settled-override', days_ago=10, settled_override=True)
        self.add_thread(db, 't-archived-old', days_ago=10, archived=True)
        self.add_thread(db, 't-settled-new', days_ago=2, settled=True)
        self.add_thread(db, 't-live', days_ago=20)
        for tid in ('t-deleted', 't-settled-old', 't-settled-override', 't-archived-old', 't-settled-new', 't-live'):
            self.add_scope(db, f's:{tid}', tid)
        db.close()

        gone = [
            self.v2_ref('s:t-deleted', 1),
            self.v2_ref('s:t-settled-old', 1),
            self.v2_ref('s:t-settled-override', 1),
            self.v2_ref('s:t-archived-old', 1),
            self.v1_ref('t-deleted', 2),
            self.v1_ref('t-settled-old', 2),
        ]
        stay = [
            self.v2_ref('s:t-settled-new', 1),
            self.v2_ref('s:t-live', 1),
            self.v1_ref('t-live', 1),
            self.v2_ref('s:foreign-home-scope', 1),
        ]
        for ref in gone:
            self.write_ref(ref, days_ago=10)
        self.write_ref(stay[0], days_ago=2)
        for ref in stay[1:]:
            self.write_ref(ref, days_ago=30)

        cfg = self.cp_cfg(days=7)
        plan = self.plan(cfg)
        item = self.assertDeletes(plan, self.repo, 'checkpoints')
        self.assertEqual(sorted(r for r, _ in item.refs), sorted(gone))
        with mock.patch.object(self.c.checkpoints, 'git', wraps=self.c.facts.git) as git:
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertNotIn('gc', [call.args[1] for call in git.call_args_list])
        self.assertEqual(self.list_t3_refs(), sorted(stay))

        # Running again is a clean no-op.
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual([l for l in lines if l.startswith('deleted ')], [])
        self.assertEqual(self.list_t3_refs(), sorted(stay))

    def test_recent_ref_committer_time_keeps_old_settled_thread(self):
        db = self.create_v2_db()
        self.add_thread(db, 't-settled', days_ago=20, settled=True)
        self.add_scope(db, 's:t-settled', 't-settled')
        db.close()
        ref = self.v2_ref('s:t-settled', 1)
        self.write_ref(ref, days_ago=2)
        self.assertEqual(self.plan(self.cp_cfg(days=7)).items, [])

    def test_keeps_run_fork_ancestry_and_in_flight_outbox(self):
        db = self.create_v2_db()
        self.add_thread(db, 't-grandparent', days_ago=30, deleted=True)
        self.add_thread(db, 't-parent', days_ago=20, settled=True, forked_from='t-grandparent')
        self.add_thread(db, 't-child', days_ago=1, forked_from='t-parent')
        self.add_thread(db, 't-outbox', days_ago=30, deleted=True)
        db.execute("INSERT INTO orchestration_v2_effect_outbox VALUES ('ob-1', 't-outbox', 'pending')")
        for tid in ('t-grandparent', 't-parent', 't-child', 't-outbox'):
            self.add_scope(db, f's:{tid}', tid)
        db.commit()
        db.close()

        refs = [self.v2_ref(f's:{tid}', 1) for tid in ('t-grandparent', 't-parent', 't-child', 't-outbox')]
        for ref in refs:
            self.write_ref(ref, days_ago=30)

        plan = self.plan(self.cp_cfg(days=7))
        self.assertEqual(plan.items, [])
        self.assertEqual(self.run_cleaner(self.cp_cfg(days=7))[0], 0)
        self.assertEqual(self.list_t3_refs(), sorted(refs))

    def test_live_thread_prunes_old_superseded_provider_sessions_and_keeps_restorable(self):
        db = self.create_v2_db()
        self.add_thread(db, 't-orch', days_ago=0, active_pt='pt-new')
        self.add_scope(db, 's:orch', 't-orch')
        # ordinal 0 (thread_start): always kept even if old
        self.add_cp(db, 'cp-0', 't-orch', 's:orch', 0, run_id=None, parent_id=None, days_ago=30)
        # old superseded provider thread turns (> 7d) -> pruned
        self.add_cp(db, 'cp-1', 't-orch', 's:orch', 1, run_id='r-1', parent_id='cp-0', pt_id='pt-old', days_ago=20)
        self.add_cp(db, 'cp-2', 't-orch', 's:orch', 2, run_id='r-2', parent_id='cp-1', pt_id='pt-old', days_ago=15)
        # recent superseded turn (< 7d) -> kept
        self.add_cp(db, 'cp-3', 't-orch', 's:orch', 3, run_id='r-3', parent_id='cp-2', pt_id='pt-recent', days_ago=2)
        # baseline right before active provider thread (parent of cp-5) -> kept even if old
        self.add_cp(db, 'cp-4', 't-orch', 's:orch', 4, run_id=None, parent_id='cp-3', pt_id=None, days_ago=10)
        # active provider thread turn -> kept even if old
        self.add_cp(db, 'cp-5', 't-orch', 's:orch', 5, run_id='r-5', parent_id='cp-4', pt_id='pt-new', days_ago=10)
        db.close()

        for ordn, age in ((0, 30), (1, 20), (2, 15), (3, 2), (4, 10), (5, 10), (6, 20)):
            # ordinal 6 is not in DB (e.g. just captured before projection commit) -> must be kept!
            self.write_ref(self.v2_ref('s:orch', ordn), days_ago=age)

        cfg = self.cp_cfg(days=7, supersededDays=7)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        expected_stay = sorted(self.v2_ref('s:orch', n) for n in (0, 3, 4, 5, 6))
        self.assertEqual(self.list_t3_refs(), expected_stay)

    def test_live_checkpoint_with_no_recorded_provider_thread_is_kept(self):
        db = self.create_v2_db()
        self.add_thread(db, 't-gap', days_ago=0, active_pt='pt-new')
        self.add_scope(db, 's:gap', 't-gap')
        self.add_cp(db, 'cp-1', 't-gap', 's:gap', 1, run_id='r-1', pt_id='pt-old', days_ago=20)
        # no provider thread is recorded for its run, so nothing says it is superseded
        self.add_cp(db, 'cp-2', 't-gap', 's:gap', 2, run_id='r-gone', days_ago=20)
        self.add_cp(db, 'cp-3', 't-gap', 's:gap', 3, run_id='r-3', pt_id='pt-old', days_ago=20)
        self.add_cp(db, 'cp-5', 't-gap', 's:gap', 5, run_id='r-5', pt_id='pt-new', days_ago=20)
        db.close()
        for ordn in (1, 2, 3, 5):
            self.write_ref(self.v2_ref('s:gap', ordn), days_ago=20)
        code, lines = self.run_cleaner(self.cp_cfg(days=7, supersededDays=7))
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.list_t3_refs(), sorted(self.v2_ref('s:gap', n) for n in (2, 5)))

    def test_live_scope_without_a_whole_active_ordinal_keeps_every_ref(self):
        db = self.create_v2_db()
        self.add_thread(db, 't-odd', days_ago=0, active_pt='pt-new')
        self.add_scope(db, 's:odd', 't-odd')
        self.add_cp(db, 'cp-1', 't-odd', 's:odd', 1, run_id='r-1', pt_id='pt-old', days_ago=20)
        self.add_cp(db, 'cp-2', 't-odd', 's:odd', 'x', run_id='r-2', pt_id='pt-new', days_ago=20)
        db.close()
        self.write_ref(self.v2_ref('s:odd', 1), days_ago=20)
        code, lines = self.run_cleaner(self.cp_cfg(days=7, supersededDays=7))
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.list_t3_refs(), [self.v2_ref('s:odd', 1)])

    def test_empty_or_missing_databases_prune_nothing_and_corrupt_refuses(self):
        ref = self.v2_ref('s:any', 1)
        self.write_ref(ref, days_ago=30)
        # No database at all -> safe no-op, exit 0.
        self.assertEqual(self.run_cleaner(self.cp_cfg())[0], 0)
        self.assertEqual(self.list_t3_refs(), [ref])

        # Empty valid V2 schema -> safe no-op, exit 0.
        self.create_v2_db().close()
        self.assertEqual(self.run_cleaner(self.cp_cfg())[0], 0)
        self.assertEqual(self.list_t3_refs(), [ref])

        # Corrupt database -> refused ('could not read'), exit 1, ref stays.
        with open(self.db_path, 'w') as f:
            f.write('not a sqlite database')
        code, lines = self.run_cleaner(self.cp_cfg())
        self.assertEqual(code, 1, lines)
        self.assertEqual(self.list_t3_refs(), [ref])

    def test_second_db_with_live_thread_overrides_dead_in_first_db(self):
        db1 = self.create_v2_db(self.db_path)
        self.add_thread(db1, 't-shared', days_ago=20, deleted=True)
        self.add_scope(db1, 's:shared', 't-shared')
        db1.close()

        db2_path = self.path('home', '.t3-second', 'userdata', 'statev2.sqlite')
        db2 = self.create_v2_db(db2_path)
        self.add_thread(db2, 't-shared', days_ago=1)
        self.add_scope(db2, 's:shared', 't-shared')
        db2.close()

        ref = self.v2_ref('s:shared', 1)
        self.write_ref(ref, days_ago=20)
        self.assertEqual(self.plan(self.cp_cfg()).items, [])

    def test_keep_file_and_git_lock_prevent_pruning(self):
        db = self.create_v2_db()
        self.add_thread(db, 't-del', days_ago=20, deleted=True)
        self.add_scope(db, 's:del', 't-del')
        db.close()
        ref = self.v2_ref('s:del', 1)
        self.write_ref(ref, days_ago=20)

        keep_file = os.path.join(self.repo, 'KEEP')
        open(keep_file, 'w').close()
        self.assertKept(self.plan(self.cp_cfg()), self.repo, 'KEEP file')
        os.unlink(keep_file)

        lock_file = os.path.join(self.repo, '.git', 'packed-refs.lock')
        open(lock_file, 'w').close()
        self.assertKept(self.plan(self.cp_cfg()), self.repo, 'git busy')
        os.unlink(lock_file)

        self.assertDeletes(self.plan(self.cp_cfg()), self.repo, 'checkpoints')

    def test_recheck_catches_thread_becoming_live_before_delete(self):
        db = self.create_v2_db()
        self.add_thread(db, 't-flip', days_ago=20, settled=True)
        self.add_scope(db, 's:flip', 't-flip')
        db.close()
        ref = self.v2_ref('s:flip', 1)
        self.write_ref(ref, days_ago=20)

        real_recheck = self.c.checkpoints.recheck

        def flip_then_recheck(cfg, facts, item):
            conn = sqlite3.connect(self.db_path)
            conn.execute("UPDATE orchestration_v2_projection_threads SET payload_json='{}' WHERE thread_id='t-flip'")
            conn.commit()
            conn.close()
            return real_recheck(cfg, facts, item)

        with mock.patch.object(self.c.checkpoints, 'recheck', flip_then_recheck):
            code, lines = self.run_cleaner(self.cp_cfg())
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.list_t3_refs(), [ref])

    def test_config_floors_and_home_path_refused(self):
        for bad in ({'days': 0}, {'supersededDays': 0}, {'repos': ['~/']}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.cfg(checkpoints=bad)


MUTATIONS = {
    'keep unknown refs': ('checkpoints', "if not tids:\n        return 'keep', 'unknown'",
                          "if not tids:\n        return 'prune', 'unknown'",
                          Checkpoints, 'test_prunes_old_settled_archived_deleted_and_keeps_live_and_recent'),
    'keep run-fork ancestry': ('checkpoints', "src = forked_from.get(cur)",
                               "src = None",
                               Checkpoints, 'test_keeps_run_fork_ancestry_and_in_flight_outbox'),
    'keep active and ordinal 0': ('checkpoints', "if ordn == 0 or pt == apt:",
                                  "if False:",
                                  Checkpoints, 'test_live_thread_prunes_old_superseded_provider_sessions_and_keeps_restorable'),
    'age floor on settled': ('checkpoints', "if now - newest >= cfg.checkpoint_days * DAY:",
                             "if True:",
                             Checkpoints, 'test_recent_ref_committer_time_keeps_old_settled_thread'),
    'corrupt db refuses': ('checkpoints', "raise Unreadable(f'{path}: {ex}') from None",
                           "pass",
                           Checkpoints, 'test_empty_or_missing_databases_prune_nothing_and_corrupt_refuses'),
}


class RedCheck(unittest.TestCase):
    def test_every_guard_is_tested(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main()
