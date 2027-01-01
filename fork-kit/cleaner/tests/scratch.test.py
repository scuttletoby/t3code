"""The `agent-scratch` rule and its keep-first step (lib/cleaner/rules.py, engine.py, config.py, facts.py): the
scratch folders agent sessions leave behind (`<root>/<project>/<session id>`). Everything lives in the test's own
temporary folder: the scratch root, the archive, the transcripts and a fake /proc. RedCheck breaks each refusal and
each keep-first step in a copy of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/scratch.test.py
"""
import hashlib, json, os, pwd, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402

DAY = fx.DAY
PROJECT = '-work-acme-widget'
SID = '7d2f9c41-58ab-4e0f-9a3c-2b6e1f0d8c57'
OTHER = '11111111-2222-4333-8444-555555555555'
REPORT = '# verdict\nall good\n'


class Case(fx.Case):
    c = fx.load()

    def setUp(self):
        super().setUp()
        self.scratch = self.mkdir('scratch')
        self.archive = self.path('state', 'kept')

    def run_cleaner(self, cfg, really=True, **over):
        self.settle()
        return super().run_cleaner(cfg, really, **over)

    def settle(self):
        """Waits until the clock the delete reads (rules.clock: on Linux the coarse one, a tick of 1-10 ms) is past
        the last change the test made under the scratch root. The delete stops on an inode time at or after its
        last check, so a folder the test changed in the same tick as that check (made, or half deleted by an earlier
        run) read as changed since: the run failed now and then (on a 4 ms tick, in most runs). Real sessions are days
        old; a file made during the run is still caught (test_a_file_made_after_the_last_check_...)."""
        newest = max([os.lstat(self.scratch).st_ctime if os.path.lexists(self.scratch) else 0] +
                     [os.lstat(os.path.join(where, name)).st_ctime
                      for where, dirs, files in os.walk(self.scratch) for name in dirs + files])
        deadline = time.monotonic() + 1
        while self.c.rules.clock() <= newest and time.monotonic() < deadline:
            time.sleep(0.001)

    def scfg(self, keep=None, **scratch):
        section = {'enabled': True, 'root': self.scratch, 'keepFirst': {'archive': self.archive, **(keep or {})}, **scratch}
        return self.cfg(agentScratch=section)

    def session(self, sid=SID, days=10, files=None, project=PROJECT):
        """A session folder `days` days old. `files`: {relative path: text}; by default a small report, a result,
        a note one folder down, and things not worth keeping."""
        path = self.mkdir('scratch', project, sid)
        files = files if files is not None else {
            'scratchpad/notes.md': REPORT, 'scratchpad/result.json': '{"ok": true}\n',
            'scratchpad/run-1/summary.md': 'summary\n', 'scratchpad/clone/package.json': '{}\n',
            'scratchpad/clone/src/deep.md': 'deep\n', 'scratchpad/shot.png': 'png', 'tasks/b1.output': 'output\n'}
        for rel, text in files.items():
            self.file(os.path.join(path, *rel.split('/')), text)
        return self.age(path, days)

    def kept_copy(self, sid=SID, project=PROJECT, name=None):
        folder = os.path.join(self.archive, project, name or sid)
        with open(os.path.join(folder, 'manifest.json')) as f:
            return folder, json.load(f)

    def journal(self, cfg):
        return self.c.engine.read_journal(cfg)

    def live(self, processes, again=None, pauses=None, services=None, locks=('', '')):
        """Facts readers with a fake /proc of `processes` (and the cleaner itself, pid 100). `again`: what /proc holds
        after the pause before the second look (the same when not given; `100: None` leaves the cleaner out); `pauses`
        gets each pause asked for. `services`: what the system manager says of a system service, {unit: (main pid,
        User=)} (it cannot tell of any other). `locks`: the lock list of the first and of the second look."""
        root = self.fake_proc({100: {'cwd': '/'}, **processes}, locks=locks[0])

        def sleep(seconds):
            if pauses is not None:
                pauses.append(seconds)
            if again is not None:
                self.fake_proc({pid: p for pid, p in {100: {'cwd': '/'}, **again}.items() if p is not None},
                               locks=locks[1])

        def show(unit):
            if unit not in (services or {}):
                raise self.c.facts.Unreadable(f'no unit {unit}')
            return services[unit]
        return {'processes': lambda: self.c.facts.read_processes(root, 100, sleep=sleep, show=show)}

    def boom(self, text='/proc: Permission denied'):
        def read():
            raise self.c.facts.Unreadable(text)
        return read


class Rule(Case):
    def test_hourly_temp_batch_resumes_past_live_scratch_without_running_other_rules(self):
        live = self.session(OTHER)
        old = self.session(SID)
        self.words.add(OTHER)
        self.settle()
        tmp = self.old_dir('job-one')
        cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7}, 'maxEntries': 1},
                       agentScratch={'enabled': True, 'root': self.scratch, 'keepFirst': {'archive': self.archive}},
                       checkpoints={'repos': [self.trees]}, daily={'mode': 'run', 'outDir': self.path('state', 'daily')})
        untouched = self.mkdir('unrelated')
        journal = [{'rule': 'idle', 'kind': 'path', 'path': untouched}]
        os.makedirs(cfg.daily_dir, exist_ok=True)
        self.c.engine.write_journal(cfg, journal)
        marker = self.c.daily.CHECKPOINT_FILE
        today = time.strftime('%Y-%m-%d', time.gmtime(self.now))
        self.c.daily.write_json(cfg.daily_dir, marker, {'day': today})

        def tick():
            with mock.patch.object(self.c.rules, 'plan', side_effect=AssertionError('full plan')), \
                    mock.patch.object(self.c.checkpoints, 'plan_checkpoints', side_effect=AssertionError('checkpoints')):
                lines = []
                code = self.c.daily.daily(cfg, lines.append, facts=self.facts, now=lambda: self.now,
                                          free=lambda path: 1000, hourly=True)
                self.assertEqual(code, 0, lines)
        tick()
        self.assertFalse(os.path.exists(tmp))
        self.assertTrue(os.path.isdir(old))
        tick()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.isdir(live))
        self.assertEqual(self.c.engine.read_journal(cfg), journal)
        self.assertEqual(self.c.daily.read_status(cfg), {})

    def test_a_gone_idle_session_is_deleted_after_its_reports_are_kept(self):
        path = self.session()
        cfg = self.scfg()
        plan = self.plan(cfg)
        item = self.assertDeletes(plan, path, 'agent-scratch')
        self.assertIn('session gone, not changed for 10 days; keep first: 4 files', item.why)
        self.assertEqual([name for name, _ in item.look.keep_first],
                         ['scratchpad/notes.md', 'scratchpad/result.json', 'scratchpad/run-1/summary.md', 'tasks/b1.output'])
        code, lines = self.run_cleaner(cfg, really=False)                  # the plan shows both
        self.assertEqual(code, 0, lines)
        self.assertIn(f'  would keep first {path}/scratchpad/notes.md (19 B)', lines)
        self.assertTrue(any(line.startswith(f'would delete {path} (') for line in lines), lines)
        self.assertTrue(any(line.startswith('  agent-scratch: would keep first 4 files') for line in lines), lines)
        self.assertFalse(os.path.exists(self.archive))
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(path))
        self.assertTrue(os.path.isdir(os.path.join(self.scratch, PROJECT)), 'a project folder never goes')
        folder, manifest = self.kept_copy()
        self.assertEqual((manifest['source'], manifest['project'], manifest['session'], manifest['rule']),
                         (path, PROJECT, SID, 'agent-scratch'))
        self.assertEqual([f['path'] for f in manifest['files']],
                         ['scratchpad/notes.md', 'scratchpad/result.json', 'scratchpad/run-1/summary.md', 'tasks/b1.output'])
        self.assertEqual((manifest['notCopied'], manifest['linksOut']), ([], []))
        for f in manifest['files']:
            with open(os.path.join(folder, *f['path'].split('/')), 'rb') as copy:
                body = copy.read()
            self.assertEqual((hashlib.sha256(body).hexdigest(), len(body)), (f['sha256'], f['bytes']))
        with open(os.path.join(folder, 'scratchpad', 'notes.md')) as f:
            self.assertEqual(f.read(), REPORT)
        with open(cfg.log_file) as f:
            log = f.read().splitlines()
        first = [line for line in log if 'kept first ' in line]
        self.assertEqual(len(first), 1, log)
        self.assertLess(log.index(first[0]), next(i for i, line in enumerate(log) if ' deleting ' in line))
        freed = self.c.report.freed(cfg)
        self.assertEqual((freed.deletes, freed.skipped), (1, 0), 'the report reads the keep-first line as the cleaner\'s own')
        self.assertEqual(self.journal(cfg), [])
        code, lines = self.run_cleaner(cfg)                                # runs again: nothing left to do
        self.assertEqual((code, [line for line in lines if line.startswith(('deleted ', 'kept first '))]), (0, []))

    def test_a_session_with_nothing_worth_keeping_is_deleted_without_a_copy(self):
        path = self.session(files={'scratchpad/a.png': 'png'})
        clone = self.clone('clone', into=os.path.join(path, 'scratchpad'))
        self.installed_packages(clone)
        self.age(path, 10)
        cfg = self.scfg()
        self.assertIn('nothing to keep first', self.assertDeletes(self.plan(cfg), path).why)
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertFalse(os.path.lexists(path))
        self.assertFalse(os.path.exists(os.path.join(self.archive, PROJECT, SID)))

    def test_patterns_from_the_machine_file_pick_what_is_kept_first(self):
        path = self.session()
        plan = self.plan(self.scfg({'patterns': ['scratchpad/*.txt', 'scratchpad/run-*/*.md']}))
        self.assertEqual([n for n, _ in self.assertDeletes(plan, path).look.keep_first],
                         ['scratchpad/run-1/summary.md', 'tasks/b1.output'])
        plan = self.plan(self.scfg({'patterns': ['scratchpad/*.txt'], 'outputs': ['tasks/none-*']}))
        self.assertIn('nothing to keep first', self.assertDeletes(plan, path).why)
        for empty in ({'patterns': []}, {'outputs': []}):             # keep first cannot be turned off
            with self.subTest(empty=empty), self.assertRaises(machine_file.MachineFileError):
                self.scfg(empty)

    def test_a_report_too_large_to_keep_keeps_the_session(self):
        path = self.session(files={'scratchpad/notes.md': REPORT, 'scratchpad/dump.json': 'x' * (300 * 1024)})
        cfg = self.scfg()
        self.assertKept(self.plan(cfg), path, 'report too large to keep first', 'scratchpad/dump.json')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isfile(os.path.join(path, 'scratchpad', 'dump.json')))
        self.assertFalse(os.path.exists(self.archive), 'nothing is copied for a session that stays')
        item = self.c.rules.Item('session', path, 'agent-scratch', '', 1, self.c.guard.examine(cfg, self.facts(cfg), path, 'path'))
        with self.assertRaises(self.c.rules.KeepFirstError):        # nor by keep first itself
            self.c.rules.keep_first(cfg, item)

    def test_task_outputs_are_kept_first_and_a_larger_one_is_named(self):
        transcript = self.file(self.path('home', '.claude', 'projects', PROJECT, SID, 'subagents', 'a.jsonl'), 'agent')
        path = self.session(files={'scratchpad/notes.md': REPORT, 'tasks/b1.output': 'output\n',
                                   'tasks/big.output': 'y' * (300 * 1024), 'scratchpad/run.log': 'linked\n'})
        os.symlink('../scratchpad/run.log', os.path.join(path, 'tasks', 'in.output'))
        os.symlink(transcript, os.path.join(path, 'tasks', 'out.output'))
        os.symlink('/etc/hostname', os.path.join(path, 'tasks', 'etc.output'))
        self.age(path, 10)
        cfg = self.scfg()
        item = self.assertDeletes(self.plan(cfg), path)
        self.assertEqual([n for n, _ in item.look.keep_first], ['scratchpad/notes.md', 'tasks/b1.output', 'tasks/in.output'])
        self.assertEqual(item.look.keep_named, [('tasks/big.output', 300 * 1024)])
        self.assertIn('1 larger output named only', item.why)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(path))
        folder, manifest = self.kept_copy()
        self.assertEqual([f['path'] for f in manifest['files']], ['scratchpad/notes.md', 'tasks/b1.output', 'tasks/in.output'])
        with open(os.path.join(folder, 'tasks', 'in.output')) as f:
            self.assertEqual(f.read(), 'linked\n')
        self.assertFalse(os.path.islink(os.path.join(folder, 'tasks', 'in.output')))
        self.assertEqual([(f['path'], f['bytes'], f['sha256']) for f in manifest['notCopied']],
                         [('tasks/big.output', 300 * 1024, hashlib.sha256(b'y' * (300 * 1024)).hexdigest())])
        self.assertFalse(os.path.exists(os.path.join(folder, 'tasks', 'big.output')))
        self.assertEqual(sorted((f['path'], f['to']) for f in manifest['linksOut']),
                         [('tasks/etc.output', '/etc/hostname'), ('tasks/out.output', transcript)])
        with open(transcript) as f:
            self.assertEqual(f.read(), 'agent', 'a link out is never followed')

    def test_too_much_to_keep_first_keeps_the_session_whole(self):
        path = self.session()
        self.assertKept(self.plan(self.scfg({'maxSessionBytes': 10})), path, 'too much to keep first', '4 files')
        self.assertEqual(self.run_cleaner(self.scfg({'maxSessionBytes': 10}))[0], 0)
        self.assertTrue(os.path.isdir(path))

    def test_a_link_is_never_followed_into_or_kept_from(self):
        path = self.session(files={'scratchpad/notes.md': REPORT})
        secret = self.file(self.path('home', 'private.md'), 'private')
        os.symlink(secret, os.path.join(path, 'scratchpad', 'linked.md'))
        self.age(path, 10)
        item = self.assertDeletes(self.plan(self.scfg()), path)
        self.assertEqual([n for n, _ in item.look.keep_first], ['scratchpad/notes.md'])

    def test_only_session_folders_are_candidates(self):
        self.session()
        other = [self.age(self.mkdir('scratch', PROJECT, 'not-a-session'), 30),
                 self.file(self.path('scratch', PROJECT, OTHER + '.txt'), days=30),
                 self.age(self.mkdir('scratch', OTHER), 30)]           # directly in the root: no project folder
        plan = self.plan(self.scfg())
        for path in other:
            self.assertNotCandidate(plan, path)
        self.assertNotCandidate(plan, os.path.join(self.scratch, PROJECT))
        os.symlink(self.path('home'), self.path('scratch', 'linked-project'))
        self.assertKept(self.plan(self.scfg()), self.path('scratch', 'linked-project'), 'symbolic link')


