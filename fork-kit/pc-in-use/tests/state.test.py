"""The state of a shared PC as its readers get it: common/pc_in_use.py and bin/pc-in-use, with a faked reporter.

  python3 -I -B fork-kit/pc-in-use/tests/state.test.py
"""
import io, json, os, shutil, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common'))
import pc_in_use as p  # noqa: E402

CLI = [sys.executable, '-I', '-B', os.path.join(KIT, 'bin', 'pc-in-use')]


class Clock:
    """The reader's machine: its wall clock and the time since its boot. `lag`: how long a line takes to come."""
    def __init__(self):
        self.wall, self.boot, self.id, self.lag = 1_800_000_000.0, 5000.0, 'boot-1', 0

    def tick(self, s):
        self.wall += s
        self.boot += s


class State(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='pc-in-use-test-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, 'desk.json')
        self.c = Clock()

    def receiver(self):
        return p.Receiver(self.path, 120, 60, lambda: self.c.wall, lambda: self.c.boot, lambda: self.c.id)

    def line(self, state, **more):
        return json.dumps({'v': 1, 'state': state, 'up': (self.c.boot - self.c.lag) * 1000 + 77, **more})

    def report(self, r, state, seconds=0):
        """The reporter says state now, and every 15 s for that long."""
        self.assertTrue(r.line(self.line(state)))
        for _ in range(seconds // 15):
            self.c.tick(15)
            self.assertTrue(r.line(self.line(state)))

    def state(self):
        return p.read(self.path, lambda: self.c.wall, lambda: self.c.boot, lambda: self.c.id)[0]

    def test_rule_reaches_the_record_and_reader(self):
        r = self.receiver()
        for state, why in [('in use', 'GameWindow'), ('unknown', 'Unreadable')]:
            r.line(self.line(state, why=why))
            with open(self.path) as f:
                rec = json.load(f)
            self.assertEqual(rec['why'], why)
            self.assertEqual(p.meaning(rec, self.c.wall, self.c.boot, self.c.id), (state, why))

    def test_unknown_or_missing_rule_never_changes_state_or_copies_arbitrary_text(self):
        r = self.receiver()
        for extra in ({}, {'why': 'private.exe'}, {'why': ['private.exe']}):
            for state in ('in use', 'unknown', 'free'):
                r.line(self.line(state, **extra))
                with open(self.path) as f:
                    rec = json.load(f)
                self.assertIsNone(rec['why'])
                self.assertEqual(rec['state'], state)
                if state == 'free':
                    self.report(r, 'free', 120)
                self.assertEqual(self.state(), state)

    def test_locked_free_must_settle_and_a_game_restarts_the_wait(self):
        r = self.receiver()
        for attempt in range(2):
            for _ in range(8):
                r.line(self.line('free', why='Locked'))
                self.assertEqual(self.state(), p.IN_USE)
                self.c.tick(15)
            if attempt == 0:
                r.line(self.line('in use', why='GameProcess'))
        r.line(self.line('free', why='Locked'))
        with open(self.path) as f:
            rec = json.load(f)
        self.assertEqual(p.meaning(rec, self.c.wall, self.c.boot, self.c.id), (p.FREE, 'Locked'))

    def test_free_only_after_the_settle_time_without_a_gap(self):
        r = self.receiver()
        self.report(r, 'free', 105)
        self.assertEqual(self.state(), p.IN_USE)
        self.report(r, 'free', 15)
        self.assertEqual(self.state(), p.FREE)
        self.report(r, 'in use')                 # at once, and a restart of the game does not flip it back
        self.assertEqual(self.state(), p.IN_USE)
        self.report(r, 'free', 90)
        self.report(r, 'in use')
        self.report(r, 'free', 105)
        self.assertEqual(self.state(), p.IN_USE)
        self.report(r, 'free', 15)
        self.assertEqual(self.state(), p.FREE)
        self.c.tick(61)                          # a gap in the reports starts the wait again
        self.report(r, 'free', 15)
        self.assertEqual(self.state(), p.IN_USE)

    def test_whatever_nobody_can_tell_is_unknown(self):
        self.assertEqual(self.state(), p.UNKNOWN)            # no report yet
        r = self.receiver()

        def fresh():
            self.report(r, 'free', 150)
            self.assertEqual(self.state(), p.FREE)

        def record(**more):
            with open(self.path) as f:
                rec = json.load(f)
            with open(self.path, 'w') as f:
                json.dump({**rec, **more}, f)
        cases = {
            'an old report': lambda: self.c.tick(61),
            'the PC cannot tell': lambda: r.line(self.line('unknown')),
            'the wall clock jumped forward': lambda: setattr(self.c, 'wall', self.c.wall + 3600),
            'the wall clock jumped back': lambda: setattr(self.c, 'wall', self.c.wall - 3600),
            'this machine started again': lambda: setattr(self.c, 'id', 'boot-2'),
            'a report from later than now': lambda: record(boot=self.c.boot + 100),
            'an empty record': lambda: open(self.path, 'w').close(),
            'a record of another shape': lambda: record(freeSince=None),
            'a later version': lambda: record(v=2),
            'a line that is no report': lambda: r.line('{"v": 1, "state": "off", "up": 5}'),
            'half a line': lambda: r.line('{"v": 1, "sta'),
            'a line without its time': lambda: r.line('{"v": 1, "state": "free"}'),
            'a line that came late': lambda: (setattr(self.c, 'lag', 30), r.line(self.line('free'))),
            'the reporter ended': lambda: r.end(),
        }
        for what, spoil in cases.items():
            with self.subTest(what):
                fresh()
                spoil()
                self.assertEqual(self.state(), p.UNKNOWN)
                self.c.id, self.c.lag = 'boot-1', 0
                r = self.receiver()

    def test_clocks_that_drift_apart_are_not_a_late_report(self):
        r = self.receiver()
        for _ in range(4 * 60 * 24 * 3):          # 3 days, the PC's clock 200 ppm slow: 52 s behind at the end
            self.c.tick(15)
            self.c.lag += 15 * 200e-6
            self.assertFalse(r.late((self.c.boot - self.c.lag) * 1000, self.c.boot))
        self.c.lag += 30                          # and a late one is still seen
        self.assertTrue(r.late((self.c.boot - self.c.lag) * 1000, self.c.boot))

    def test_the_newest_connection_owns_the_record(self):
        old, new = self.receiver(), self.receiver()
        self.report(old, 'free', 150)
        self.report(new, 'in use')
        self.assertFalse(old.line(self.line('free')))         # a half-open link that wakes up again
        old.end()
        self.assertEqual(self.state(), p.IN_USE)
        os.unlink(self.path)                                   # removed by hand: written again
        self.report(new, 'in use')
        self.assertEqual(self.state(), p.IN_USE)

    def test_the_command_from_a_pipe_to_its_exit_codes(self):
        def state():
            r = subprocess.run([*CLI, 'state', 'desk', '--dir', self.dir], capture_output=True, text=True)
            return r.returncode, r.stdout.split('\t')[0]
        self.assertEqual(state(), (4, 'unknown'))
        up = int(p.boot_clock() * 1000)
        with subprocess.Popen([*CLI, 'receive', 'desk', '--dir', self.dir, '--settle', '1'], stdin=subprocess.PIPE) as c:
            def say(word, want):
                c.stdin.write(b'{"v":1,"state":"%s","up":%d}\n' % (word, up + int(time.monotonic() * 1000) - began))
                c.stdin.flush()
                end = time.monotonic() + 10
                while (got := state()) != want and time.monotonic() < end:
                    time.sleep(0.05)
                self.assertEqual(got, want)
            began = int(time.monotonic() * 1000)
            say(b'in use', (3, 'in use'))
            say(b'free', (0, 'free'))
            c.kill()                                            # no goodbye: the record goes old, nothing else says so
        with open(self.path) as f:
            rec = json.load(f)
        self.assertEqual(p.meaning(rec, rec['wall'] + 61, rec['boot'] + 61, rec['bootId'])[0], p.UNKNOWN)
        r = subprocess.run([*CLI, 'receive', '../desk', '--dir', self.dir], input=b'', capture_output=True)
        self.assertEqual(r.returncode, 2)
        with open(self.path) as f:
            self.assertFalse({'title', 'program'} & set(json.load(f)))

    def test_the_end_of_the_connection_is_written_and_told(self):
        told = []
        p.receive(io.BytesIO((self.line('free') + '\n\n').encode()), self.receiver(), lambda: told.append(self.state()))
        self.assertEqual(told, [p.IN_USE, p.UNKNOWN])


if __name__ == '__main__':
    unittest.main(verbosity=2)
