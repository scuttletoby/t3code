"""heartbeat.judge, the kit's decisions, with no clock, file or network: which reads count, when a supervisor
heartbeat is stale, when an episode starts and ends, and that it alerts once per episode.

  python3 -I -B fork-kit/heartbeat/tests/judge.test.py
"""
import os, sys, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, 'lib'))
from heartbeat import judge  # noqa: E402

READS = 3
BOOT = 'boot-a'


def run(state, problems, *, counts=True, now=1000.0, reads=READS):
    return judge.step(state, {'counts': counts, 'problems': list(problems), 'now': now}, reads)


def failing(state, n, *, start=1000.0, problem='no answer'):
    sends = []
    for i in range(n):
        state, to_send, _ = run(state, [problem], now=start + 60 * i)
        sends += to_send
    return state, sends


class Counts(unittest.TestCase):
    """Only reads taken while the machine stayed awake, in the same boot as the last one, count."""

    def test_first_read_ever_counts(self):
        self.assertTrue(judge.read_counts(judge.new_state(), BOOT, suspended=0.0))

    def test_same_boot_no_suspend_counts(self):
        state = judge.clocks(judge.new_state(), BOOT, 4.0)
        self.assertTrue(judge.read_counts(state, BOOT, suspended=4.0 + judge.SLEEP_SLACK))

    def test_a_suspend_since_the_last_read_does_not_count(self):
        state = judge.clocks(judge.new_state(), BOOT, 4.0)
        self.assertFalse(judge.read_counts(state, BOOT, suspended=4.0 + judge.SLEEP_SLACK + 0.5))

    def test_a_new_boot_does_not_count(self):
        state = judge.clocks(judge.new_state(), BOOT, 4.0)
        self.assertFalse(judge.read_counts(state, 'boot-b', suspended=0.0))


class Heartbeat(unittest.TestCase):
    """The supervisor's heartbeat file: absent passes (no supervisor yet); stale is older than its own interval by
    the wall clock AND unchanged for longer than that interval of awake time."""

    def test_absent_passes(self):
        ok, why, seen = judge.heartbeat_verdict(None, None, now_wall=5000.0, now_mono=100.0)
        self.assertTrue(ok)
        self.assertIsNone(seen)
        self.assertIn('absent', why)

    def test_unreadable_fails(self):
        ok, why, _ = judge.heartbeat_verdict({'bad': 'not JSON'}, None, now_wall=5000.0, now_mono=100.0)
        self.assertFalse(ok)
        self.assertIn('not JSON', why)

    def test_fresh_passes(self):
        hb = {'writtenAt': 4970.0, 'intervalSeconds': 60}
        ok, _, seen = judge.heartbeat_verdict(hb, None, now_wall=5000.0, now_mono=100.0)
        self.assertTrue(ok)
        self.assertEqual(seen, {'writtenAt': 4970.0, 'firstSeen': 100.0})

    def test_old_on_first_sight_is_not_stale_yet(self):
        """A heartbeat first seen old may be old because the machine slept: it gets one interval of awake time."""
        hb = {'writtenAt': 1000.0, 'intervalSeconds': 60}
        ok, _, seen = judge.heartbeat_verdict(hb, None, now_wall=5000.0, now_mono=100.0)
        self.assertTrue(ok)
        ok, why, _ = judge.heartbeat_verdict(hb, seen, now_wall=5060.0, now_mono=160.0)
        self.assertTrue(ok)
        ok, why, _ = judge.heartbeat_verdict(hb, seen, now_wall=5061.0, now_mono=161.0)
        self.assertFalse(ok)
        self.assertIn('60', why)

    def test_sleep_does_not_age_it(self):
        """Seen fresh, then the machine slept an hour: the wall age is large, the awake time is not."""
        hb = {'writtenAt': 4990.0, 'intervalSeconds': 60}
        _, _, seen = judge.heartbeat_verdict(hb, None, now_wall=5000.0, now_mono=100.0)
        ok, _, _ = judge.heartbeat_verdict(hb, seen, now_wall=8600.0, now_mono=130.0)
        self.assertTrue(ok)

    def test_a_new_write_resets_the_awake_clock(self):
        hb = {'writtenAt': 1000.0, 'intervalSeconds': 60}
        _, _, seen = judge.heartbeat_verdict(hb, None, now_wall=5000.0, now_mono=100.0)
        ok, _, seen = judge.heartbeat_verdict({'writtenAt': 5100.0, 'intervalSeconds': 60}, seen,
                                              now_wall=5200.0, now_mono=300.0)
        self.assertTrue(ok)
        self.assertEqual(seen, {'writtenAt': 5100.0, 'firstSeen': 300.0})