class Refusals(Case):
    def test_a_recent_change_keeps_it(self):
        path = self.session(days=10)
        self.file(os.path.join(path, 'scratchpad', 'new.md'), days=1)
        self.assertNotCandidate(self.plan(self.scfg()), path)
        self.age(path, 4)
        self.assertNotCandidate(self.plan(self.scfg(days=5)), path)
        self.assertDeletes(self.plan(self.scfg()), path)
        self.assertDeletes(self.plan(self.scfg(days=3)), path)

    def test_a_live_session_is_kept_by_its_command_line(self):
        path = self.session()
        for text in (f'claude --session-id={SID} --model x', f'claude --resume {SID}', f'node cli.js -r "{SID}"'):
            with self.subTest(text=text):
                self.texts = [text]
                self.assertKept(self.plan(self.scfg()), path, 'session alive')
        self.texts = [f'claude --session-id={SID}0', f'claude --session-id={OTHER}']    # no whole word: not this one
        self.assertDeletes(self.plan(self.scfg()), path)

    def test_a_live_session_is_kept_by_a_child_process_environment(self):
        path = self.session()
        root = self.fake_proc({100: {'cwd': '/'}, 200: {'cmdline': ['bash'], 'environ': {'CLAUDE_CODE_SESSION_ID': SID}}})
        live = {'processes': lambda: self.c.facts.read_processes(root, 100)}
        self.assertKept(self.plan(self.scfg(), **live), path, 'session alive')
        root = self.fake_proc({100: {'cwd': '/'}, 200: {'cmdline': ['bash'], 'environ': {'CLAUDE_CODE_SESSION_ID': OTHER}}})
        self.assertDeletes(self.plan(self.scfg(), **live), path)

    def test_a_process_list_that_cannot_be_read_keeps_it(self):
        path = self.session()
        self.assertKept(self.plan(self.scfg(), processes=self.boom()), path, 'could not read', 'process list')
        code, lines = self.run_cleaner(self.scfg(), processes=self.boom())
        self.assertEqual(code, 1, lines)
        self.assertTrue(os.path.isdir(path))

    def test_a_recent_transcript_keeps_it(self):
        path = self.session()
        self.transcript_times = {SID: self.now - 1 * DAY}
        self.assertKept(self.plan(self.scfg()), path, 'transcript changed under 3 days ago')
        self.transcript_times = {SID: self.now - 5 * DAY, OTHER: self.now}
        self.assertDeletes(self.plan(self.scfg()), path)
        self.assertKept(self.plan(self.scfg(), transcripts=self.boom('~/.claude/projects: denied')), path,
                        'could not read', 'transcripts')

    def test_transcripts_are_read_by_their_times_only(self):
        home = self.path('home')
        globs = [os.path.join(home, '.claude*', 'projects', '*')]
        a = self.file(os.path.join(home, '.claude', 'projects', PROJECT, SID + '.jsonl'), '{}', days=4)
        self.mkdir('home', '.claude-second', 'projects', PROJECT, OTHER, 'subagents')
        self.file(os.path.join(home, '.claude', 'projects', PROJECT, 'notes.txt'), days=1)
        third = '33333333-2222-4333-8444-555555555555'                     # a config folder that is a link
        self.file(self.path('elsewhere', 'cfg', 'projects', PROJECT, third + '.jsonl'), '{}')
        os.symlink(self.path('elsewhere', 'cfg'), os.path.join(home, '.claude-linked'))
        found = self.c.facts.read_transcripts(globs)
        self.assertAlmostEqual(found[SID], max(os.stat(a).st_mtime, os.stat(a).st_ctime), places=3)
        self.assertIn(OTHER, found)
        self.assertIn(third, found)
        for missing in ([self.path('nobody', 'projects', '*')], [os.path.join(home, '.config', 'claude', 'projects', '*')]):
            with self.subTest(missing=missing), self.assertRaises(self.c.facts.Unreadable):   # moved: no answer
                self.c.facts.read_transcripts(missing)
        if os.geteuid() != 0:
            fx.read_only(os.path.join(home, '.claude', 'projects', PROJECT))
            os.chmod(os.path.join(home, '.claude', 'projects', PROJECT), 0)
            with self.assertRaises(self.c.facts.Unreadable):
                self.c.facts.read_transcripts(globs)

    def test_the_transcript_folders_come_from_the_machine_file(self):
        path = self.session()
        self.assertEqual(self.scfg().transcript_globs, (os.path.join(self.home, '.claude*', 'projects', '*'),))
        real = {'transcripts': None}                                       # the kit's own reader
        self.file(os.path.join(self.home, '.claude', 'projects', PROJECT, SID + '.jsonl'), '{}', days=1)
        self.assertKept(self.plan(self.scfg(), **real), path, 'transcript changed under 3 days ago')
        moved = self.mkdir('moved', 'claude', 'projects', PROJECT)
        self.file(os.path.join(moved, OTHER + '.jsonl'), '{}', days=1)
        cfg = self.scfg(transcripts=[self.path('moved', '*', 'projects', '*')])
        self.assertDeletes(self.plan(cfg, **real), path)
        cfg = self.scfg(transcripts=[self.path('moved', '*', 'projects', '*'), self.path('gone', 'projects', '*')])
        self.assertKept(self.plan(cfg, **real), path, 'could not read', 'no folder matches')
        code, lines = self.run_cleaner(cfg, **real)
        self.assertEqual(code, 1, lines)
        self.assertTrue(os.path.isdir(path))

    def test_a_lock_file_keeps_it(self):
        for name in ('session.lock', 'lock'):
            with self.subTest(name=name):
                path = self.session(files={'scratchpad/notes.md': REPORT, name: ''})
                self.assertKept(self.plan(self.scfg()), path, 'lock file', name)
                os.unlink(os.path.join(path, name))
        path = self.session(files={'scratchpad/notes.md': REPORT, 'scratchpad/clone/yarn.lock': ''})
        self.assertDeletes(self.plan(self.scfg()), path)                   # deeper: a clone's own, not the session's

    def test_a_process_with_a_handle_or_its_folder_in_it_keeps_it(self):
        path = self.session()
        cfg = self.scfg()
        for p in ({'fd': [os.path.join(path, 'tasks')]}, {'cwd': os.path.join(path, 'scratchpad', 'clone')},
                  {'fd': [os.path.join(path, 'tasks', 'b1.output') + ' (deleted)']}):
            with self.subTest(p=p):
                # An absolute command line, as real agents have: a relative one is read under the working folder.
                live = self.live({200: {'cmdline': ['/opt/agent/bin/claude'], 'start': self.now, **p}})
                self.assertKept(self.plan(cfg, **live), path, 'in use')                      # the plan: the guard
                refusal = self.c.rules.session_alive(cfg, self.facts(cfg, **live), path, None)   # the last word
                self.assertEqual((refusal.code, refusal.detail),
                                 ('session alive', 'a process works in it, has a file or folder in it open, or names its path'))
        live = self.live({200: {'cmdline': ['/opt/agent/bin/claude'], 'start': self.now, 'fd': [os.path.join(self.scratch, PROJECT, SID + '0')]}})
        self.assertDeletes(self.plan(cfg, **live), path)

    def test_a_session_cleared_into_a_new_id_is_kept_by_its_process(self):
        path = self.session()
        cfg = self.scfg()
        on = os.path.join(self.scratch, PROJECT, OTHER, 'tasks')        # /clear: the same process, a new session id
        for start in (None, self.now - 20 * DAY):
            with self.subTest(start=start):
                p = {'cmdline': ['claude'], 'fd': [on], 'comm': 'claude'}
                live = self.live({200: p if start is None else {**p, 'start': start}})
                self.assertKept(self.plan(cfg, **live), path, 'session alive', f'works in {OTHER} of the same project')
        for p in ({'start': self.now - 1 * DAY},                                    # began after this one was left
                  {'start': self.now - 20 * DAY, 'environ': {'CLAUDE_CODE_SESSION_ID': OTHER}},   # says it is that one
                  {'start': self.now - 20 * DAY, 'fd': [os.path.join(self.scratch, '-work-acme-other', OTHER, 'tasks')]}):
            with self.subTest(p=p):
                live = self.live({200: {'cmdline': ['claude'], 'fd': [on], **p}})
                self.assertDeletes(self.plan(cfg, **live), path)

    @unittest.skipIf(os.geteuid() == 0, 'root reads every process')
    def test_a_process_of_the_user_that_cannot_be_read_keeps_it(self):
        path = self.session()
        cfg = self.scfg()
        live = self.live({200: {'comm': 'node', 'hidden': True}})
        self.assertKept(self.plan(cfg, **live), path, 'hidden process', 'process 200 (node)')
        for name in ('gpg-agent', 'systemd'):                                      # helpers that hide on purpose
            with self.subTest(name=name):
                self.assertDeletes(self.plan(cfg, **self.live({200: {'comm': name, 'hidden': True}})), path)

    @unittest.skipIf(os.geteuid() == 0, 'root reads every process')
    def test_a_hidden_process_is_judged_by_its_nearest_readable_ancestor(self):
        path = self.session()
        cfg = self.scfg()
        codex = {'comm': 'codex', 'hidden': True, 'cmdline': ['codex', 'exec']}
        shell = {'comm': 'bash', 'cmdline': ['/bin/bash'], 'start': self.now - 20 * DAY}
        # The user's service manager, even one that can be read: what it starts is no agent's.
        manager = {'comm': 'systemd', 'cmdline': ['/lib/systemd/systemd', '--user'], 'parent': 1}
        priv = {'comm': 'sshd', 'cmdline': ['sshd: me [priv]'], 'uid': 0, 'start': self.now - 3 * DAY, 'parent': 1}
        sshd = {'comm': 'sshd', 'cmdline': ['sshd: me'], 'hidden': True, 'uid': os.getuid(),
                'start': self.now - 2 * DAY, 'parent': 150}
        tailscaled = {**priv, 'comm': 'tailscaled', 'cmdline': ['tailscaled'], 'start': sshd['start']}
        ssh = ['/usr/sbin/tailscaled', 'be-child', 'ssh']
        helper = {**sshd, 'comm': 'tailscaled', 'cmdline': [*ssh, '--shell']}
        cases = (
            # a Codex started by another session's tool: that session's, not this one's
            ('other session', {300: {**shell, 'environ': {'CLAUDE_CODE_SESSION_ID': OTHER}}, 200: {**codex, 'parent': 300}}, None),
            ('a server above it', {300: {**shell, 'cmdline': ['/usr/bin/node', 'server.js']}, 200: {**codex, 'parent': 300}}, None),
            ('through a hidden parent', {300: shell, 301: {**codex, 'parent': 300}, 200: {**codex, 'parent': 301}}, None),
            # the ancestor decides for it: its environment, its working folder
            ('this session', {300: {**shell, 'environ': {'CLAUDE_CODE_SESSION_ID': SID}}, 200: {**codex, 'parent': 300}},
             'session alive'),
            ('works in it', {300: {**shell, 'cwd': os.path.join(path, 'scratchpad')}, 200: {**codex, 'parent': 300}},
             'in use'),
            # no readable ancestor short of pid 1 or the user's service manager: nothing can be said
            ('under pid 1', {200: {**codex, 'parent': 1}}, 'hidden process'),
            ('under the service manager', {250: manager, 200: {**codex, 'parent': 250}}, 'hidden process'),
            ('under a hidden service manager', {250: {**manager, 'hidden': True}, 200: {**codex, 'parent': 250}}, 'hidden process'),
            ('its parent ended', {200: {**codex, 'parent': 4321}}, 'hidden process'),
            ('a parent that is its own child', {200: {**codex, 'parent': 201}, 201: {**codex, 'parent': 200}}, 'hidden process'),
            # a root daemon's helper handed to the user (sshd's session process): the daemon's, no agent's
            ('sshd\'s session process', {150: priv, 200: sshd}, None),
            ('the parent is root only in part', {150: {**priv, 'uid': (os.getuid(), 0, 0, 0)}, 200: sshd}, 'hidden process'),
            ('the parent has another name', {150: {**priv, 'comm': 'sudo'}, 200: sshd}, 'hidden process'),
            ('the parent started after it', {150: {**priv, 'start': self.now - 1 * DAY}, 200: sshd}, 'hidden process'),
            ('OpenSSH 9.8 and later', {150: {**priv, 'comm': 'sshd-session'}, 200: {**sshd, 'comm': 'sshd-session'}},
             None),
            ('Tailscale SSH', {150: tailscaled, 200: helper}, None),
            ('SFTP text in a shell command',
             {150: tailscaled, 200: {**helper, 'cmdline': [*ssh, '--cmd=echo --sftp', '--env-fd=3']}}, None),
            *((f'Tailscale SSH with {flag}',
              {150: tailscaled, 200: {**helper, 'cmdline': [*ssh, flag, '--cmd=tailscaled be-child sftp']}},
              'hidden process') for flag in ('--sftp', '-sftp', '--sftp=true', '-sftp=1')),
            ('Tailscale SFTP server',
             {150: tailscaled, 200: {**helper, 'cmdline': ['tailscaled', 'be-child', 'sftp']}}, 'hidden process'),
            ('empty helper command', {150: tailscaled, 200: {**helper, 'cmdline': []}}, 'hidden process'),
            ('unreadable helper command', {150: tailscaled, 200: {**helper, 'cmdline': None}}, 'hidden process'),
            ('Tailscale SSH shell in this session',
             {150: tailscaled, 200: helper, 300: {**shell, 'parent': 200, 'start': self.now, 'cwd': path}}, 'in use'),
            ('user-run tailscaled', {150: manager, 200: {**helper, 'cmdline': ['tailscaled', '--tun=userspace-networking']}},
             'hidden process'),
            # hidden for another reason than "not dumpable" (a root id or capability kept): it may have run a program
            ('it kept a root user id', {150: priv, 200: {**sshd, 'uid': (os.getuid(), os.getuid(), 0, os.getuid())}},
             'hidden process'),
            ('it kept root\'s group', {150: priv, 200: {**sshd, 'gid': 0}}, 'hidden process'),
            ('it kept capabilities', {150: priv, 200: {**sshd, 'cap': 0x3fffffffff}}, 'hidden process'),
            ('its own status unread', {150: priv, 200: {**sshd, 'status': False}}, 'hidden process'),
            ('a root python3 starts python3 as the user',
             {150: {**priv, 'comm': 'python3'}, 200: {**sshd, 'comm': 'python3', 'gid': 0}}, 'hidden process'),
            # only the known privilege-separated helpers: another root service's session child stays unknown
            ('a vsftpd session', {150: {**priv, 'comm': 'vsftpd'}, 200: {**sshd, 'comm': 'vsftpd'}}, 'hidden process'),
            # what the helper forks again (an internal-sftp worker) is the user's helper's, not root's
            ('under the helper', {150: priv, 200: {**sshd, 'parent': 201}, 201: sshd}, 'hidden process'),
        )
        for name, processes, code in cases:
            with self.subTest(case=name):
                plan = self.plan(cfg, **self.live(processes))
                if code is None:
                    self.assertDeletes(plan, path)
                else:
                    self.assertKept(plan, path, code)

    @unittest.skipIf(os.geteuid() == 0, 'root reads every process')
    def test_a_hidden_process_is_read_again_after_one_pause(self):
        """#1784: a process read as hidden once may only be starting or ending. After one pause for all of them it
        is read again: ended, it blocks nothing; readable, it is judged by what it shows; still hidden, it keeps."""
        path = self.session()
        cfg = self.scfg()
        started = self.now - 20 * DAY
        node = {'comm': 'node', 'hidden': True, 'start': started, 'cmdline': ['node']}
        shown = {'comm': 'node', 'start': started, 'cmdline': ['node']}
        on_other = os.path.join(self.scratch, PROJECT, OTHER, 'tasks')
        cases = (
            ('hidden then ended', {}, None),
            ('hidden then readable, elsewhere', {200: shown}, None),
            # (the guard read the list before the second look: the second look's answer is "session alive")
            ('hidden then readable and using the folder', {200: {**shown, 'cwd': os.path.join(path, 'scratchpad')}},
             'session alive'),
            ('still hidden', {200: node}, 'hidden process'),
            # another process under the pid: judged by its own read (its own start time: it began after this
            # session was left, so working in another session of the project says nothing of this one)
            ('pid reused by a new process', {200: {**shown, 'start': self.now, 'fd': [on_other]}}, None),
            ('pid reused by a new hidden process', {200: {**node, 'start': self.now}}, 'hidden process'),
            # the first read had this one's start: the same process, now readable, works there since before
            ('the same process, readable', {200: {**shown, 'fd': [on_other]}}, 'session alive'),
            # a process that started in the pause is read too
            ('a new process uses the folder', {300: {'cmdline': ['/opt/agent/bin/claude'], 'start': self.now,
                                                     'cwd': os.path.join(path, 'scratchpad')}}, 'session alive'),
            # a second list without the cleaner itself is no list: the first answer stands
            ('the second list does not show the cleaner', {100: None}, 'hidden process'),
        )
        for name, again, code in cases:
            with self.subTest(case=name):
                pauses = []
                plan = self.plan(cfg, **self.live({200: node}, again, pauses))
                self.assertEqual(pauses, [self.c.facts.HIDDEN_PAUSE])
                if code is None:
                    self.assertDeletes(plan, path)
                else:
                    self.assertKept(plan, path, code)
        # One pause for all hidden processes and every folder of the check, not one each.
        second = self.session(sid=OTHER)
        pauses = []
        plan = self.plan(cfg, **self.live({200: node, 201: {**node, 'comm': 'python3'}}, {}, pauses))
        self.assertEqual(pauses, [self.c.facts.HIDDEN_PAUSE])
        self.assertDeletes(plan, path)
        self.assertDeletes(plan, second)
        # Still hidden: both folders stay, and the second look is still taken once.
        pauses = []
        plan = self.plan(cfg, **self.live({200: node, 201: {**node, 'comm': 'python3'}}, None, pauses))
        self.assertEqual(pauses, [self.c.facts.HIDDEN_PAUSE])
        self.assertKept(plan, path, 'hidden process')
        self.assertKept(plan, second, 'hidden process')
        # Nothing hidden: no pause.
        pauses = []
        self.assertDeletes(self.plan(cfg, **self.live({200: shown}, None, pauses)), path)
        self.assertEqual(pauses, [])
        # Every process is read again, not only the hidden ones: a readable one that went to work in the session in
        # the pause keeps it.
        elsewhere = {'comm': 'bash', 'cmdline': ['/bin/bash'], 'start': started, 'cwd': '/'}
        plan = self.plan(cfg, **self.live({200: node, 300: elsewhere},
                                          {300: {**elsewhere, 'cwd': os.path.join(path, 'scratchpad')}}))
        self.assertKept(plan, path, 'in use')

    @unittest.skipIf(os.geteuid() == 0, 'root reads every process')
    def test_the_second_look_keeps_what_the_first_saw(self):
        """The second look merges with the first: paths, open files, locks and sockets of either look count, a
        process read in both keeps what it showed in each, and a readable process that ended stays as it was seen."""
        here = self.mkdir('looks')
        a, b, c, x = (os.path.join(here, n) for n in 'abcx')
        started = self.now - 20 * DAY
        lock = lambda ino: f'1: FLOCK  ADVISORY  WRITE 300 08:01:{ino} 0 EOF\n'      # noqa: E731
        root = self.fake_proc({100: {'cwd': '/'}, 200: {'comm': 'node', 'hidden': True, 'start': started},
                               300: {'cwd': a, 'fd': [x], 'start': started}, 301: {'cwd': c, 'start': started}},
                              locks=lock(11), sockets=[os.path.join(here, 's1')])

        def sleep(seconds):
            self.fake_proc({100: {'cwd': '/'}, 300: {'cwd': b, 'start': started}, 400: {'cwd': c, 'start': self.now}},
                           locks=lock(12), sockets=[os.path.join(here, 's2')])
        processes = self.c.facts.read_processes(root, 100, sleep=sleep, show=lambda unit: (0, ''))
        self.assertTrue(processes.look_again())
        for where in (a, b, c, x, os.path.join(here, 's1'), os.path.join(here, 's2')):
            self.assertTrue(processes.uses(where), where)
        self.assertEqual(processes.locks, {11, 12})
        own = {p.pid: p for p in processes.own}
        self.assertEqual(sorted(own), [100, 300, 301, 400])               # 200 (hidden) ended; 301 (readable) stays
        self.assertTrue({a, b, x} <= own[300].paths, own[300].paths)

    @unittest.skipIf(os.geteuid() == 0, 'root reads every process')
    def test_a_hidden_process_of_a_system_service_is_the_services(self):
        """A hidden `ssh` that is the main process of a system service root installed, with User= this user (a
        tunnel), is that service's. No other hidden process of the user in a system service is excused: cron, atd,
        an FTP server's session or an agent runner with User= may run an agent. Nor when a readable process of the
        user shares the service's cgroup, or one's cgroup is not known, or the system manager cannot tell."""
        path = self.session()
        cfg = self.scfg()
        units = self.mkdir('units')
        for name in ('tunnel.service', 'runner.service', 'tunnel@.service', 'cron.service', 'agents.service',
                     'vsftpd.service'):
            self.file(os.path.join(units, name), '[Service]\n')
        me = pwd.getpwuid(os.getuid()).pw_name
        tunnel = {'comm': 'ssh', 'hidden': True, 'parent': 1, 'cmdline': ['/usr/bin/ssh', '-N', 'host'],
                  'cgroup': '/system.slice/tunnel.service'}
        codex = {'comm': 'codex', 'hidden': True, 'parent': 1, 'cmdline': ['codex', 'exec']}
        main = {'tunnel.service': (200, me)}
        user = f'/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/app.slice'
        priv = {'comm': 'vsftpd', 'cmdline': ['vsftpd'], 'uid': 0, 'start': self.now - 3 * DAY, 'parent': 1,
                'cgroup': '/system.slice/vsftpd.service'}
        cases = (
            ('a system service', {200: tunnel}, main, None),
            ('in a slice of its own', {200: {**tunnel, 'cgroup': '/system.slice/net.slice/tunnel.service'}}, main, None),
            ('a template unit', {200: {**tunnel, 'cgroup': '/system.slice/tunnel@one.service'}},
             {'tunnel@one.service': (200, me)}, None),
            ('User= by its id', {200: tunnel}, {'tunnel.service': (200, str(os.getuid()))}, None),
            ('what it shows still counts', {200: {**tunnel, 'cmdline': ['ssh', '-o', f'ControlPath={path}/sock']}},
             main, 'in use'),
            ('not the main process', {200: tunnel}, {'tunnel.service': (999, me)}, 'hidden process'),
            ('User= another user', {200: tunnel}, {'tunnel.service': (200, 'root')}, 'hidden process'),
            ('no User= (root)', {200: tunnel}, {'tunnel.service': (200, '')}, 'hidden process'),
            ('the system manager cannot tell', {200: tunnel}, {}, 'hidden process'),
            ('a transient unit (systemd-run)', {200: {**tunnel, 'cgroup': '/system.slice/run-u7.service'}},
             {'run-u7.service': (200, me)}, 'hidden process'),
            ('a readable process of the user in it', {200: {**tunnel, 'cgroup': '/system.slice/runner.service'},
                                                      300: {'comm': 'node', 'cmdline': ['node', 'server.js'],
                                                            'cgroup': '/system.slice/runner.service'}},
             {'runner.service': (200, me)}, 'hidden process'),
            ('a readable process of the user with no cgroup known',
             {200: tunnel, 300: {'comm': 'node', 'cmdline': ['node', 'server.js'], 'cgroup': None}}, main,
             'hidden process'),
            ('a user service', {200: {**tunnel, 'cgroup': f'{user}/tunnel.service'}}, main, 'hidden process'),
            # (a name that is installed: only the main cgroup counts, not one a service made below its own)
            ('a sub-cgroup of a service', {200: {**tunnel, 'cgroup': '/system.slice/runner.service/tunnel.service'}},
             {'runner.service': (200, me), 'tunnel.service': (200, me)}, 'hidden process'),
            ('a service of another slice', {200: {**tunnel, 'cgroup': '/machine.slice/tunnel.service'}}, main,
             'hidden process'),
            ('no cgroup known', {200: {**tunnel, 'cgroup': None}}, main, 'hidden process'),
            # what a service starts for the user may be an agent: only its own `ssh` tunnel is excused
            ('a codex alone in cron.service', {200: {**codex, 'cgroup': '/system.slice/cron.service'}},
             {'cron.service': (50, '')}, 'hidden process'),
            ('an ssh cron.service started', {200: {**tunnel, 'cgroup': '/system.slice/cron.service'}},
             {'cron.service': (50, '')}, 'hidden process'),
            ('a codex as the main process of a unit with User=', {200: {**codex, 'cgroup': '/system.slice/agents.service'}},
             {'agents.service': (200, me)}, 'hidden process'),
            ('a vsftpd session', {150: priv, 200: {'comm': 'vsftpd', 'cmdline': ['vsftpd'], 'hidden': True,
                                                   'uid': os.getuid(), 'start': self.now - 2 * DAY, 'parent': 150,
                                                   'cgroup': '/system.slice/vsftpd.service'}},
             {'vsftpd.service': (150, '')}, 'hidden process'),
        )
        with mock.patch.object(self.c.facts, 'SYSTEM_UNIT_DIRS', (units,)):
            for name, processes, services, code in cases:
                with self.subTest(case=name):
                    plan = self.plan(cfg, **self.live(processes, services=services))
                    if code is None:
                        self.assertDeletes(plan, path)
                    else:
                        self.assertKept(plan, path, code)

    @unittest.skipIf(os.geteuid() == 0, 'root reads every process')
    def test_a_root_parent_whose_status_cannot_be_read_is_no_root_parent(self):
        priv = {'comm': 'sshd', 'cmdline': ['sshd: me [priv]'], 'uid': 0, 'start': self.now - 3 * DAY, 'parent': 1}
        sshd = {'comm': 'sshd', 'cmdline': ['sshd: me'], 'hidden': True, 'uid': os.getuid(),
                'start': self.now - 2 * DAY, 'parent': 150}
        for status, forked in ((True, True), (False, False)):
            with self.subTest(status=status):
                root = self.fake_proc({100: {'cwd': '/'}, 150: {**priv, 'status': status}, 200: sshd})
                own = {p.pid: p for p in self.c.facts.read_processes(root, 100).own}
                self.assertIs(own[200].forked_by_root, forked)

    @unittest.skipIf(os.geteuid() == 0, 'root reads every process')
    def test_a_helper_name_excuses_only_what_cannot_be_read(self):
        path = self.session()
        cfg = self.scfg()
        for p in ({'cwd': os.path.join(path, 'scratchpad'), 'cmdline': ['/usr/bin/gpg-agent', '--daemon']},
                  {'cmdline': ['gpg-agent', '--homedir', os.path.join(path, 'scratchpad', 'gnupg'), '--daemon']}):
            with self.subTest(p=p):
                live = self.live({200: {'comm': 'gpg-agent', 'hidden': True, **p}})
                refusal = self.c.rules.session_alive(cfg, self.facts(cfg, **live), path, None)
                self.assertEqual(refusal.code if refusal is not None else None, 'session alive')

    def test_a_credential_name_keeps_it(self):
        path = self.session(files={'scratchpad/notes.md': REPORT, 'scratchpad/app/.env': 'A=1'})
        self.assertKept(self.plan(self.scfg()), path, 'credential name')

    def test_only_unchanged_files_in_a_confirmed_commit_pass_the_name_check(self):
        path = self.session(files={})
        clone = self.clone('w1', into=path)
        self.file(os.path.join(clone, 'secret-scan', 'action.yml'))
        self.file(os.path.join(clone, 'git-credential-helper'))
        oid = self.commit(clone, '.env.example', 'sample')
        self.push(clone)
        cfg = self.scfg()
        self.age(path, 10)
        self.assertKept(self.plan(cfg), path, 'credential name')
        self.github_commits(oid)
        self.assertDeletes(self.plan(cfg), path)
        for name in ('.env', 'new-secret', 'secret-scan/debug.log'):
            with self.subTest(name=name):
                extra = self.file(os.path.join(clone, name))
                self.age(path, 10)
                self.assertKept(self.plan(cfg), path, 'credential name')
                os.unlink(extra)
        self.git(clone, 'update-index', '--assume-unchanged', '.env.example')
        self.file(os.path.join(clone, '.env.example'), 'private')
        self.assertEqual(self.git(clone, 'status', '--porcelain'), '')
        self.age(path, 10)
        self.assertKept(self.plan(cfg), path, 'credential name')

    def test_git_work_that_exists_only_here_is_kept_and_listed(self):
        path = self.session(files={'scratchpad/notes.md': REPORT})
        clone = self.clone('w1', into=os.path.join(path, 'scratchpad'))
        self.age(path, 10)
        self.assertDeletes(self.plan(self.scfg()), path)                   # clean and pushed: may go
        self.file(os.path.join(clone, 'draft.txt'), days=10)
        self.age(path, 10)
        self.assertKept(self.plan(self.scfg()), path, 'git: uncommitted or untracked', 'scratchpad/w1')
        self.commit(clone, 'draft.txt')
        self.age(path, 10)
        self.assertKept(self.plan(self.scfg()), path, 'git: unpushed commits', 'scratchpad/w1')
        code, lines = self.run_cleaner(self.scfg())
        self.assertEqual(code, 0, lines)
        self.assertIn(f'kept {path} (agent-scratch: git: unpushed commits: scratchpad/w1', '\n'.join(lines))
        self.assertTrue(os.path.isdir(clone))

    def test_the_session_comes_back_while_keep_first_copies(self):
        path = self.session()
        cfg = self.scfg()
        copy = self.c.rules.keep_first

        def slow(cfg, item):
            told = copy(cfg, item)
            self.texts = [f'claude --resume {SID}']                       # it comes back during the copy
            return told
        with mock.patch.object(self.c.rules, 'keep_first', slow):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual([line for line in lines if line.startswith('REFUSED')],
                         [f'REFUSED {path} (agent-scratch: session alive: a process names its id (command line or environment))'], lines)
        self.assertTrue(os.path.isfile(os.path.join(path, 'scratchpad', 'notes.md')))
        self.assertEqual(self.kept_copy()[1]['session'], SID, 'the copy stays; the next run uses it again')
        self.assertEqual(self.journal(cfg), [])

    def test_the_session_comes_back_between_plan_and_delete(self):
        path = self.session()
        cfg = self.scfg()
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        self.assertDeletes(plan, path)
        self.texts = [f'claude --resume {SID}']                           # it comes back
        failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertEqual(failed, 0)
        self.assertEqual([line for line in lines if line.startswith('REFUSED')],
                         [f'REFUSED {path} (agent-scratch: session alive: a process names its id (command line or environment))'])
        self.assertTrue(os.path.isfile(os.path.join(path, 'scratchpad', 'notes.md')))
        self.assertFalse(os.path.exists(self.archive), 'nothing is copied for a session that stays')
        self.texts = []
        self.file(os.path.join(path, 'scratchpad', 'later.md'))           # or writes again
        failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertTrue(any(line.startswith(f'REFUSED {path} (agent-scratch: not a candidate') for line in lines), lines)
        self.assertTrue(os.path.isdir(path))


