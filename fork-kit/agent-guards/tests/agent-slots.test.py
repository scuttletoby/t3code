"""Tests of fork-kit/agent-guards/bin/agent-slots (UserPromptSubmit: a context line of agent slots and the ready
queue; Stop: block once while slots are free and the ready queue has items), for the sessions listed in sessionsFile
only. The count is T3's slot gate's, from agent-slots.json beside the server-runtime.json that t3ServerState names
(written by apps/server/src/fork/agentSlotsCountFile.ts, whose file name and interval these tests read), else a
stand-in `pgrep` on PATH counts processes. Read only: it writes nothing.

  python3 -I -B fork-kit/agent-guards/tests/agent-slots.test.py
"""
import datetime, json, os, re, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

HOOK = 'agent-slots'
QUEUE = '# Queue\n\n## Ready\n- first item\n- second item\n\n## Later\n- not ready\n'
SERVER_SOURCE = os.path.join(os.path.dirname(os.path.dirname(fx.KIT)), 'apps', 'server', 'src', 'fork',
                             'agentSlotsCountFile.ts')
READER = os.path.join(os.path.dirname(fx.KIT), 'common', 't3_slot_count.py')


def server_constants():
    """The count file's name and its write interval in seconds, from the server's source."""
    with open(SERVER_SOURCE) as f:
        source = f.read()
    name = re.search(r'AGENT_SLOTS_COUNT_FILE = "([^"]+)"', source).group(1)
    interval = int(re.search(r'AGENT_SLOTS_COUNT_INTERVAL = Duration\.seconds\((\d+)\)', source).group(1))
    return name, interval


def iso(seconds_ago=0):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds_ago)
    return t.strftime('%Y-%m-%dT%H:%M:%S.') + f'{t.microsecond // 1000:03d}Z'


