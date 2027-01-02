"""Tests of the budgeted files (fork-kit/agent-guards: lib/agent_guards/budgeted.py, bin/budgeted-files,
bin/budgeted-files-guard). Each test has its own folder and machine file; `gh` is a stand-in on PATH that answers
from files of the test. The command's parts run in this process; the hook runs the way Claude Code runs it.

  python3 -I -B fork-kit/agent-guards/tests/budgeted-files.test.py
"""
import json, os, shutil, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402
from agent_guards import budgeted  # noqa: E402

T0 = 1_800_000_000          # the tests' "now" (BUDGETED_FILES_NOW)
FAKE_GH = '''#!{python}
import os, sys
d = os.environ['FAKE_GH_DIR']
kind = sys.argv[1]
code = open(os.path.join(d, kind + '.exit')).read() if os.path.exists(os.path.join(d, kind + '.exit')) else '0'
if code != '0':
    sys.exit(int(code))
sys.stdout.write(open(os.path.join(d, kind + '.json')).read())
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='budgeted-files-test-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        self.state = os.path.join(self.tmp, 'state')
        self.queue = os.path.join(self.tmp, 'queue')
        self.started = os.path.join(self.queue, 'started')
        self.gh = os.path.join(self.tmp, 'gh')
        for d in (self.home, self.started, self.gh, os.path.join(self.tmp, 'bin')):
            os.makedirs(d)
        with open(os.path.join(self.tmp, 'bin', 'gh'), 'w') as f:
            f.write(FAKE_GH.format(python=sys.executable))
        os.chmod(os.path.join(self.tmp, 'bin', 'gh'), 0o755)
        self.gh_answer('pr', [])
        self.gh_answer('issue', [])
        self.env = dict(os.environ, HOME=self.home, FAKE_GH_DIR=self.gh, BUDGETED_FILES_NOW=str(T0),
                        PATH=os.path.join(self.tmp, 'bin') + os.pathsep + os.environ.get('PATH', ''))
        self.patch = mock.patch.dict(os.environ, self.env)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.state_file = os.path.join(self.tmp, 'STATE.md')
        self.notes = os.path.join(self.tmp, 'DECISIONS.md')
        self.files = [
            {'name': 'orch', 'kind': 'generated', 'path': self.state_file, 'maxBytes': 4000, 'parts': [
                {'name': 'running', 'heading': '## Running now', 'maxLines': 3, 'sources': [
                    {'type': 'dir', 'path': self.started, 'line': '- {id}: {title} ({machine})', 'sort': 'id'}]},
                {'name': 'waiting', 'heading': '## Waiting on', 'sources': [
                    {'type': 'dir', 'path': self.queue, 'line': '- {id} waits for #{readyWhen.pr}',
                     'where': {'readyWhen.type': ['pr-green']}, 'sort': '-priority'},
                    {'type': 'prs', 'repo': 'o/r', 'label': 'ready', 'check': 'CI',
                     'line': '- PR #{number} {title}: {checks}'}]}]},
            {'name': 'queue', 'kind': 'generated', 'path': os.path.join(self.tmp, 'QUEUE.md'), 'maxBytes': 2000,
             'parts': [{'name': 'ready', 'sources': [
                 {'type': 'issues', 'repo': 'o/r', 'label': 'ready', 'line': '{title}'}]}]},
            {'name': 'notes', 'kind': 'capped-notes', 'path': self.notes, 'maxBytes': 400, 'keepBytes': 250},
            {'name': 'memory-index', 'kind': 'memory-index'}]
        self.configure()

    def configure(self, **extra):
        self.machine = fx.own_machine(self.tmp, {'budgetedFiles': dict({'stateDir': self.state,
                                                                        'files': self.files}, **extra)})
        fx.use_machine(self.machine)

    def gh_answer(self, kind, data, code=0):
        with open(os.path.join(self.gh, kind + '.json'), 'w') as f:
            json.dump(data, f)
        with open(os.path.join(self.gh, kind + '.exit'), 'w') as f:
            f.write(str(code))

    def item(self, folder, iid, **fields):
        with open(os.path.join(folder, iid + '.json'), 'w') as f:
            json.dump(dict({'id': iid}, **fields), f)

    def put(self, path, text, age=0):
        with open(path, 'w') as f:
            f.write(text)
        if age:
            os.utime(path, (time.time() - age, time.time() - age))

    def text(self, path):
        with open(path) as f:
            return f.read()

    def run_lib(self, fn, *args):
        out = []
        code = fn(*args, log=out.append)
        return code, '\n'.join(out)


class Generate(Base):
    def test_parts_come_from_their_sources_and_a_second_run_changes_nothing(self):
        self.put(self.state_file, '# Orchestrator state\n\nHand-written decisions stay.\n')
        for i in range(5):
            self.item(self.started, f'w-{i}', title=f'task {i}', machine='pc')
        self.item(self.queue, 'low', priority=1, readyWhen={'type': 'pr-green', 'pr': 7})
        self.item(self.queue, 'high', priority=9, readyWhen={'type': 'pr-green', 'pr': 8})
        self.item(self.queue, 'now', priority=5, readyWhen={'type': 'none'})
        self.put(os.path.join(self.queue, 'half.json'), '{"id": ')
        self.gh_answer('pr', [{'number': 12, 'title': 'Green one', 'statusCheckRollup': [
            {'name': 'CI', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
            {'name': 'other', 'status': 'COMPLETED', 'conclusion': 'FAILURE'}]},
            {'number': 13, 'title': 'Red one', 'statusCheckRollup': [{'name': 'CI', 'conclusion': 'FAILURE'}]},
            {'number': 14, 'title': 'Running', 'statusCheckRollup': [{'name': 'CI', 'status': 'IN_PROGRESS'}]}])
        self.gh_answer('issue', [{'number': 3, 'title': 'An issue'},     # a title cannot write a marker line
                                 {'number': 4, 'title': budgeted.end_line('ready')}])
        code, log = self.run_lib(budgeted.generate)
        self.assertEqual(code, 0, log)
        text = self.text(self.state_file)
        self.assertTrue(text.startswith('# Orchestrator state\n\nHand-written decisions stay.\n'))
        parts, problem = budgeted.parts_of(text)
        self.assertIsNone(problem)
        self.assertEqual(parts['running'], '## Running now\n- w-0: task 0 (pc)\n- w-1: task 1 (pc)\n'
                         '- w-2: task 2 (pc)\n- +2 more (budgeted-files lists them all with `generate --print`)\n')
        self.assertEqual(parts['waiting'], '## Waiting on\n> note: 1 file(s) of ' + self.queue + ' cannot be read, '
                         'left out: half.json\n- high waits for #8\n- low waits for #7\n- PR #12 Green one: green\n'
                         '- PR #13 Red one: red\n- PR #14 Running: pending\n')
        self.assertEqual(budgeted.parts_of(self.text(os.path.join(self.tmp, 'QUEUE.md')))[0],
                         {'ready': 'An issue\n&lt;!-- budgeted-files:ready end -->\n'})
        before = os.stat(self.state_file).st_mtime_ns
        code, log = self.run_lib(budgeted.generate)
        self.assertEqual((code, log), (0, 'orch: unchanged\nqueue: unchanged'))
        self.assertEqual(os.stat(self.state_file).st_mtime_ns, before)
        self.assertEqual(self.run_lib(budgeted.generate, ['nope'])[0], 1)

    def test_the_state_question(self):
        """A source that cannot be read, an old source, a hand edit, broken markers, two runs at once, the cap."""
        self.item(self.started, 'w-1', title='one', machine='pc')
        self.assertEqual(self.run_lib(budgeted.generate)[0], 0)
        good = budgeted.parts_of(self.text(self.state_file))[0]
        cases = [
            # (label, change, want: part -> text in it / None for "as it was")
            ('gh fails: the part keeps its last good text with a stale line',
             lambda: self.gh_answer('pr', [], code=1), {'waiting': '> stale: open PRs of o/r labelled ready: gh exit 1; '
                                                        'this part is its last good text, since 2027-01-15 08:00 UTC'}),
            ('it fails again: the same text (the first failure time is kept)', lambda: None, {}),
            ('gh answers again: no stale line', lambda: self.gh_answer('pr', []), {'waiting': '- (none)'}),
            ('the folder is gone: last good text', lambda: shutil.rmtree(self.started),
             {'running': '- w-1: one (pc)'}),
        ]
        os.environ['BUDGETED_FILES_NOW'] = str(T0)
        for label, change, want in cases:
            with self.subTest(label):
                before = self.text(self.state_file)
                change()
                self.assertEqual(self.run_lib(budgeted.generate)[0], 0)
                parts = budgeted.parts_of(self.text(self.state_file))[0]
                if not want:
                    self.assertEqual(self.text(self.state_file), before)
                for p, frag in want.items():
                    self.assertIn(frag, parts[p])
                os.environ['BUDGETED_FILES_NOW'] = str(T0 + 600)   # later runs keep the first failure's time
        self.assertIn('stale', budgeted.parts_of(self.text(self.state_file))[0]['running'])
        os.makedirs(self.started)
        self.item(self.started, 'w-2', title='two', machine='pc')
        self.files[0]['parts'][0]['sources'][0].update(freshFile=os.path.join(self.tmp, 'filler-ran'),
                                                       staleAfterMinutes=5)
        self.configure()
        self.put(os.path.join(self.tmp, 'filler-ran'), '')
        os.utime(os.path.join(self.tmp, 'filler-ran'), (T0 - 3600, T0 - 3600))
        self.run_lib(budgeted.generate)
        self.assertIn(f'> note: the folder {self.started} may be old: {self.tmp}/filler-ran last changed 1h ago\n- w-2',
                      self.text(self.state_file))
        # a person edits a generated part by hand: written again, the edited file kept in hand-edits/
        edited = self.text(self.state_file).replace('- w-2: two (pc)', '- w-2: edited by hand')
        self.put(self.state_file, edited)
        code, log = self.run_lib(budgeted.generate)
        self.assertIn('part(s) running hold text the generator did not write', log)
        self.assertIn('- w-2: two (pc)', self.text(self.state_file))
        copies = os.listdir(os.path.join(self.state, 'hand-edits'))
        self.assertEqual(self.text(os.path.join(self.state, 'hand-edits', copies[0])), edited)
        # text between marker lines with no state (a wiped stateDir), and a part the config dropped: the file as it
        # was is kept, the dropped part removed
        os.environ['BUDGETED_FILES_NOW'] = str(T0 + 1200)
        for name in ('orch.json', 'queue.json'):
            os.unlink(os.path.join(self.state, name))
        noted = self.text(self.state_file).replace('- w-2: two (pc)', '- an owner note')
        self.put(self.state_file, noted)
        waiting = self.files[0]['parts'].pop()
        self.configure()
        code, log = self.run_lib(budgeted.generate, ['orch'])
        self.assertIn('part(s) waiting are no longer in the config; removed', log)
        self.assertEqual(sorted(budgeted.parts_of(self.text(self.state_file))[0]), ['running'])
        self.assertEqual(len(os.listdir(os.path.join(self.state, 'hand-edits'))), 2)
        self.assertIn('- an owner note', self.text(os.path.join(self.state, 'hand-edits', 'orch-20270115T082000.md')))
        self.files[0]['parts'].append(waiting)
        self.configure()
        self.run_lib(budgeted.generate, ['orch'])
        # the same with the part's source down on that first run: the copy is still kept before a later good run
        os.environ['BUDGETED_FILES_NOW'] = str(T0 + 1800)
        os.unlink(os.path.join(self.state, 'orch.json'))
        noted = self.text(self.state_file).replace('- (none)', '- an owner note on waiting')
        self.put(self.state_file, noted)
        self.gh_answer('pr', [], code=1)
        self.run_lib(budgeted.generate, ['orch'])
        self.gh_answer('pr', [])
        self.run_lib(budgeted.generate, ['orch'])
        self.assertNotIn('owner note on waiting', self.text(self.state_file))
        self.assertEqual(self.text(os.path.join(self.state, 'hand-edits', 'orch-20270115T083000.md')), noted)
        # a hand edit while the part's source is down (state kept): kept as its stale text, copied at that run
        os.environ['BUDGETED_FILES_NOW'] = str(T0 + 2400)
        noted = self.text(self.state_file).replace('- (none)', '- an owner note while gh is down')
        self.put(self.state_file, noted)
        self.gh_answer('pr', [], code=1)
        copies = os.path.join(self.state, 'hand-edits')   # the copy cannot be written (a file where its folder is):
        os.rename(copies, copies + '.aside')               # the run fails and nothing changes
        self.put(copies, '')
        state_before = self.text(os.path.join(self.state, 'orch.json'))
        code, log = self.run_lib(budgeted.generate, ['orch'])
        os.unlink(copies)
        os.rename(copies + '.aside', copies)
        self.assertEqual(code, 1)
        self.assertIn('orch: error: cannot keep the file as it was at', log)
        self.assertEqual(self.text(self.state_file), noted)
        self.assertEqual(self.text(os.path.join(self.state, 'orch.json')), state_before)
        code, log = self.run_lib(budgeted.generate, ['orch'])
        self.assertIn('part(s) waiting hold text the generator did not write; kept as its last good text', log)
        self.assertIn('owner note while gh is down', self.text(self.state_file))
        self.gh_answer('pr', [])
        self.run_lib(budgeted.generate, ['orch'])
        self.assertNotIn('owner note while gh is down', self.text(self.state_file))
        self.assertEqual(self.text(os.path.join(self.state, 'hand-edits', 'orch-20270115T084000.md')), noted)
        # a hand edit made after the stale line is already there (the stale text is kept as it is): still copied
        os.environ['BUDGETED_FILES_NOW'] = str(T0 + 3000)
        self.gh_answer('pr', [], code=1)
        self.run_lib(budgeted.generate, ['orch'])
        self.assertIn('> stale:', budgeted.parts_of(self.text(self.state_file))[0]['waiting'])
        os.environ['BUDGETED_FILES_NOW'] = str(T0 + 3600)
        noted = self.text(self.state_file).replace('- (none)', '- an owner note after the stale line')
        self.put(self.state_file, noted)
        code, log = self.run_lib(budgeted.generate, ['orch'])
        self.assertIn('part(s) waiting hold text the generator did not write; kept as its last good text', log)
        self.assertIn('owner note after the stale line', self.text(self.state_file))
        self.assertEqual(self.run_lib(budgeted.generate, ['orch']), (0, 'orch: unchanged'))   # once, not every run
        self.gh_answer('pr', [])
        self.run_lib(budgeted.generate, ['orch'])
        self.assertNotIn('owner note after the stale line', self.text(self.state_file))
        self.assertEqual(self.text(os.path.join(self.state, 'hand-edits', 'orch-20270115T090000.md')), noted)
        # broken marker lines: left as they are, exit 1
        broken = self.text(self.state_file).replace(budgeted.end_line('running') + '\n', '')
        self.put(self.state_file, broken)
        code, log = self.run_lib(budgeted.generate, ['orch'])
        self.assertEqual(code, 1)
        self.assertIn("part 'running' has no end line before part 'waiting' begins", log)
        self.assertIn('line ', log)
        self.assertEqual(self.text(self.state_file), broken)
        # another run holds the file's lock: this one skips it (the other writes the same text)
        os.unlink(self.state_file)
        with budgeted.Lock(self.state, 'orch') as held:
            self.assertTrue(held.held)
            self.assertEqual(self.run_lib(budgeted.generate, ['orch']), (0, 'orch: busy'))
        self.assertFalse(os.path.exists(self.state_file))
        # --if-older: nothing when the last run is newer; then the cap: lines are cut until the file fits
        self.assertEqual(self.run_lib(budgeted.generate, ['orch'], 3600), (0, ''))
        self.files[0]['maxBytes'] = 700
        self.files[0]['parts'][0]['maxLines'] = 30
        self.configure()
        for i in range(20):
            self.item(self.started, f'x-{i:02}', title='t' * 20, machine='pc')
        code, log = self.run_lib(budgeted.generate, ['orch'])
        self.assertEqual(code, 0, log)
        self.assertLessEqual(budgeted.size(self.text(self.state_file)), 700)
        self.assertIn(' more (budgeted-files lists them all', self.text(self.state_file))


class Roll(Base):
    def notes_text(self, n, newest_first=False):
        notes = [f'## Note {i}\n' + f'decision {i} '.ljust(60, '.') + '\n' for i in range(n)]
        return '# Decisions\n\n' + ''.join(notes[::-1] if newest_first else notes)

    def test_roll_keeps_the_newest_under_keep_bytes_and_archives_the_rest_once(self):
        arch = os.path.join(self.tmp, 'archive', 'DECISIONS.archive-2027-01-15.md')
        cases = [
            # (label, newest, notes, want code, notes kept, notes archived in total)
            ('newest last', 'last', 8, 0, ['Note 5', 'Note 6', 'Note 7'], 5),
            ('newest first', 'first', 8, 0, ['Note 7', 'Note 6', 'Note 5'], 5),
            ('under keepBytes: nothing to roll', 'last', 2, 0, ['Note 0', 'Note 1'], 0),
        ]
        for label, newest, n, code, kept, archived in cases:
            with self.subTest(label):
                shutil.rmtree(os.path.join(self.tmp, 'archive'), True)
                self.files[2]['newest'] = newest
                self.configure()
                self.put(self.notes, self.notes_text(n, newest == 'first'))
                got, log = self.run_lib(budgeted.roll, 'notes')
                self.assertEqual(got, code, log)
                text = self.text(self.notes)
                self.assertTrue(text.startswith('# Decisions\n\n'))
                self.assertEqual([x[3:] for x in text.splitlines() if x.startswith('## ')], kept)
                self.assertLessEqual(budgeted.size(text), 400)
                if archived:
                    a = self.text(arch)
                    self.assertEqual(a.count('## Note'), archived)
                    self.assertFalse(os.stat(arch).st_mode & 0o222)    # read-only
        # a roll that stopped after the archive was written (the notes file still has them): not archived twice
        self.files[2]['newest'] = 'last'
        self.configure()
        shutil.rmtree(os.path.join(self.tmp, 'archive'), True)
        self.put(self.notes, self.notes_text(8))
        real_write = budgeted.write

        def stop_at_notes(path, *a, **k):
            if path == os.path.realpath(self.notes):
                raise KeyboardInterrupt('stopped')
            return real_write(path, *a, **k)
        with mock.patch.object(budgeted, 'write', stop_at_notes), self.assertRaises(KeyboardInterrupt):
            budgeted.roll('notes', log=lambda _x: None)
        self.assertEqual(self.run_lib(budgeted.roll, 'notes')[0], 0)
        self.assertEqual(self.text(arch).count('## Note'), 5)
        # the same notes again (a note that repeats archived ones), the next day: archived again, never dropped
        self.put(self.notes, self.notes_text(8))
        os.environ['BUDGETED_FILES_NOW'] = str(T0 + 86400)
        self.assertEqual(self.run_lib(budgeted.roll, 'notes')[0], 0)
        self.assertEqual(self.text(arch.replace('01-15', '01-16')).count('## Note'), 5)
        # one note alone over the cap: nothing to move, exit 1; a name that is not a capped-notes file: exit 1
        self.put(self.notes, '## Huge\n' + 'x' * 500 + '\n')
        code, log = self.run_lib(budgeted.roll, 'notes')
        self.assertEqual(code, 1)
        self.assertIn('one note alone is over the cap', log)
        self.assertEqual(self.run_lib(budgeted.roll, 'orch')[0], 1)

    def test_a_budgeted_file_that_is_a_link_stays_a_link(self):
        records = os.path.join(self.tmp, 'records')
        os.makedirs(records)
        for name, run in (('QUEUE.md', lambda: budgeted.generate(['queue'], log=lambda _x: None)),
                          ('DECISIONS.md', lambda: budgeted.roll('notes', log=lambda _x: None))):
            with self.subTest(name):
                real, link = os.path.join(records, name), os.path.join(self.tmp, name)
                self.put(real, self.notes_text(8))
                os.symlink(real, link)
                self.assertEqual(run(), 0)
                self.assertEqual(os.readlink(link), real)
                self.assertNotEqual(self.text(real), self.notes_text(8))   # the target is the file kept
        self.assertTrue(os.path.isdir(os.path.join(records, 'archive')))      # beside the target

    def test_check_names_what_is_wrong(self):
        idx = os.path.join(self.home, '.claude', 'projects', 'p', 'memory', 'MEMORY.md')
        os.makedirs(os.path.dirname(idx))
        self.put(idx, '- [a](a.md) - a\n')
        self.put(self.notes, '## a\nshort\n')
        self.run_lib(budgeted.generate)
        code, log = self.run_lib(budgeted.check)
        self.assertEqual(code, 0, log)
        self.assertIn(f'memory-index: {idx}: 16 of 6000 characters', log)
        self.put(self.notes, '## a\n' + 'x' * 500 + '\n')
        self.gh_answer('pr', [], code=1)
        self.run_lib(budgeted.generate)
        code, log = self.run_lib(budgeted.check)
        self.assertEqual(code, 1)
        self.assertIn('OVER: budgeted-files roll notes', log)
        self.assertIn('STALE: waiting', log)


class Guard(Base):
    def setUp(self):
        super().setUp()
        self.active = os.path.join(self.state, '.active-calls.json')
        self.transcript = os.path.join(self.tmp, 'session.jsonl')
        with open(self.transcript, 'w') as f:
            f.write(json.dumps({'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S.000Z',
                                                           time.gmtime(time.time() - 3600))}) + '\n')
        self.item(self.started, 'w-1', title='one', machine='pc')
        budgeted.generate(log=lambda _x: None)

    def hook(self, event, parent='test', **ti):
        ev = dict({'session_id': 's1', 'transcript_path': self.transcript, 'cwd': self.tmp}, **event)
        if ti:
            ev['tool_input'] = ti
        r = fx.run_hook('budgeted-files-guard', ev, self.machine, env=self.env, parent=parent)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout) if r.stdout.strip() else {}
        hso = out.get('hookSpecificOutput') or {}
        if hso.get('permissionDecision') == 'deny':
            return 'refused', hso['permissionDecisionReason']
        if out.get('decision') == 'block':
            return 'blocked', out['reason']
        return 'passed', ''

    def test_writes_that_break_a_budget_are_refused(self):
        state = self.text(self.state_file)
        line = '- w-1: one (pc)'
        archive = os.path.join(self.tmp, 'archive', 'DECISIONS.archive-2027-01-01.md')
        self.put(self.notes, '## a\nshort\n')
        pre = {'hook_event_name': 'PreToolUse'}
        cases = [
            ('Edit inside a generated part', dict(pre, tool_name='Edit'),
             dict(file_path=self.state_file, old_string=line, new_string='- w-1: done'), 'refused',
             f'part(s) running are written by `budgeted-files generate` from their sources (the folder {self.started})'),
            ('Write that drops a part', dict(pre, tool_name='Write'),
             dict(file_path=self.state_file, content='# only this\n'), 'refused', 'part(s) running, waiting'),
            ('Edit that breaks a marker line', dict(pre, tool_name='Edit'),
             dict(file_path=self.state_file, old_string=budgeted.end_line('running'), new_string=''), 'refused',
             'breaks the marker lines'),
            ('Edit of the hand-written text', dict(pre, tool_name='Edit'),
             dict(file_path=self.state_file, old_string='## Running now', new_string='## Running now', replace_all=True),
             'passed', ''),
            ('a relative path to the notes, over the cap', dict(pre, tool_name='Write'),
             dict(file_path='DECISIONS.md', content='## a\n' + 'x' * 500), 'refused',
             'over its cap of 400. Run `budgeted-files roll notes`'),
            ('MultiEdit inside the cap', dict(pre, tool_name='MultiEdit'),
             dict(file_path=self.notes, edits=[{'old_string': 'short', 'new_string': 'still short'}]), 'passed', ''),
            ('an archive of rolled notes', dict(pre, tool_name='Write'), dict(file_path=archive, content=''),
             'refused', 'never edited or deleted'),
            ('a file not listed', dict(pre, tool_name='Write'),
             dict(file_path=os.path.join(self.tmp, 'other.md'), content='x' * 5000), 'passed', ''),
        ]
        for label, event, ti, want, reason in cases:
            with self.subTest(label):
                got, why = self.hook(event, **ti)
                self.assertEqual(got, want, why)
                self.assertIn(reason, why)
        self.put(self.notes, '## a\n' + 'x' * 600 + '\n')               # already over: cutting it down passes
        self.assertEqual(self.hook(dict(pre, tool_name='Write'), file_path=self.notes, content='## a\nx\n')[0],
                         'passed')
        self.assertEqual(self.text(self.state_file), state)
        # a part the config dropped may be removed; a file put back from a backup may be written
        end = budgeted.end_line('waiting') + '\n'
        waiting = state[state.index(budgeted.begin_line('waiting')):state.index(end) + len(end)]
        self.files[0]['parts'].pop()
        self.configure()
        self.assertEqual(self.hook(dict(pre, tool_name='Edit'), file_path=self.state_file, old_string=waiting,
                                   new_string='')[0], 'passed')
        os.unlink(self.state_file)
        self.assertEqual(self.hook(dict(pre, tool_name='Write'), file_path=self.state_file, content=state)[0],
                         'passed')

    def test_after_a_call_a_broken_budget_blocks_only_that_call(self):
        self.put(self.notes, '## old\n' + 'x' * 600 + '\n')          # over before the calls
        edited = self.text(self.state_file).replace('- w-1: one (pc)', '- w-1: by hand')
        whole = self.text(self.state_file)
        end = budgeted.end_line('running') + '\n'
        cut = whole[:whole.index(budgeted.begin_line('running'))] + whole[whole.index(end) + len(end):]
        cases = [
            # (label, tool, change during the call, change before it (another session), want, reason)
            ('a file over its cap that this call did not change', 'Bash', None, None, 'passed', ''),
            ('a generated part edited through the shell', 'Bash', lambda: self.put(self.state_file, edited), None,
             'blocked', 'This call changed a budgeted file: ' + self.state_file + ': part(s) running are written by'),
            ('a whole generated part taken out through the shell', 'Bash', lambda: self.put(self.state_file, cut),
             None, 'blocked', 'This call changed a budgeted file: ' + self.state_file + ': part(s) running are'),
            ('another session changed it before this call', 'Bash', None,
             lambda: self.put(self.notes, '## new\n' + 'y' * 600 + '\n'), 'passed', ''),
            ('notes grown over the cap by an Edit the Pre check missed', 'Edit',
             lambda: self.put(self.notes, '## new\n' + 'z' * 610 + '\n'), None, 'blocked',
             'is 618 bytes, over its cap of 400. Run `budgeted-files roll notes`'),
            ('an Edit of the notes cannot change a generated part', 'Edit',
             lambda: self.put(self.state_file, edited), lambda: self.put(self.state_file, whole), 'passed', ''),
            ('the generator wrote the file during the call', 'Monitor',
             lambda: budgeted.generate(log=lambda _x: None), None, 'passed', ''),
            ('a deleted file put back from a backup', 'Bash',
             lambda: self.put(self.state_file, edited.replace('by hand', 'from a backup')),
             lambda: os.unlink(self.state_file), 'passed', ''),
        ]
        for n, (label, tool, during, before, want, reason) in enumerate(cases):
            with self.subTest(label):
                if before:
                    before()
                call = {'tool_name': tool, 'tool_use_id': f'toolu_{n}'}
                ti = {'command': 'true'} if tool != 'Edit' else {
                    'file_path': self.notes, 'old_string': 'a', 'new_string': 'b'}
                self.assertEqual(self.hook(dict(call, hook_event_name='PreToolUse'), **ti)[0], 'passed')
                if during:
                    during()
                got, why = self.hook(dict(call, hook_event_name='PostToolUse'), **ti)
                self.assertEqual(got, want, why)
                self.assertIn(reason, why)
        self.assertFalse(os.path.exists(self.active))    # each record is taken after its call

    def test_overlapping_calls_only_block_the_writer(self):
        for tool, writer_first in [('Bash', True), ('Monitor', False)]:
            with self.subTest(tool=tool, writer_first=writer_first):
                self.put(self.notes, 'short')
                reader = dict(session_id='s1', tool_name=tool, tool_use_id='read',
                              tool_input={'command': 'cat DECISIONS.md'})
                writer = dict(session_id='s2', tool_name='Edit', tool_use_id='edit',
                              tool_input={'file_path': 'DECISIONS.md', 'old_string': 'short', 'new_string': 'long'})
                calls = (reader, writer) if writer_first else (writer, reader)
                for call in calls:
                    self.assertEqual(self.hook(dict(call, hook_event_name='PreToolUse')), ('passed', ''))
                    if call == calls[0]:
                        # A long build or Monitor remains open regardless of its age.
                        os.utime(self.active, (time.time() - 90000,) * 2)
                self.put(self.notes, 'x' * 500)  # the tool applied the edit differently than Pre predicted
                results = {}
                for call in reversed(calls):
                    results[call['session_id']] = self.hook(dict(call, hook_event_name='PostToolUse'))
                self.assertEqual(results['s2'][0], 'blocked')
                self.assertIn('over its cap of 400', results['s2'][1])
                self.assertEqual(results['s1'], ('passed', ''))
        self.assertFalse(os.path.exists(self.active))

    def test_abandoned_and_same_session_calls_do_not_hide_a_shell_write(self):
        calls = os.path.join(self.state, 'calls')
        os.makedirs(calls)
        for i in range(3000):
            self.put(os.path.join(calls, f's{i % 80}.exec-{i}.json'), '{}', age=i * 30)
        other = dict(session_id='s2', tool_name='Bash', tool_use_id='lost', hook_event_name='PreToolUse')
        self.hook(other, parent='claude')   # this parent exits immediately, without a Post
        self.assertTrue(os.path.exists(self.active))
        self.hook(dict(other, session_id='s1', tool_use_id='parallel'))
        shell = dict(tool_name='Bash', tool_use_id='shell')
        self.assertEqual(self.hook(dict(shell, hook_event_name='PreToolUse')), ('passed', ''))
        self.put(self.notes, 'x' * 500)
        post = dict(shell, hook_event_name='PostToolUse')
        self.assertEqual(self.hook(post)[0], 'blocked')
        self.assertEqual(self.hook(post), ('passed', ''))  # no record left for this call
        self.assertEqual(len(os.listdir(calls)), 3000)
        self.assertFalse(any(name.endswith('.overlap') for name in os.listdir(calls)))
        self.hook(dict(shell, hook_event_name='Stop'))
        self.assertFalse(os.path.exists(self.active))

    def test_unsuccessful_calls_and_missed_events_do_not_leave_an_overlap(self):
        call = dict(session_id='s2', tool_name='Bash', tool_use_id='failed')
        for end in [dict(call, hook_event_name='PostToolUseFailure'),
                    dict(call, hook_event_name='PermissionDenied'),
                    dict(session_id='s2', hook_event_name='PostToolBatch', tool_calls=[call])]:
            self.hook(dict(call, hook_event_name='PreToolUse'))
            self.assertTrue(os.path.exists(self.active))
            self.assertEqual(self.hook(end), ('passed', ''))
            self.assertFalse(os.path.exists(self.active))
        # A hook was interrupted. Only a sibling with a result has finished, even in the same prompt.
        self.hook(dict(call, hook_event_name='PreToolUse'))
        sibling = dict(call, tool_use_id='sibling', tool_name='Monitor')
        self.hook(dict(sibling, hook_event_name='PreToolUse'))
        self.put(self.transcript, json.dumps({'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'failed', 'is_error': True}]}}))
        later = dict(call, tool_use_id='later')
        self.hook(dict(later, hook_event_name='PreToolUse'))
        self.hook(dict(later, hook_event_name='PostToolUse'))
        self.assertTrue(os.path.exists(self.active))
        self.hook(dict(sibling, hook_event_name='PostToolUse'))
        self.assertFalse(os.path.exists(self.active))

    def test_pre_only_providers_check_writes_without_leaving_open_calls(self):
        self.put(self.notes, 'short')
        event = dict(session_id='s2', tool_use_id='exec-id', hook_event_name='PreToolUse')
        self.hook(dict(event, session_id='s1', tool_name='Bash'))
        for provider in ('codex', 'antigravity'):
            with mock.patch.dict(self.env, PROVIDER_HOOKS=provider):
                self.hook(dict(event, tool_name='Bash'))
                self.assertEqual(self.hook(dict(event, tool_name='Write'),
                                           file_path=self.notes, content='x' * 500)[0], 'refused')
        self.put(self.notes, 'x' * 500)
        self.assertEqual(self.hook(dict(event, session_id='s1', tool_name='Bash', hook_event_name='PostToolUse')),
                         ('passed', ''))
        self.assertFalse(os.path.exists(self.active))

    def test_session_start_runs_the_generator_in_the_background(self):
        os.unlink(self.state_file)
        os.unlink(os.path.join(self.state, 'last-run'))
        self.assertEqual(self.hook({'hook_event_name': 'SessionStart'}), ('passed', ''))
        for _ in range(100):
            if os.path.exists(self.state_file):
                break
            time.sleep(0.1)
        self.assertIn('- w-1: one (pc)', self.text(self.state_file))


if __name__ == '__main__':
    unittest.main()