class KeepFirst(Case):
    def test_the_copy_is_verified_before_anything_is_deleted(self):
        path = self.session()
        cfg = self.scfg()
        with mock.patch.object(self.c.rules, '_verified', return_value=False):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any(line.startswith(f'FAILED {path} (agent-scratch: keep first: ') and 'nothing deleted' in line
                            for line in lines), lines)
        self.assertTrue(os.path.isfile(os.path.join(path, 'scratchpad', 'notes.md')))
        self.assertFalse(os.path.exists(os.path.join(self.archive, PROJECT, SID)), 'an unverified copy is never the kept one')
        self.assertEqual(self.journal(cfg), [])
        code, lines = self.run_cleaner(cfg)                                # the next run makes it again
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(path))
        self.assertEqual(self.kept_copy()[1]['session'], SID)

    def test_a_copy_that_cannot_be_written_keeps_the_folder(self):
        path = self.session()
        self.file(self.archive, 'not a folder')
        cfg = self.scfg()
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any(line.startswith(f'FAILED {path} (agent-scratch: keep first: ') for line in lines), lines)
        self.assertTrue(os.path.isdir(path))
        self.assertEqual(self.journal(cfg), [])

    def test_a_copy_made_by_a_run_that_stopped_before_the_delete_is_used_again(self):
        path = self.session()
        cfg = self.scfg()
        item = self.assertDeletes(self.plan(cfg), path)
        self.assertIn('(verified)', self.c.rules.keep_first(cfg, item))   # the run stops here
        folder, manifest = self.kept_copy()
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertTrue(any(line.startswith(f'kept first {path}: 4 files') and f'already in {folder} (verified)' in line
                            for line in lines), lines)
        self.assertEqual(self.kept_copy()[1], manifest)
        self.assertEqual(sorted(os.listdir(os.path.join(self.archive, PROJECT))), [SID])
        self.assertFalse(os.path.lexists(path))

    def test_a_half_written_copy_is_thrown_away_and_made_again(self):
        path = self.session()
        partial = os.path.join(self.archive, PROJECT, f'.{SID}.partial')
        self.file(os.path.join(partial, 'scratchpad', 'notes.md'), 'half')       # the copy stopped half-way
        cfg = self.scfg()
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(partial))
        folder, manifest = self.kept_copy()
        with open(os.path.join(folder, 'scratchpad', 'notes.md')) as f:
            self.assertEqual(f.read(), REPORT)
        self.assertFalse(os.path.lexists(path))

    def test_a_link_at_the_half_written_copy_is_removed_as_a_link(self):
        for kind in ('folder link', 'file link', 'file', 'folder with a link in it'):
            with self.subTest(kind=kind):
                path = self.session()
                target = self.mkdir('elsewhere', kind)
                precious = self.file(os.path.join(target, 'precious.md'), 'mine')
                project = self.mkdir('state', 'kept', PROJECT)
                partial = os.path.join(project, f'.{SID}.partial')
                if kind == 'folder link':
                    os.symlink(target, partial)
                elif kind == 'file link':
                    os.symlink(precious, partial)
                elif kind == 'file':
                    self.file(partial, 'half')
                else:
                    os.symlink(target, self.file(os.path.join(partial, 'scratchpad', 'notes.md'), 'half') + '.link')
                code, lines = self.run_cleaner(self.scfg())
                self.assertEqual(code, 0, lines)
                self.assertFalse(os.path.lexists(partial))
                self.assertEqual(sorted(os.listdir(target)), ['precious.md'], 'what a link leads to stays')
                with open(precious) as f:
                    self.assertEqual(f.read(), 'mine')
                self.assertFalse(os.path.lexists(path))
                self.assertEqual(self.kept_copy()[1]['session'], SID)
                self.c.rules._remove_own(os.path.join(project, SID))           # the next kind starts afresh

    def test_the_archive_folders_are_this_users_real_folders_synced_before_the_delete(self):
        path = self.session()
        synced = []
        real = self.c.rules._sync_folder
        with mock.patch.object(self.c.rules, '_sync_folder', lambda folder: (synced.append(folder), real(folder))):
            code, lines = self.run_cleaner(self.scfg())
        self.assertEqual(code, 0, lines)
        project = os.path.join(self.archive, PROJECT)
        for folder in (os.path.dirname(self.archive), self.archive, project, os.path.join(project, f'.{SID}.partial')):
            self.assertIn(folder, synced)                               # each new folder is in its parent for good
        self.assertEqual(os.stat(self.archive).st_mode & 0o777, 0o700)
        os.rename(project, self.path('state', 'moved'))
        elsewhere = self.mkdir('elsewhere')
        os.symlink(elsewhere, project)                                  # a link in the archive: no copy through it
        path = self.session()
        code, lines = self.run_cleaner(self.scfg())
        self.assertEqual(code, 1, lines)
        self.assertTrue(any(line.startswith(f'FAILED {path} (agent-scratch: keep first: ') and 'a link' in line
                            for line in lines), lines)
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertTrue(os.path.isdir(path))

    def test_a_folder_swapped_for_a_link_after_the_check_is_not_read_through(self):
        path = self.session()
        cfg = self.scfg()
        item = self.assertDeletes(self.plan(cfg), path)
        secret = self.mkdir('elsewhere', 'secret')
        self.file(os.path.join(secret, 'notes.md'), 'not this session\'s')
        os.rename(os.path.join(path, 'scratchpad'), os.path.join(path, 'was'))
        os.symlink(secret, os.path.join(path, 'scratchpad'))                   # between the check and the copy
        with self.assertRaises(self.c.rules.KeepFirstError):
            self.c.rules.keep_first(cfg, item)
        self.assertFalse(os.path.exists(os.path.join(self.archive, PROJECT, SID)))

    def swap_after_the_list(self, change):
        """keep_first, with `change(path)` run after it listed what to copy and before it reads a file: the names
        and sizes it compares are still what the last check saw, so only the reads themselves can refuse."""
        listed = self.c.rules.keep_first_files

        def then_change(cfg, path, look):
            found = listed(cfg, path, look)
            change(path)
            return found
        return mock.patch.object(self.c.rules, 'keep_first_files', then_change)

    def test_the_reads_never_go_through_a_link_and_read_only_what_the_check_saw(self):
        def to_link(path):                       # a folder on the way swapped for a link (to a copy of itself)
            os.rename(os.path.join(path, 'scratchpad'), os.path.join(path, 'was'))
            os.symlink('was', os.path.join(path, 'scratchpad'))

        def new_file(path):                      # a file swapped for a new one of the same size
            notes = os.path.join(path, 'scratchpad', 'notes.md')
            self.file(notes + '.new', REPORT.upper())
            os.rename(notes + '.new', notes)

        def file_link(path):                     # a file swapped for a link to a file the check saw
            notes = os.path.join(path, 'scratchpad', 'notes.md')
            os.rename(notes, notes + '.was')
            os.symlink('notes.md.was', notes)
        for change in (to_link, new_file, file_link):
            with self.subTest(change=change.__name__):
                path = self.session()
                cfg = self.scfg()
                item = self.assertDeletes(self.plan(cfg), path)
                with self.swap_after_the_list(change), self.assertRaises(self.c.rules.KeepFirstError):
                    self.c.rules.keep_first(cfg, item)
                self.assertFalse(os.path.exists(os.path.join(self.archive, PROJECT, SID)))
                self.c.rules._remove_own(path)

    def test_an_output_link_is_followed_only_to_a_file_inside_the_session(self):
        path = self.session(files={'scratchpad/notes.md': REPORT})
        outside = self.file(self.path('elsewhere', 'b1.output'), 'not this session\'s\n')
        os.symlink(outside, self.mkdir('scratch', PROJECT, SID, 'tasks') + '/b1.output')
        self.age(path, 10)
        cfg = self.scfg()
        look = self.c.guard.examine(cfg, self.facts(cfg), path, 'path')
        look.seen.add(os.stat(outside).st_ino)  # even when its inode number is one the check saw (another device)
        found = self.c.rules.keep_first_files(cfg, path, look)
        self.assertEqual([name for name, _, _ in found.keep], ['scratchpad/notes.md'])
        self.assertEqual(found.out, [('tasks/b1.output', outside)])

    def test_keep_first_itself_refuses_a_report_too_large_to_copy(self):
        path = self.session(files={'scratchpad/notes.md': REPORT, 'scratchpad/dump.json': 'x' * (300 * 1024)})
        cfg = self.scfg()
        look = self.c.guard.examine(cfg, self.facts(cfg), path, 'path')
        found = self.c.rules.keep_first_files(cfg, path, look)
        look.keep_first = [(name, size) for name, size, _ in found.keep]   # as if the plan had let it through
        item = self.c.rules.Item('session', path, 'agent-scratch', '', 1, look)
        with self.assertRaisesRegex(self.c.rules.KeepFirstError, 'dump.json: larger than maxFileBytes'):
            self.c.rules.keep_first(cfg, item)
        self.assertFalse(os.path.exists(self.archive))

    def test_a_link_where_an_earlier_copy_is_kept_is_not_used_again(self):
        path = self.session()
        cfg = self.scfg()
        item = self.assertDeletes(self.plan(cfg), path)
        self.c.rules.keep_first(cfg, item)                                 # a good copy...
        moved = self.path('elsewhere', 'copy')
        os.makedirs(os.path.dirname(moved))
        os.rename(os.path.join(self.archive, PROJECT, SID), moved)
        os.symlink(moved, os.path.join(self.archive, PROJECT, SID))     # ...now behind a link in the archive
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        told = [line for line in lines if line.startswith(f'kept first {path}: ')]
        self.assertEqual(len(told), 1, lines)
        self.assertNotIn('already in', told[0])
        self.assertEqual(self.kept_copy(name=SID + '.2')[1]['session'], SID)
        self.assertTrue(os.path.islink(os.path.join(self.archive, PROJECT, SID)))

    def test_a_different_older_copy_stays_and_the_new_one_gets_the_next_name(self):
        self.session()
        old = os.path.join(self.archive, PROJECT, SID)
        self.file(os.path.join(old, 'manifest.json'), json.dumps({'files': [{'path': 'scratchpad/notes.md', 'sha256': '0' * 64}]}))
        code, lines = self.run_cleaner(self.scfg())
        self.assertEqual(code, 0, lines)
        self.assertEqual(sorted(os.listdir(os.path.join(self.archive, PROJECT))), [SID, SID + '.2'])
        self.assertEqual(self.kept_copy(name=SID + '.2')[1]['session'], SID)
        with open(os.path.join(old, 'manifest.json')) as f:
            self.assertIn('0' * 64, f.read())

    def test_the_archive_may_not_be_in_a_folder_the_cleaner_deletes_from(self):
        for archive in (os.path.join(self.scratch, 'kept'), self.path('home'), '/'):
            with self.subTest(archive=archive), self.assertRaises(machine_file.MachineFileError):
                self.scfg({'archive': archive})