class Slots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='agent-slots-test-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, 'bin')
        os.makedirs(self.bin)
        self.pgrep(3)
        self.sessions = os.path.join(self.tmp, 'sessions.txt')
        with open(self.sessions, 'w') as f:
            f.write('# orchestrators\norch-1\n')
        self.queue = os.path.join(self.tmp, 'QUEUE.md')
        with open(self.queue, 'w') as f:
            f.write(QUEUE)
        self.configure()
        self.env = dict(os.environ, HOME=self.tmp, PATH=self.bin + os.pathsep + os.environ.get('PATH', ''))
        self.env.pop('T3CODE_HOME', None)                        # the T3 running these tests is not the hook's

    def pgrep(self, n, args_file=None):
        path = os.path.join(self.bin, 'pgrep')
        with open(path, 'w') as f:
            f.write('#!/bin/sh\n' + (f'echo "$@" > {args_file}\n' if args_file else '') + f'echo {n}\n')
        os.chmod(path, 0o755)

    def configure(self, **keys):
        section = dict({'sessionsFile': self.sessions, 'queue': self.queue, 'note': 'at most 4 build agents'},
                       **keys)
        self.machine = fx.machine_file(self.tmp, {'agentSlots': section})

    def t3(self, slots=None, pid=4242, file_pid=None, age=0, runtime=True, count=True, raw=None, **keys):
        """A T3 home: server-runtime.json for `pid`, and the server's count file beside it."""
        home = os.path.join(self.tmp, 't3-home', 'userdata')
        os.makedirs(home, exist_ok=True)
        state = os.path.join(home, 'server-runtime.json')
        name = server_constants()[0]
        for path in (state, os.path.join(home, name)):
            if os.path.lexists(path):
                os.unlink(path)
        if runtime:
            with open(state, 'w') as f:
                json.dump({'version': 1, 'pid': pid, 'host': '127.0.0.1', 'port': 3773, 'origin': 'x',
                           'startedAt': iso(600)}, f)
        if count:
            with open(os.path.join(home, name), 'w') as f:
                f.write(raw if raw is not None else json.dumps(
                    {'version': 1, 'pid': pid if file_pid is None else file_pid, 'writtenAt': iso(age),
                     'slots': slots}))
        self.configure(t3ServerState=state, **keys)
        return home

    def context(self):
        r = self.run_hook('UserPromptSubmit')
        self.assertEqual((r.returncode, fx.answer(r)), (0, 'context'), r.stderr)
        return json.loads(r.stdout)['hookSpecificOutput']['additionalContext']

    def run_hook(self, event, sid='orch-1', **extra):
        return fx.run_hook(HOOK, dict({'hook_event_name': event, 'session_id': sid}, **extra), self.machine,
                           env=self.env)

    def assert_passed(self, r):
        self.assertEqual((r.returncode, r.stdout), (0, ''), r.stderr)

    def test_a_prompt_gets_the_context_line(self):
        args = os.path.join(self.tmp, 'pgrep-args')
        self.pgrep(3, args)
        r = self.run_hook('UserPromptSubmit', prompt='go')
        self.assertEqual((r.returncode, fx.answer(r)), (0, 'context'), r.stderr)
        line = json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
        self.assertEqual(line, f'Agent slots: 3/10 claude processes alive, 7 free (at most 4 build agents). '
                               f'Ready queue ({self.queue}): 2 item(s): first item; second item.')
        with open(args) as f:
            self.assertEqual(f.read().split(), ['-c', '-x', 'claude'])

    def test_a_stop_with_free_slots_and_ready_items_is_blocked_once(self):
        r = self.run_hook('Stop')
        self.assertEqual(fx.answer(r), 'refused', r.stderr)
        self.assertIn('Fill the free slots from the ready queue', json.loads(r.stdout)['reason'])
        self.assert_passed(self.run_hook('Stop', stop_hook_active=True))

    def test_a_stop_passes_when_full_or_nothing_ready(self):
        self.pgrep(10)
        self.assert_passed(self.run_hook('Stop'))
        self.pgrep(12)
        r = self.run_hook('UserPromptSubmit')
        self.assertIn('12/10 claude processes alive, 0 free', r.stdout)
        self.pgrep(0)
        for text in ('# Queue\n## Ready\n\n## Later\n- x\n', ''):
            with self.subTest(text=text):
                with open(self.queue, 'w') as f:
                    f.write(text)
                self.assert_passed(self.run_hook('Stop'))
        os.unlink(self.queue)
        self.assert_passed(self.run_hook('Stop'))                  # a queue that is not there: nothing ready

    def test_only_listed_sessions(self):
        self.assert_passed(self.run_hook('Stop', sid='other'))
        self.assert_passed(self.run_hook('UserPromptSubmit', sid='# orchestrators'))
        os.unlink(self.sessions)
        self.assert_passed(self.run_hook('Stop'))
        self.machine = fx.NO_MACHINE                                  # the default: no sessions file, nothing
        self.assert_passed(self.run_hook('UserPromptSubmit'))

    def test_settings_from_the_machine_file(self):
        with open(self.queue, 'w') as f:
            f.write('## Next up\n- only one\n## Ready\n- not this\n')
        self.configure(readyHeading='## next UP', maxAlive=4, processName='codex', note='')
        r = self.run_hook('UserPromptSubmit')
        line = json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
        self.assertTrue(line.startswith('Agent slots: 3/4 codex processes alive, 1 free. Ready queue'), line)
        self.assertIn('1 item(s): only one.', line)

    def test_the_count_is_t3s_slot_gate_when_t3ServerState_names_it(self):
        self.pgrep(9)                                               # processes would say 1 free
        self.t3({'used': 2, 'max': 6})
        self.assertEqual(self.context(), f'Agent slots: 2/6 taken in T3\'s slot gate, 4 free (at most 4 build '
                                         f'agents). Ready queue ({self.queue}): 2 item(s): first item; second item.')
        self.assertEqual(fx.answer(self.run_hook('Stop')), 'refused')
        self.t3({'used': 6, 'max': 6})                              # full in T3: a stop passes, whatever pgrep says
        self.pgrep(0)
        self.assert_passed(self.run_hook('Stop'))

    def test_without_a_setting_the_count_is_this_machines_t3s(self):
        # #849 S3: no machine file names the T3 home; the hook reads T3's own ($T3CODE_HOME, else ~/.t3), and with
        # neither it counts processes and says nothing more
        self.pgrep(9)
        home = os.path.dirname(self.t3({'used': 2, 'max': 6}))
        self.configure()
        self.env['T3CODE_HOME'] = home
        self.assertIn("Agent slots: 2/6 taken in T3's slot gate, 4 free", self.context())
        del self.env['T3CODE_HOME']
        os.rename(home, os.path.join(self.tmp, '.t3'))              # ~/.t3: the server's default home
        self.assertIn("Agent slots: 2/6 taken in T3's slot gate, 4 free", self.context())
        shutil.rmtree(os.path.join(self.tmp, '.t3'))
        self.assertTrue(self.context().startswith('Agent slots: 9/10 claude processes alive, 1 free (at most 4 '))

    def test_a_finished_or_crashed_child_frees_its_slot_with_the_servers_next_count(self):
        self.t3({'used': 6, 'max': 6})
        self.assert_passed(self.run_hook('Stop'))
        self.t3({'used': 5, 'max': 6})                              # the gate no longer counts the child
        self.assertIn("5/6 taken in T3's slot gate, 1 free", self.context())
        self.assertEqual(fx.answer(self.run_hook('Stop')), 'refused')

    def test_no_machine_limit_in_t3_uses_maxAlive(self):
        self.t3({'used': 1, 'max': None}, maxAlive=4)
        self.assertIn("1/4 taken in T3's slot gate (no machine limit there; maxAlive here), 3 free", self.context())

    def test_a_count_it_cannot_trust_falls_back_to_processes_and_says_why(self):
        name = server_constants()[0]
        cases = [
            ('no server', dict(runtime=False), 'T3 is not running (no server-runtime.json)'),
            ('no count file', dict(count=False), f'T3 wrote no {name}'),
            ('another process', dict(file_pid=99), f'{name} is from another T3 process'),
            ('stale', dict(age=600), f'{name} is stale (600 s old)'),
            ('from the future', dict(age=-600), f'{name} is stale (-600 s old)'),
            ('slots off', dict(slots=None), "T3's agent slots are off, or it could not count them"),
            ('not json', dict(raw='{'), 'cannot read'),
            ('other version', dict(raw=json.dumps({'version': 2})), f'{name} is not a version this hook reads'),
            ('bad count', dict(slots={'used': -1, 'max': 6}), f'{name} holds no count this hook reads'),
            ('bool count', dict(slots={'used': True, 'max': 6}), f'{name} holds no count this hook reads'),
            ('zero max', dict(slots={'used': 1, 'max': 0}), f'{name} holds no count this hook reads'),
            ('no time', dict(raw=json.dumps({'version': 1, 'pid': 4242, 'slots': {'used': 1, 'max': 6}})),
             f'{name} has no time it was written'),
        ]
        for label, kw, why in cases:
            with self.subTest(label):
                kw.setdefault('slots', {'used': 1, 'max': 6})
                self.t3(**kw)
                line = self.context()
                self.assertTrue(line.startswith('Agent slots: 3/10 claude processes alive (T3\'s slot count not '
                                                f'read: {why}'), line)
                self.assertIn(', 7 free (at most 4 build agents).', line)

    def test_a_link_or_a_fifo_is_not_read(self):
        home = self.t3({'used': 1, 'max': 6})
        name = server_constants()[0]
        real = os.path.join(self.tmp, 'elsewhere.json')
        os.rename(os.path.join(home, name), real)
        os.symlink(real, os.path.join(home, name))
        self.assertIn('processes alive (T3\'s slot count not read: cannot read', self.context())
        os.unlink(os.path.join(home, name))
        os.mkfifo(os.path.join(home, name))                          # nobody writes: it must not wait
        self.assertIn('processes alive (T3\'s slot count not read: cannot read', self.context())

    def test_its_stale_limit_outlasts_the_servers_interval(self):
        name, interval = server_constants()
        self.assertEqual(name, 'agent-slots.json')
        self.assertGreaterEqual(90, 3 * interval)
        with open(READER) as f:
            reader = f.read()
        self.assertIn(f"COUNT_FILE = '{name}'", reader)
        self.assertIn('STALE_SECONDS = 90', reader)

    def test_both_kits_hooks_read_the_count_through_the_one_reader(self):
        # #849: agent-guards' and heavy's agent-slots hooks each kept their own count; now one reader decides for
        # both, and each kit's install copies it, so an installed hook finds it too
        kits = os.path.dirname(fx.KIT)
        for kit, install in (('agent-guards', 'agent-guards-install'), ('heavy', 'heavy-install')):
            with self.subTest(kit):
                with open(os.path.join(kits, kit, 'bin', HOOK)) as f:
                    hook = f.read()
                self.assertIn("'t3_slot_count'", hook)
                for own in ('COUNT_FILE', 'STALE_SECONDS', "'writtenAt'", 'O_NOFOLLOW', 'fromisoformat'):
                    self.assertFalse(own in hook, f'{kit} keeps its own copy of the reader ({own})')
                with open(os.path.join(kits, kit, 'sbin', install)) as f:
                    self.assertIn("'common/t3_slot_count.py'", f.read())

    def test_a_copy_without_the_reader_counts_processes_and_says_why(self):
        copy = os.path.join(self.tmp, 'kit')                        # no common/t3_slot_count.py in it or next to it
        for part in ('bin', 'lib'):
            shutil.copytree(os.path.join(fx.KIT, part), os.path.join(copy, part))
        os.makedirs(os.path.join(copy, 'common'))
        shutil.copy(os.path.join(os.path.dirname(fx.KIT), 'common', 'machine_file.py'), os.path.join(copy, 'common'))
        self.t3({'used': 1, 'max': 6})
        r = fx.run_hook(HOOK, {'hook_event_name': 'UserPromptSubmit', 'session_id': 'orch-1'}, self.machine,
                        env=self.env, hook=os.path.join(copy, 'bin', HOOK))
        self.assertEqual((r.returncode, fx.answer(r)), (0, 'context'), r.stderr)
        self.assertIn("3/10 claude processes alive (T3's slot count not read: cannot load the kit's slot count "
                      'reader (ImportError))', json.loads(r.stdout)['hookSpecificOutput']['additionalContext'])

    def test_a_missing_pgrep_or_odd_input_never_breaks_a_call(self):
        os.unlink(os.path.join(self.bin, 'pgrep'))
        self.env['PATH'] = self.bin
        self.assert_passed(self.run_hook('Stop'))
        self.pgrep('not-a-number')
        self.assert_passed(self.run_hook('Stop'))
        for text in ('', 'not json', '[]'):
            with self.subTest(text):
                self.assert_passed(fx.run_hook(HOOK, text, self.machine, env=self.env))


if __name__ == '__main__':
    unittest.main()
