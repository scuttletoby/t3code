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
                    self.assertEqual(self.state(), p.SETTLING)
                    self.report(r, 'free', 120)
                self.assertEqual(self.state(), state)

    def test_locked_free_must_settle_and_a_game_restarts_the_wait(self):
        r = self.receiver()
        for _ in range(2):
            r.line(self.line('in use', why='GameProcess'))
            for _ in range(8):
                r.line(self.line('free', why='Locked'))
                self.assertEqual(self.state(), p.SETTLING)
                self.c.tick(15)
        r.line(self.line('free', why='Locked'))
        with open(self.path) as f:
            rec = json.load(f)
        self.assertEqual(p.meaning(rec, self.c.wall, self.c.boot, self.c.id), (p.FREE, 'Locked'))

    def test_free_at_once_but_for_the_settle_time_after_a_real_use(self):
        r = self.receiver()
        for state in ('free', 'unknown', 'free'):              # nothing was open: no wait
            self.report(r, state)
            self.assertEqual(self.state(), state)
        for _ in range(2):                                     # a restart of the game does not flip it back
            self.report(r, 'in use')
            self.assertEqual(self.state(), p.IN_USE)
            self.report(r, 'free', 105)
            self.assertEqual(self.state(), p.SETTLING)
        self.report(r, 'unknown')                              # nor does a moment without an answer end the wait
        self.report(r, 'free')
        self.assertEqual(self.state(), p.SETTLING)
        self.report(r, 'free', 15)
        self.assertEqual(self.state(), p.FREE)

    def test_a_new_connection_is_no_use_and_hides_none(self):
        breaks = {
            'the reporter ended': lambda r: r.end(),
            'the receiver was killed': lambda r: None,
            'the link was gone for longer than a record holds': lambda r: self.c.tick(75),
            'the receiver\'s machine started again': lambda r: (setattr(self.c, 'id', self.c.id + '+'),
                                                                setattr(self.c, 'boot', 20.0)),
        }
        for what, broke in breaks.items():
            with self.subTest(what):
                r = self.receiver()
                self.report(r, 'free', 150)
                broke(r)
                r = self.receiver()
                self.report(r, 'free')
                self.assertEqual(self.state(), p.FREE)
                self.report(r, 'in use')
                broke(r)
                r = self.receiver()
                self.report(r, 'free', 30)
                self.assertEqual(self.state(), p.SETTLING)
                self.report(r, 'free', 90)
                self.assertEqual(self.state(), p.FREE)

    def test_a_late_in_use_still_starts_the_wait(self):
        r = self.receiver()
        self.report(r, 'free')
        self.c.lag = 30
        r.line(self.line('in use'))
        self.assertEqual(self.state(), p.UNKNOWN)              # it says nothing of now
        self.c.lag = 0
        self.report(r, 'free')
        self.assertEqual(self.state(), p.SETTLING)

    def test_records_of_before_used_at_and_readers_that_know_only_free_since(self):
        def old(**more):
            with open(self.path, 'w') as f:
                json.dump({'v': 1, 'state': 'free', 'why': None, 'wall': self.c.wall, 'boot': self.c.boot,
                           'bootId': self.c.id, 'freeSince': None, 'settle': 120, 'stale': 60, 'connection': 'old', **more}, f)
        # what the record says to a new reader, and once a new receiver takes over from it
        for more, says, then in ((dict(freeSince=self.c.boot - 30), p.SETTLING, p.SETTLING),
                                 (dict(freeSince=self.c.boot - 130), p.FREE, p.FREE),
                                 (dict(state='in use'), p.IN_USE, p.SETTLING), (dict(state='unknown'), p.UNKNOWN, p.FREE),
                                 ({}, p.UNKNOWN, p.FREE), (dict(freeSince=self.c.boot + 9), p.UNKNOWN, p.SETTLING)):
            with self.subTest(more):
                old(**more)
                self.assertEqual(self.state(), says)
                self.report(self.receiver(), 'free')
                self.assertEqual(self.state(), then)

        def free_for():             # an old reader says free from 120 s on, in use before
            with open(self.path) as f:
                return self.c.boot - json.load(f)['freeSince']
        os.unlink(self.path)
        r = self.receiver()
        self.report(r, 'free')
        self.assertGreaterEqual(free_for(), 120)
        self.report(r, 'in use')
        self.report(r, 'free', 15)
        self.assertEqual(free_for(), 15)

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
            'a record of another shape': lambda: record(usedAt='x'),
            'a use from later than its report': lambda: record(usedAt=self.c.boot + 9),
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
        up = 0
        for rate in (1.0002, 1.05, 0.95):        # the same connection, a day at each rate
            with self.subTest(rate=rate):
                for _ in range(4 * 60 * 24):
                    up += 15000
                    self.c.tick(15 * rate)
                    self.assertFalse(r.late(up, self.c.boot))
                # A ten-minute stall. Even the penultimate line is old. The last is current.
                self.c.tick(600 * rate)
                for remaining in reversed(range(40)):
                    up += 15000
                    self.assertEqual(r.late(up, self.c.boot), remaining > 0, remaining)

    def test_fresh_reports_recover_after_sleep_without_reconnecting(self):
        r = self.receiver()
        r.line(self.line('free', up=0))
        self.c.tick(3600)
        self.c.wall -= 7200
        # A buffered report before sleep, then two from after it. The link still has a backlog.
        for up in (15000, 3540000, 3555000):
            r.line(self.line('free', up=up))
            self.assertEqual(self.state(), p.UNKNOWN)
        # The clocks disagree by 30 s about the sleep. Regular reports must clear that error.
        for up in range(3570000, 3660000, 15000):
            r.line(self.line('free', up=up))
            self.c.tick(15)
        self.assertEqual(self.state(), p.FREE)

    def test_the_newest_connection_owns_the_record(self):
        old, new = self.receiver(), self.receiver()
        self.report(old, 'free', 150)
        self.report(new, 'in use')
        self.assertFalse(old.line(self.line('free')))         # a half-open link that wakes up again
        old.end()
        self.assertEqual(self.state(), p.IN_USE)
        os.unlink(self.path)                                   # removed by hand: written again, with what it knew
        self.report(new, 'free')
        self.assertEqual(self.state(), p.SETTLING)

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
            say(b'free', (5, 'settling'))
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
        self.assertEqual(told, [p.FREE, p.UNKNOWN])


if __name__ == '__main__':
    unittest.main(verbosity=2)