@unittest.skipIf(os.geteuid() == 0, 'root reads every process')
class HiddenDays(Case):
    """#3330: a folder that only a hidden process keeps waits for a later run. That is no failure, until the same
    folder has waited on three daily runs in a row."""

    def setUp(self):
        super().setUp()
        self.old = self.session()
        self.config = self.cfg(
            agentScratch={'enabled': True, 'root': self.scratch, 'keepFirst': {'archive': self.archive}},
            daily={'mode': 'run', 'outDir': self.path('state', 'daily')})
        self.counts = self.path('state', 'daily', 'hidden-process.json')

    def hidden(self, again=None):
        return self.live({200: {'comm': 'apport', 'hidden': True, 'parent': 1, 'start': self.now - DAY}}, again)

    def day(self, n, cfg=None, **over):
        """(exit code, lines, status file) of the daily run of day `n`."""
        self.settle()
        lines = []
        code = self.c.daily.daily(cfg or self.config, lines.append, now=lambda: self.now + n * DAY,
                                  facts=lambda cfg: self.facts(cfg, **{'now': self.now + n * DAY, **over}),
                                  report=lambda cfg, say, out=None: 0)
        return code, lines, self.c.daily.read_status(self.config)

    def test_hidden_once_then_gone_is_deleted_in_the_same_run(self):
        code, lines, _ = self.day(0, **self.hidden(again={}))
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(self.old))
        self.assertFalse(os.path.lexists(self.counts))

    def test_hidden_for_the_whole_run_is_kept_and_shown_and_no_failure(self):
        code, lines, status = self.day(0, **self.hidden())
        self.assertEqual((code, status['exit'], status['unread']), (0, 0, []), lines)
        self.assertTrue(os.path.isdir(self.old))
        self.assertIn('left for a later run: 1 path', status['summary'])
        self.assertTrue(any(self.old in line and 'process 200 (apport)' in line for line in lines), lines)

    def test_hidden_on_three_daily_runs_in_a_row_fails(self):
        self.assertEqual([self.day(n, **self.hidden())[0] for n in (0, 0, 1, 1)], [0, 0, 0, 0])     # days, not runs
        code, lines, status = self.day(2, **self.hidden())
        self.assertEqual((code, status['exit']), (1, 1), lines)
        self.assertTrue(any(self.old in line and 'daily run 3 in a row' in line for line in status['unread']), status)
        self.assertEqual(self.day(3, **self.hidden())[0], 1)                # it goes on failing
        self.assertTrue(os.path.isdir(self.old))                            # and never deletes

    def test_a_run_that_sees_no_hidden_process_starts_the_count_again(self):
        self.assertEqual([self.day(n, **self.hidden())[0] for n in (0, 1)], [0, 0])
        self.texts = [f'claude --resume {SID}']                             # kept, for another reason
        self.assertEqual(self.day(2)[0], 0)
        self.texts = []
        self.assertEqual([self.day(n, **self.hidden())[0] for n in (3, 4, 5)], [0, 0, 1])

    def test_a_plan_by_hand_counts_nothing(self):
        self.assertEqual(self.run_cleaner(self.config, really=False, **self.hidden())[0], 0)
        self.assertFalse(os.path.lexists(self.counts))

    def test_the_temp_batch_keeps_the_count_of_a_folder_it_did_not_look_at(self):
        self.assertEqual([self.day(n, **self.hidden())[0] for n in (0, 1)], [0, 0])
        def batch(**over):
            self.settle()
            return self.c.engine.execute(self.config, self.facts(self.config, **over), True, say=lambda line: None,
                                         budget=self.c.engine.Budget(300), temp_only=True)
        with mock.patch.object(self.c.rules, 'plan_scratch', lambda *args, **kw: None):
            self.assertEqual(batch(), 0)
        self.assertEqual(self.day(2, **self.hidden())[0], 1)

    def test_a_broken_or_older_count_file_starts_again_and_one_that_cannot_be_written_fails(self):
        self.mkdir('state', 'daily')
        entry = {self.old: {'days': 9, 'last': '2020-01-01'}}
        for text in ('', '{', '[]', json.dumps({'paths': entry}), json.dumps({'version': 1, 'paths': [1]}),
                     json.dumps({'version': 1, 'paths': {self.old: 9}}),
                     json.dumps({'version': 1, 'paths': {self.old: {'days': 'x'}}})):
            with self.subTest(text=text):
                self.file(self.counts, text)
                self.assertEqual(self.day(0, **self.hidden())[0], 0)
                with open(self.counts) as f:
                    self.assertEqual(json.load(f)['paths'][self.old]['days'], 1)
        write = self.c.daily.write_json

        def full(folder, name, data):
            if name == 'hidden-process.json':
                raise OSError(28, 'No space left on device')
            write(folder, name, data)
        with mock.patch.object(self.c.daily, 'write_json', full):
            self.assertEqual(self.day(1, **self.hidden())[0], 1)

    def test_a_real_read_or_delete_error_still_fails(self):
        code, lines, status = self.day(0, processes=self.boom())
        self.assertEqual(code, 1, lines)
        self.assertTrue(any('could not read' in line for line in status['unread']), status)

        def fails(item):
            raise OSError(5, 'Input/output error')
        with mock.patch.object(self.c.rules, 'delete', fails):
            self.assertEqual(self.day(0)[0], 1)

    def test_a_half_deleted_folder_waits_too(self):
        HalfDone.stop_half_way(self, self.config, self.old)
        code, lines, _ = self.day(0, **self.hidden())
        self.assertEqual(code, 0, lines)
        self.assertEqual([e['path'] for e in self.journal(self.config)], [self.old])
        self.assertEqual(self.day(1)[0], 0)                                 # the process is gone: finished
        self.assertFalse(os.path.lexists(self.old))