class Episodes(unittest.TestCase):

    def test_healthy_reads_send_nothing(self):
        state = judge.new_state()
        for i in range(10):
            state, to_send, _ = run(state, [], now=1000.0 + i)
            self.assertEqual(to_send, [])
        self.assertIsNone(state['episode'])

    def test_fewer_than_reads_failures_send_nothing(self):
        state, sends = failing(judge.new_state(), READS - 1)
        self.assertEqual(sends, [])
        for i in range(READS):
            state, to_send, _ = run(state, [], now=5000.0 + i)
        state, sends = failing(state, READS - 1)
        self.assertEqual(sends, [], 'reads good reads in a row start the count again')

    def test_failures_among_the_last_2x_reads_start_one_crash_loop_or_not(self):
        """A crash loop never fails `reads` in a row: down 2, up 1 still alerts (once); down 1, up 2 does not."""
        for pattern, alerts in (('FFG', 1), ('FGG', 0)):
            with self.subTest(pattern=pattern):
                state, sends = judge.new_state(), []
                for i, read in enumerate(pattern * 10):
                    state, to_send, _ = run(state, ['no answer'] if read == 'F' else [], now=1000.0 + 60 * i)
                    sends += to_send
                    for key, _ in to_send:
                        state = judge.sent(state, key, True)
                self.assertEqual(len(sends), alerts)
                if alerts:
                    self.assertIn('(3 of the last 4 reads failed)', sends[0][1])

    def test_reads_failures_in_a_row_alert_once_with_a_key(self):
        state, sends = failing(judge.new_state(), READS, problem='server did not answer')
        self.assertEqual(len(sends), 1)
        key, text = sends[0]
        self.assertEqual(key, state['episode']['key'])
        self.assertIn('server did not answer', text)
        self.assertIn('nothing was restarted', text.lower())
        state = judge.sent(state, key, True)
        state, more = failing(state, 20, start=9000.0)
        self.assertEqual(more, [], 'one alert per episode')

    def test_reads_that_do_not_count_neither_add_nor_reset(self):
        state, _ = failing(judge.new_state(), READS - 1)
        state, to_send, lines = run(state, ['no answer'], counts=False, now=3000.0)
        self.assertEqual(to_send, [])
        self.assertTrue(any('not counted' in line for line in lines))
        state, to_send, _ = run(state, ['no answer'], now=3060.0)
        self.assertEqual(len(to_send), 1)

    def test_a_failed_send_is_tried_again_a_bounded_number_of_times(self):
        state, sends = failing(judge.new_state(), READS)
        key = sends[0][0]
        tries = 1
        state = judge.sent(state, key, False)
        while True:
            state, to_send, _ = run(state, ['no answer'], now=9000.0 + tries)
            if not to_send:
                break
            self.assertEqual(to_send[0][0], key)
            state = judge.sent(state, key, False)
            tries += 1
        self.assertEqual(tries, judge.MAX_TRIES)

    def test_restart_flapping_is_one_episode(self):
        """A server restarting over and over: one good read between failures does not end the episode."""
        state, sends = failing(judge.new_state(), READS)
        state = judge.sent(state, sends[0][0], True)
        for i in range(10):
            state, to_send, _ = run(state, [], now=5000.0 + 120 * i)
            self.assertEqual(to_send, [])
            state, to_send, _ = run(state, ['no answer'], now=5060.0 + 120 * i)
            self.assertEqual(to_send, [])
        self.assertIsNotNone(state['episode'])

    def test_reads_good_reads_end_the_episode_and_a_new_one_alerts_again(self):
        state, sends = failing(judge.new_state(), READS)
        first = sends[0][0]
        state = judge.sent(state, first, True)
        lines = []
        for i in range(READS):
            state, to_send, said = run(state, [], now=5000.0 + 60 * i)
            lines += said
            self.assertEqual(to_send, [])
        self.assertIsNone(state['episode'])
        self.assertTrue(any('recovered' in line for line in lines))
        state, sends = failing(state, READS, start=20000.0)
        self.assertEqual(len(sends), 1)
        self.assertNotEqual(sends[0][0], first)

    def test_a_late_result_for_another_key_changes_nothing(self):
        state, sends = failing(judge.new_state(), READS)
        self.assertEqual(judge.sent(state, 'other-key', True), state)


class OwnerEvents(unittest.TestCase):
    """The supervisor's owner events: each key sent once, tried at most MAX_TRIES times, forgotten once handled."""

    def test_each_key_once_retried_on_failure_and_forgotten_once_gone(self):
        a, b = {'key': 'a', 'text': 'A'}, {'key': 'b', 'text': 'B'}
        told, to_send = judge.owner_step({}, [a])
        self.assertEqual(to_send, [('a', 'A')])
        for _ in range(judge.MAX_TRIES):
            told = judge.owner_sent(told, 'a', False)
        self.assertEqual(judge.owner_step(told, [a])[1], [])
        told, to_send = judge.owner_step(judge.owner_sent({}, 'a', True), [a, b])
        self.assertEqual(to_send, [('b', 'B')])
        told, to_send = judge.owner_step(told, [b])
        self.assertEqual(set(told), set())
        self.assertEqual(to_send, [('b', 'B')])


if __name__ == '__main__':
    unittest.main()