class HalfDone(Case):
    def stop_half_way(self, cfg, path):
        """A run whose delete stops after one file: the journal names the folder."""
        def half(item):
            os.unlink(os.path.join(item.path, 'scratchpad', 'shot.png'))
            raise OSError(5, 'Input/output error')
        with mock.patch.object(self.c.rules, 'delete', half):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any('(half deleted: see the next plan)' in line for line in lines), lines)
        self.assertEqual([e['path'] for e in self.journal(cfg)], [path])

    def test_a_half_deleted_session_is_finished_by_the_next_run(self):
        path = self.session()
        cfg = self.scfg()
        self.stop_half_way(cfg, path)
        code, lines = self.run_cleaner(cfg, really=False)
        self.assertEqual(code, 0, lines)
        self.assertTrue(any(line.startswith(f'would delete {path} (') and 'finishing the delete an earlier run began'
                            in line for line in lines), lines)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(path))
        self.assertTrue(any('already in' in line for line in lines if line.startswith('kept first')), lines)
        self.assertEqual(self.journal(cfg), [])

    def test_a_half_deleted_session_that_changed_since_is_kept(self):
        path = self.session()
        cfg = self.scfg()
        self.stop_half_way(cfg, path)
        self.file(os.path.join(path, 'scratchpad', 'after.md'), days=-0.01)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any(line.startswith(f'kept {path} (agent-scratch: half deleted: ') and
                            'changed since the delete began' in line for line in lines), lines)
        self.assertTrue(os.path.isdir(path))
        self.assertEqual([e['path'] for e in self.journal(cfg)], [path])

    def test_a_half_deleted_session_that_came_back_is_kept(self):
        path = self.session()
        cfg = self.scfg()
        self.stop_half_way(cfg, path)
        self.texts = [f'claude --resume {SID}']
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any(line.startswith(f'kept {path} (agent-scratch: half deleted: ') and 'session alive' in line
                            for line in lines), lines)
        self.assertTrue(os.path.isdir(path))

    def test_a_file_made_after_the_last_check_stops_the_delete_even_with_a_reused_inode(self):
        path = self.session()
        cfg = self.scfg()
        alive = self.c.rules.session_alive
        made = []

        def resumed(cfg, facts, where, look):
            refusal = alive(cfg, facts, where, look)
            if look is not None and look.checked is not None:      # the last check, right before the delete
                new = self.file(os.path.join(where, 'tasks', 'new.output'), 'resumed\n')
                look.seen.add(os.lstat(new).st_ino)                # ext4 can give it a just-freed number
                made.append(new)
            return refusal
        with mock.patch.object(self.c.rules, 'session_alive', resumed):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any(line.startswith(f'FAILED {path} ') and 'changed after the last check' in line
                            for line in lines), lines)
        self.assertTrue(made and os.path.isfile(made[0]), 'the new file stays')
        self.assertEqual([e['path'] for e in self.journal(cfg)], [path])

    def test_hard_links_do_not_stop_the_delete(self):
        path = self.session(files={'scratchpad/notes.md': REPORT, 'scratchpad/a.bin': 'shared'})
        os.link(os.path.join(path, 'scratchpad', 'a.bin'), os.path.join(path, 'scratchpad', 'b.bin'))
        self.age(path, 10)
        cfg = self.scfg()
        look = self.c.guard.examine(cfg, self.facts(cfg), path, 'path')
        self.assertIsNone(look.refusal)
        time.sleep(0.02)                                                    # past the clock's tick
        look.checked = self.c.rules.clock()
        time.sleep(0.02)                                                    # the first unlink changes the other's ctime
        self.c.rules.remove_tree(path, look)
        self.assertFalse(os.path.lexists(path))

    def test_with_the_rule_off_a_half_deleted_session_stays_half_deleted(self):
        path = self.session()
        self.stop_half_way(self.scfg(), path)
        cfg = self.cfg(agentScratch={'root': self.scratch})
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any(line.startswith(f'kept {path} (agent-scratch: half deleted: since ') for line in lines), lines)
        self.assertTrue(os.path.isdir(path))


class Machine(Case):
    def test_an_old_machine_file_without_the_keys_leaves_the_rule_off(self):
        self.session()
        cfg = self.cfg()
        self.assertFalse(cfg.scratch_enabled)
        read = AssertionError('the scratch root was read')
        with mock.patch.object(self.c.rules, '_entries', side_effect=read):
            plan = self.plan(cfg)
        self.assertEqual((plan.items, plan.kept), ([], []))
        self.assertEqual(self.cfg(agentScratch={}).scratch_enabled, False)
        self.assertTrue(os.path.isdir(self.path('scratch', PROJECT, SID)))

    def test_an_empty_or_missing_root_is_nothing_to_do(self):
        cfg = self.scfg()
        self.assertEqual(self.run_cleaner(cfg), (0, ['total: deleted 0 (0 B), kept 0, failed 0']))
        os.rmdir(self.scratch)
        self.assertEqual(self.run_cleaner(cfg), (0, ['total: deleted 0 (0 B), kept 0, failed 0']))
        self.mkdir('scratch', PROJECT)
        self.assertEqual(self.run_cleaner(cfg)[0], 0)

    def test_the_root_and_the_keys_are_checked(self):
        cfg = self.cfg(agentScratch={'enabled': True, 'root': self.path('u{uid}'), 'keepFirst': {'archive': self.archive}})
        self.assertEqual(cfg.scratch_root, self.path(f'u{os.getuid()}'))
        self.assertEqual(self.cfg().scratch_root, f'/tmp/claude-{os.getuid()}')
        self.assertEqual(self.cfg().keep_archive, self.path('home', '.local', 'state', 'fork-cleaner', 'kept'))
        linked = self.path('linked-scratch')
        os.symlink(self.scratch, linked)
        for bad in ({'root': self.path('x{user}')}, {'root': self.path('home', '..')}, {'root': '/'}, {'days': 2},
                    {'root': '/tmp'}, {'root': '/tmp/'}, {'root': '/var/tmp'}, {'root': '/dev/shm'}, {'root': self.home},
                    {'root': linked}, {'root': self.file(self.path('a-file'))}, {'transcripts': []},
                    {'transcripts': ['relative/*']}, {'keepFirst': {'patterns': []}}, {'keepFirst': {'outputs': []}},
                    {'keepFirst': {'patterns': ['../x.md']}}, {'keepFirst': {'patterns': ['/abs/*.md']}},
                    {'keepFirst': {'patterns': ['a//b']}}, {'keepFirst': {'maxFileBytes': 1000}},
                    {'keepFirst': {'maxSessionBytes': -1}}, {'enabled': 'yes'}, {'keepFirst': {'other': 1}}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.cfg(agentScratch={'enabled': True, 'root': self.scratch, **bad})

    @unittest.skipIf(os.geteuid() == 0, 'root owns the system folders')
    def test_the_root_is_one_users_own_folder(self):
        for other in ('/usr', '/var/log'):
            with self.subTest(other=other), self.assertRaises(machine_file.MachineFileError):
                self.cfg(agentScratch={'enabled': True, 'root': other, 'keepFirst': {'archive': self.archive}})
        self.assertEqual(self.scfg().scratch_root, self.scratch)
        self.cfg(agentScratch={'enabled': True, 'root': self.path('not-yet'), 'keepFirst': {'archive': self.archive}})
        with mock.patch('tempfile.gettempdir', return_value=self.tmp):       # $TMPDIR: this user's, still shared
            with self.assertRaises(machine_file.MachineFileError):
                self.cfg(agentScratch={'enabled': True, 'root': self.tmp, 'keepFirst': {'archive': self.archive}})
            # The same folder reached through a link in the path: lstat sees a real folder of this user, only the
            # real path shows it is the shared one.
            os.symlink(os.path.dirname(self.tmp), self.path('up'))
            through = self.path('up', os.path.basename(self.tmp))
            with self.assertRaises(machine_file.MachineFileError):
                self.cfg(agentScratch={'enabled': True, 'root': through, 'keepFirst': {'archive': self.archive}})
        runtime = self.mkdir('runtime')                                    # the user's runtime folder: shared too
        for env, root in (({'XDG_RUNTIME_DIR': runtime}, runtime), ({}, f'/run/user/{os.getuid()}')):
            with self.subTest(root=root), mock.patch.dict(os.environ, env):
                if not env:
                    os.environ.pop('XDG_RUNTIME_DIR', None)
                with self.assertRaises(machine_file.MachineFileError):
                    self.cfg(agentScratch={'enabled': True, 'root': root, 'keepFirst': {'archive': self.archive}})

    def test_the_root_never_overlaps_a_transcript_folder(self):
        logs = self.mkdir('logs', 'cfg', 'projects')
        self.mkdir('logs', 'cfg', 'projects', PROJECT)
        os.symlink(self.path('logs', 'cfg'), self.path('linked-cfg'))
        globs = [self.path('logs', '*', 'projects', '*')]
        for root in (logs,                                                 # the transcripts' own folder
                     self.path('logs', 'cfg', 'projects', PROJECT),        # one the pattern matches
                     self.path('logs', 'cfg', 'projects', PROJECT, 'deeper'),    # inside one
                     self.path('logs', 'cfg'),                             # holds one
                     self.path('linked-cfg', 'projects')):                 # the same, through a link
            with self.subTest(root=root), self.assertRaises(machine_file.MachineFileError):
                self.cfg(agentScratch={'enabled': True, 'root': root, 'transcripts': globs,
                                       'keepFirst': {'archive': self.archive}})
        with self.assertRaises(machine_file.MachineFileError):            # no folder matches yet: by the real path
            self.cfg(agentScratch={'enabled': True, 'root': self.path('linked-cfg', 'projects'),
                                   'transcripts': [self.path('logs', '*', 'projects', 'none-*')],
                                   'keepFirst': {'archive': self.archive}})
        os.symlink(logs, self.path('scratch-link-target'))                # a pattern that leads through a link
        with self.assertRaises(machine_file.MachineFileError):
            self.cfg(agentScratch={'enabled': True, 'root': logs, 'transcripts': [self.path('scratch-link-*', '*')],
                                   'keepFirst': {'archive': self.archive}})
        self.assertEqual(self.cfg(agentScratch={'enabled': True, 'root': self.scratch, 'transcripts': globs,
                                                'keepFirst': {'archive': self.archive}}).scratch_root, self.scratch)

    def test_the_compare_reads_the_rule_name(self):
        lines = [f'would delete /s/{SID} (1.0 KB, agent-scratch: session gone)',
                 f'kept /s/{OTHER} (agent-scratch: session alive: a process names its id)']
        would, kept = self.c.compare.read_plan(lines)
        self.assertEqual(would, {f'/s/{SID}': ('agent-scratch', 'session gone')})
        self.assertEqual(list(kept), [f'/s/{OTHER}'])


ANCESTOR = 'test_a_hidden_process_is_judged_by_its_nearest_readable_ancestor'
AGAIN = 'test_a_hidden_process_is_read_again_after_one_pause'
SERVICE = 'test_a_hidden_process_of_a_system_service_is_the_services'
MERGE = 'test_the_second_look_keeps_what_the_first_saw'
MUTATIONS = {
    'session alive': ('rules', 'if processes.names(sid):', 'if False:', Refusals, 'test_a_live_session_is_kept_by_its_command_line'),
    'session alive: whole words': ('facts', 'return word in self.words', 'return any(word in w for w in self.words)',
                                   Refusals, 'test_a_live_session_is_kept_by_its_command_line'),
    'session alive: environment': ('facts', "found = WORD.findall(f.read().decode('utf-8', 'surrogateescape'))",
                                   'found = []', Refusals, 'test_a_live_session_is_kept_by_a_child_process_environment'),
    'session alive: a handle or the folder in it, asked again': ('rules', '    if processes.uses(path):\n        return Refusal(',
                                                                 '    if False:\n        return Refusal(',
                                                                 Refusals, 'test_a_process_with_a_handle_or_its_folder_in_it_keeps_it'),
    'session alive: after /clear': ('rules', 'if p.start is None or p.start <= newest:', 'if False:',
                                    Refusals, 'test_a_session_cleared_into_a_new_id_is_kept_by_its_process'),
    'session alive: after /clear, only before this one changed': ('rules', 'if p.start is None or p.start <= newest:',
                                                                  'if True:', Refusals,
                                                                  'test_a_session_cleared_into_a_new_id_is_kept_by_its_process'),
    'session alive: after /clear, not a session it names': ('rules', 'if other == sid or (SESSION_NAME.match(other) and other in p.words):',
                                                            'if other == sid:', Refusals,
                                                            'test_a_session_cleared_into_a_new_id_is_kept_by_its_process'),
    'session alive: a process\'s own open files': ('facts', '            paths.add(target)           # an open file\n            one.paths.add(target)',
                                                  '            paths.add(target)           # an open file', Refusals,
                                                  'test_a_session_cleared_into_a_new_id_is_kept_by_its_process'),
    'session alive: when a process started': ('facts', 'one.start, one.parent = _stat(base, self.boot)',
                                              'one.start, one.parent = None, _stat(base, self.boot)[1]',
                                              Refusals, 'test_a_session_cleared_into_a_new_id_is_kept_by_its_process'),
    'could not read: a hidden process of the user': ('rules', "    if unread:\n        return Refusal(HIDDEN",
                                                     "    if False:\n        return Refusal(HIDDEN",
                                                     Refusals, 'test_a_process_of_the_user_that_cannot_be_read_keeps_it'),
    'could not read: helpers that hide on purpose': ('rules', 'p.hidden and p.name not in HIDDEN_OK', 'p.hidden',
                                                     Refusals, 'test_a_process_of_the_user_that_cannot_be_read_keeps_it'),
    'could not read: open files hidden': ('facts', 'fds = []\n            one.hidden = one.hidden or (mine and ex.errno in (errno.EACCES, errno.EPERM))',
                                          'fds = []', Refusals, 'test_a_process_of_the_user_that_cannot_be_read_keeps_it'),
    'could not read: a hidden process is its readable ancestor\'s': ('rules', 'and _judged_by(p, processes.own) is None]', ']',
                                                                    Refusals, 'test_a_hidden_process_is_judged_by_its_nearest_readable_ancestor'),
    'hidden process: no failure': ('engine', '(unread if days >= HIDDEN_DAYS else later)', '(unread if days else later)', HiddenDays,
                                   'test_hidden_for_the_whole_run_is_kept_and_shown_and_no_failure'),
    'hidden process: a failure on the third day': ('engine', '(unread if days >= HIDDEN_DAYS else later)', '(later)', HiddenDays,
                                                   'test_hidden_on_three_daily_runs_in_a_row_fails'),
    'hidden process: days are counted, not runs': ('engine', "+ (entry.get('last') != day)", '+ 1', HiddenDays,
                                                   'test_hidden_on_three_daily_runs_in_a_row_fails'),
    'hidden process: a look without one starts again': ('engine', 'if not looked_at(path)}', '}', HiddenDays,
                                                        'test_a_run_that_sees_no_hidden_process_starts_the_count_again'),
    'hidden process: a folder not looked at keeps its count': ('engine', 'if not looked_at(path)}', 'if False}', HiddenDays,
                                                               'test_the_temp_batch_keeps_the_count_of_a_folder_it_did_not_look_at'),
    'second look': ('rules', "refusal.code == HIDDEN and processes.look_again():",
                    "refusal.code == HIDDEN and False:", Refusals, AGAIN),
    'second look: once for all': ('facts', '        again, self.again = self.again, None\n',
                                  '        again = self.again\n', Refusals, AGAIN),
    'second look: a process that started in the pause': ('facts', '            reading.read(pid)\n        merged',
                                                          '            reading.read(pid) if int(pid) in first else None\n        merged',
                                                          Refusals, AGAIN),
    'second look: every process read again': ('facts', '            reading.read(pid)\n        merged',
                                               '            reading.read(pid) if int(pid) not in first or first[int(pid)].hidden else None\n        merged',
                                               Refusals, AGAIN),
    'second look: the locks of both looks': ('facts', 'lock_lines + locks_now', 'lock_lines', Refusals, MERGE),
    'second look: the sockets of both looks': ('facts', 'socket_lines + sockets_now', 'socket_lines', Refusals, MERGE),
    'second look: the first look\'s own paths': ('facts', '                one.paths |= before.paths\n', '', Refusals, MERGE),
    'second look: a readable one that ended stays': ('facts', 'merged += [one for one in first.values() if not one.hidden]',
                                                     'pass', Refusals, MERGE),
    'second look: the list shows the cleaner': ('facts', '        if str(me) not in now:\n', '        if False:\n',
                                                Refusals, AGAIN),
    'second look: an ended one blocks nothing': ('facts', 'merged += [one for one in first.values() if not one.hidden]',
                                                 'merged += list(first.values())', Refusals, AGAIN),
    'system service': ('rules', 'and p.system_service is None\n', '\n', Refusals, SERVICE),
    'system service: installed by root': ('facts', 'or one.cgroup in readable or not _installed_unit(unit):',
                                          'or one.cgroup in readable:', Refusals, SERVICE),
    'system service: no readable process of the user in it': ('facts', 'if unit is None or one.cgroup in readable or',
                                                              'if unit is None or', Refusals, SERVICE),
    'system service: a readable cgroup unknown voids it': ('facts', '    if None in readable:\n        return\n', '',
                                                           Refusals, SERVICE),
    'system service: tunnel programs only': ('facts', 'if one.hidden and one.name in SERVICE_TUNNELS else None',
                                             'if one.hidden else None', Refusals, SERVICE),
    'system service: the main process': ('facts', 'if main == one.pid and user in me:', 'if user in me:', Refusals,
                                         SERVICE),
    'system service: User= this user': ('facts', 'if main == one.pid and user in me:', 'if main == one.pid:', Refusals,
                                        SERVICE),
    'system service: the system manager must tell': ('facts', '        except Unreadable:\n            continue\n        if main',
                                                      '        except Unreadable:\n            main, user = one.pid, next(iter(me))\n        if main',
                                                      Refusals, SERVICE),
    'system service: only the system slice': ('facts', "parts[1] != 'system.slice'", 'False', Refusals, SERVICE),
    'system service: its main cgroup only': ('facts', "if any(not part.endswith('.slice') for part in parts[2:-1]):",
                                             'if False:', Refusals, SERVICE),
    'system service: a template unit': ('facts', "([name.split('@', 1)[0] + '@.service'] if '@' in name else [])", '[]',
                                        Refusals, SERVICE),
    'root helper': ('rules', 'and not _root_helper(p) and', 'and', Refusals, ANCESTOR),
    'root helper, only known daemons': ('rules', 'p.forked_by_root and p.name in ROOT_HELPERS', 'p.forked_by_root',
        Refusals, ANCESTOR),
    'root helper, by its parent\'s name': ('facts', 'return (name == one.name and started', 'return (started',
        Refusals, ANCESTOR),
    'root helper, started after its parent': ('facts', 'started is not None and started <= one.start\n', 'True\n',
        Refusals, ANCESTOR),
    'root helper, a parent root in full': ('facts', "_status(base).get('Uid') == ['0'] * 4",
        "_status(base).get('Uid', [''])[1] == '0'", Refusals, ANCESTOR),
    'root helper, a root parent': ('facts', "and _status(base).get('Uid') == ['0'] * 4)", ')', Refusals, ANCESTOR),
    'root helper, all its user ids': ('facts', "mine.get('Uid') != [str(os.getuid())] * 4",
        "mine.get('Uid', [''])[1] != str(os.getuid())", Refusals, ANCESTOR),
    'root helper, its group ids': ('facts', "or mine.get('Gid') != [str(os.getgid())] * 4", '', Refusals, ANCESTOR),
    'root helper, no capability': ('facts', '\n            or not _no_caps(mine)):', '):', Refusals, ANCESTOR),
    'root helper, a parent status unread': ('facts', '    except OSError:\n        return {}',
        "    except OSError:\n        return {'Uid': ['0'] * 4}", Refusals,
        'test_a_root_parent_whose_status_cannot_be_read_is_no_root_parent'),
    'could not read: the parent from stat': ('facts', 'one.start, one.parent = _stat(base, self.boot)',
                                             'one.start, one.parent = _stat(base, self.boot)[0], None',
                                             Refusals, 'test_a_hidden_process_is_judged_by_its_nearest_readable_ancestor'),
    'could not read: the walk goes past a hidden parent': ('rules', '        pid = q.parent\n    return None', '        return None\n    return None',
                                                           Refusals, 'test_a_hidden_process_is_judged_by_its_nearest_readable_ancestor'),
    'could not read: the walk stops at the service manager': ('rules', 'if q is None or q.name == USER_MANAGER:', 'if q is None:',
                                                              Refusals, 'test_a_hidden_process_is_judged_by_its_nearest_readable_ancestor'),
    'session alive: the working folder': ('facts', 'paths.add(target)           # its folder, root or program',
                                          "paths.add(target) if name == 'exe' else None",
                                          Refusals, 'test_a_process_with_a_handle_or_its_folder_in_it_keeps_it'),
    'session alive: a helper\'s readable parts': ('facts', 'paths.add(target)           # its folder, root or program',
                                                  "paths.add(target) if name == 'exe' else None",
                                                  Refusals, 'test_a_helper_name_excuses_only_what_cannot_be_read'),
    'session alive: asked again after keep first': ('engine', 'refusal = rules.session_alive(cfg, facts, item.path, item.look)',
                                                    'refusal = None', Refusals, 'test_the_session_comes_back_while_keep_first_copies'),
    'transcripts: a folder that is not there is no answer': ('facts', "raise Unreadable(f'no folder matches {pattern}')", 'pass',
                                                             Refusals, 'test_the_transcript_folders_come_from_the_machine_file'),
    'lock file: in the session folder': ('rules', "        look.refusal = Refusal('lock file', some(locks))\n", '',
                                         Refusals, 'test_a_lock_file_keeps_it'),
    'transcript': ('rules', 'if said is not None and facts.now - said < days * DAY:', 'if False:',
                   Refusals, 'test_a_recent_transcript_keeps_it'),
    'days unchanged': ('rules', "        if age < days * DAY:\n            return None\n        why = f'session gone",
                       "        if False:\n            return None\n        why = f'session gone", Refusals, 'test_a_recent_change_keeps_it'),
    'too much to keep first': ('rules', 'if total > cfg.keep_max_session:', 'if False:',
                               Rule, 'test_too_much_to_keep_first_keeps_the_session_whole'),
    'report too large: the plan keeps it': ('rules', "    if found.held:\n        look.refusal", "    if False:\n        look.refusal",
                                            Rule, 'test_a_report_too_large_to_keep_keeps_the_session'),
    'task outputs are kept first': ('rules', '((False, cfg.keep_patterns), (True, cfg.keep_outputs))', '((False, cfg.keep_patterns),)',
                                    Rule, 'test_task_outputs_are_kept_first_and_a_larger_one_is_named'),
    'a larger output is named, not held': ('rules', '                elif outputs:\n', '                elif False:\n',
                                           Rule, 'test_task_outputs_are_kept_first_and_a_larger_one_is_named'),
    'an output link resolved inside': ('rules', '                    source, st = resolved', '                    continue',
                                       Rule, 'test_task_outputs_are_kept_first_and_a_larger_one_is_named'),
    'keep first cannot be turned off': ('config', "    if not value:\n        return 'must name at least one pattern (keep first",
                                        "    if False:\n        return 'must name at least one pattern (keep first",
                                        Rule, 'test_patterns_from_the_machine_file_pick_what_is_kept_first'),
    'keep first before the delete': ('engine', 'kept = rules.keep_first(cfg, item)', 'kept = None',
                                     Rule, 'test_a_gone_idle_session_is_deleted_after_its_reports_are_kept'),
    'a failed keep first stops the delete': ('engine', "out(f'FAILED {item.label} ({item.rule}: keep first: {ex}): nothing deleted')\n                continue",
                                             "kept = None", KeepFirst, 'test_the_copy_is_verified_before_anything_is_deleted'),
    'verify the copy before it is the kept one': ('rules', 'if not _verified(partial, wanted, named):', 'if False:',
                                                  KeepFirst, 'test_the_copy_is_verified_before_anything_is_deleted'),
    'a verified copy is used again': ('rules', 'if _verified(version, wanted, named):', 'if False:',
                                      KeepFirst, 'test_a_copy_made_by_a_run_that_stopped_before_the_delete_is_used_again'),
    'a half-written copy: a link is not followed': ('rules', 'st = os.lstat(partial)', 'st = os.stat(partial)',
                                                    KeepFirst, 'test_a_link_at_the_half_written_copy_is_removed_as_a_link'),
    'keep first: folders entered never through a link': ('rules', 'for part in parts[:-1]:\n            new = os.open(part, DIR_FLAGS, dir_fd=fd)',
                                                         'for part in parts[:-1]:\n            new = os.open(part, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)',
                                                         KeepFirst, 'test_the_reads_never_go_through_a_link_and_read_only_what_the_check_saw'),
    'keep first: each file read is the one the check saw': ('rules', 'if not stat.S_ISREG(st.st_mode) or st.st_ino not in look.seen:\n        os.close(out)',
                                                            'if not stat.S_ISREG(st.st_mode):\n        os.close(out)',
                                                            KeepFirst, 'test_the_reads_never_go_through_a_link_and_read_only_what_the_check_saw'),
    'keep first: a file opened never through a link': ('rules', '        out = os.open(parts[-1], NO_FOLLOW, dir_fd=fd)',
                                                       '        out = os.open(parts[-1], os.O_RDONLY, dir_fd=fd)',
                                                       KeepFirst, 'test_the_reads_never_go_through_a_link_and_read_only_what_the_check_saw'),
    'an output link stays inside the session': ("rules", "    if not target.startswith(path + '/'):\n        return None",
                                                "    if False:\n        return None",
                                                KeepFirst, 'test_an_output_link_is_followed_only_to_a_file_inside_the_session'),
    'report too large: keep first refuses it itself': ('rules', "    if found.held:\n        raise KeepFirstError", "    if False:\n        raise KeepFirstError",
                                                       KeepFirst, 'test_keep_first_itself_refuses_a_report_too_large_to_copy'),
    'a reused copy is a real folder': ('rules', '        if not stat.S_ISDIR(os.lstat(folder).st_mode):\n            return False',
                                       '        if False:\n            return False',
                                       KeepFirst, 'test_a_link_where_an_earlier_copy_is_kept_is_not_used_again'),
    'keep first: what the last check saw': ('rules', "        raise KeepFirstError('what is worth keeping is not what the last check saw", "        pass  # ('",
                                            KeepFirst, 'test_a_folder_swapped_for_a_link_after_the_check_is_not_read_through'),
    'archive: new folders synced into their parents': ('rules', '        _sync_folder(os.path.dirname(folder))\n', '',
                                                       KeepFirst, 'test_the_archive_folders_are_this_users_real_folders_synced_before_the_delete'),
    'archive: no copy through a link': ('rules', "        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():\n            raise KeepFirstError(f'{here}",
                                        "        if False:\n            raise KeepFirstError(f'{here}",
                                        KeepFirst, 'test_the_archive_folders_are_this_users_real_folders_synced_before_the_delete'),
    'changed since the delete began': ('rules', 'if look.newest_file > started:', 'if False:',
                                       HalfDone, 'test_a_half_deleted_session_that_changed_since_is_kept'),
    'a file changed after the last check stops the delete': ('rules', '            if (look.checked is not None and st.st_ctime >= look.checked and  # made since',
                                                             '            if (False and  # made since',
                                                             HalfDone, 'test_a_file_made_after_the_last_check_stops_the_delete_even_with_a_reused_inode'),
    'the last check sets when it began': ('engine', 'item.look.checked = rules.clock()', 'pass',
                                          HalfDone, 'test_a_file_made_after_the_last_check_stops_the_delete_even_with_a_reused_inode'),
    'hard links do not stop the delete': ('rules', '(st.st_nlink == 1 and st.st_ino not in look.linked)', 'True',
                                          HalfDone, 'test_hard_links_do_not_stop_the_delete'),
    'finish a half delete': ('engine', 'if isinstance(again, rules.Item):', 'if False:',
                             HalfDone, 'test_a_half_deleted_session_is_finished_by_the_next_run'),
    'one journal line per delete': ('engine', 'if journaled and not prior:\n            journal.append(entry)',
                                    'if journaled:\n            journal.append(entry)',
                                    HalfDone, 'test_a_half_deleted_session_is_finished_by_the_next_run'),
    'report: the keep-first line is the cleaner\'s own': ('report', "'kept first ', ", '',
                                                         Rule, 'test_a_gone_idle_session_is_deleted_after_its_reports_are_kept'),
    'off unless the machine file turns it on': ('config', "'enabled': (bool, False, None),\n    'root': (str, '/tmp/claude-{uid}'",
                                                 "'enabled': (bool, True, None),\n    'root': (str, '/tmp/claude-{uid}'",
                                                 Machine, 'test_an_old_machine_file_without_the_keys_leaves_the_rule_off'),
    'root: not a shared temp folder': ('config', 'if root in shared or os.path.realpath(root) in shared:', 'if False:',
                                       Machine, 'test_the_root_is_one_users_own_folder'),
    'root: a real folder': ('config', "        if not stat.S_ISDIR(st.st_mode):\n            raise machine_file.MachineFileError(f'{where}: {text} is a link",
                            "        if False:\n            raise machine_file.MachineFileError(f'{where}: {text} is a link",
                            Machine, 'test_the_root_and_the_keys_are_checked'),
    'root: not the user\'s runtime folder': ('config', "SHARED_TEMP + runtime + (tempfile.gettempdir(),)",
                                              "SHARED_TEMP[:-1] + (tempfile.gettempdir(),)", Machine, 'test_the_root_is_one_users_own_folder'),
    'root: not a transcript folder': ('config', "            if held is not None:\n                raise machine_file.MachineFileError(f'{where}.agentScratch.root",
                                      "            if False:\n                raise machine_file.MachineFileError(f'{where}.agentScratch.root",
                                      Machine, 'test_the_root_never_overlaps_a_transcript_folder'),
    'root: a transcript folder by its real path': ('config', '        for path in (root, real):', '        for path in (root,):',
                                                   Machine, 'test_the_root_never_overlaps_a_transcript_folder'),
    'root: a transcript folder a pattern leads to': ('config', '            if os.path.isdir(folder) and (_holds(real, folder) or _holds(folder, real)):',
                                                     '            if False:', Machine, 'test_the_root_never_overlaps_a_transcript_folder'),
    'root: this user\'s own': ('config', 'if st.st_uid != os.getuid():', 'if False:', Machine, 'test_the_root_is_one_users_own_folder'),
    'the archive not where the cleaner deletes': ('config', "if self.scratch_enabled else ()", "if False else ()",
                                                  KeepFirst, 'test_the_archive_may_not_be_in_a_folder_the_cleaner_deletes_from'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main()
