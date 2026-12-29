"""turn-end-guard's watchdog in a fake home: the wait list a JSON file read by cat, T3 a fake client (its HTTP route
is common/t3_api.py's, tested in fork-kit/common/tests/t3_api.test.py). No network, no T3.

  python3 -I -B fork-kit/turn-end-guard/tests/watchdog.test.py
"""
import fcntl, io, json, os, shutil, subprocess, sys, tempfile, time, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(KIT, 'bin', 'turn-end-guard')
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import guard_env  # noqa: E402,F401
sys.path[:0] = [os.path.join(KIT, 'lib'), os.path.join(os.path.dirname(KIT), 'common')]
from turn_end_guard import guard, watchdog  # noqa: E402
import t3_api  # noqa: E402

THREAD, OTHER = 'thread-orch-1', 'thread-orch-2'
NOW = time.time()


def iso(t):
    return watchdog.stamp(t)


class FakeClient:
    def __init__(self):
        self.sent, self.answer = [], {'state': 'sent'}

    def notify(self, thread, request_id, text):
        if isinstance(self.answer, Exception):
            raise self.answer
        self.sent.append((thread, request_id, text))
        return self.answer


class Watchdog(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='tegw-')
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = os.path.join(self.root, 'home')
        self.env = {'HOME': self.home, 'PATH': '/usr/bin:/bin'}
        self.paths = guard.Paths(self.env)
        os.makedirs(os.path.dirname(self.paths.config))
        self.waits_file = os.path.join(self.root, 'waits.json')
        self.client = FakeClient()
        self.config()
        self.waits([])

    def config(self, **extra):
        cfg = dict({'version': 1, 'threads': {THREAD: 'proj', OTHER: 'proj'},
                    'projects': {'proj': {'waitListCommand': ['cat', self.waits_file]}}}, **extra)
        with open(self.paths.config, 'w') as f:
            json.dump(cfg, f)

    def waits(self, records):
        with open(self.waits_file, 'w') as f:
            json.dump({'version': 1, 'waits': records}, f)

    def ledger(self, text, thread=THREAD):
        os.makedirs(self.paths.state, exist_ok=True)
        with open(self.paths.ledger(thread), 'w') as f:
            f.write(text)

    def wait(self, wid, state='thread_stopped', thread=THREAD, ended=NOW - 600, **extra):
        w = {'id': wid, 'threadId': thread, 'kind': 'pr', 'spec': {'number': 7}, 'state': state,
             'createdAt': iso(NOW - 3600)}
        if ended is not None and state not in guard.LIVE_WAIT_STATES:      # None: an older T3's undated record
            w.update(endedAt=iso(ended), result={'outcome': 'passed', 'detail': '', 'at': iso(ended)})
        return dict(w, **extra)

    def run_once(self, now=NOW, **kw):
        return watchdog.run(self.paths, client=self.client, now=now, **kw)

    # -- the brief's core case ---------------------------------------------------------------------------------------

    def test_a_wait_that_ended_after_the_turn_wakes_its_thread_once(self):
        self.ledger('- [ ] merge #7 when green | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        code, log = self.run_once()
        self.assertEqual(code, 0, log)
        (thread, rid, text), = self.client.sent
        self.assertEqual(thread, THREAD)
        self.assertIn('wait w_aaaaaaaaaa (pr #7) ended thread_stopped: passed', text)
        self.assertIn('ledger line "merge #7 when green"', text)
        self.assertLessEqual(len(text), t3_api.NOTIFY_MAX)
        self.assertEqual(self.run_once(now=NOW + 120)[0], 0)
        self.assertEqual(len(self.client.sent), 1, 'never twice for the same wait end')
        self.waits([self.wait('w_aaaaaaaaaa', ended=NOW - 60)])      # ended again (re-armed under the same id)
        self.run_once(now=NOW + 240)
        self.assertEqual(len(self.client.sent), 2, 'a new end is a new wake')

    def test_waits_that_woke_the_thread_or_are_seen_to_are_left_alone(self):
        self.ledger('- [x] w_ffffffffff re-armed as w_gggggggggg\n- [ ] x | wake: wait:w_bbbbbbbbbb\n'
                    '- [ ] y | wake: wait:w_cccccccccc\n')
        self.waits([self.wait('w_bbbbbbbbbb', 'delivered'), self.wait('w_cccccccccc', 'waiting'),
                    self.wait('w_dddddddddd', 'cancelled'),
                    self.wait('w_eeeeeeeeee', ended=NOW - 25 * 3600),          # older than silentEndHours
                    self.wait('w_ffffffffff'),                                 # named by a closed line
                    self.wait('w_hhhhhhhhhh', thread='someone-else'),          # not a registered thread's
                    self.wait('w_iiiiiiiiii', ended=None)])     # an older T3's undated record
        code, log = self.run_once()
        self.assertEqual((code, self.client.sent), (0, []), log)
        with open(self.paths.ledger(THREAD), 'a') as f:
            f.write('- [x] old work\n' * 20000)
        self.assertIsNone(guard.archive.compact(self.paths.ledger(THREAD)))
        code, log = self.run_once()
        self.assertEqual((code, self.client.sent), (0, []), log)

    def test_a_wait_of_the_thread_no_ledger_line_names_wakes_it_too(self):
        self.waits([self.wait('w_aaaaaaaaaa', 'dropped', thread=OTHER)])
        self.run_once()
        (thread, _rid, text), = self.client.sent
        self.assertEqual(thread, OTHER)
        self.assertIn('ended dropped', text)

    def test_every_wait_source_of_a_project_is_watched(self):
        other = os.path.join(self.root, 'skyrpg-waits.json')
        with open(other, 'w') as f:
            json.dump({'waits': [{'id': 'aaaaaaaaaaaa', 'status': 'done', 'thread': THREAD, 'result': 'stalled',
                                  'event': ['ci', 'pr', '9'], 'done_at': NOW - 60},
                                 {'id': 'bbbbbbbbbbbb', 'status': 'stalled', 'thread': OTHER,
                                  'event': ['ci', 'pr', '9'], 'endedAt': iso(NOW - 60)}]}, f)
        self.config(projects={'proj': {'waitListCommand': [['cat', self.waits_file], ['cat', other]]}})
        self.waits([self.wait('w_aaaaaaaaaa')])
        code, log = self.run_once()
        self.assertEqual(code, 0, log)
        sent = {t: x for t, _r, x in self.client.sent}
        self.assertEqual(set(sent), {THREAD, OTHER}, log)
        self.assertIn('w_aaaaaaaaaa', sent[THREAD])
        self.assertNotIn('aaaaaaaaaaaa', sent[THREAD], 'a done record without endedAt is never a silent end')
        self.assertIn('wait bbbbbbbbbbbb (ci pr 9) ended stalled', sent[OTHER])

    def test_a_thread_in_a_running_turn_is_woken_only_once_it_is_idle(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        transcript = os.path.join(self.root, 't.jsonl')
        with open(transcript, 'w') as f:
            f.write('{}\n')
        with open(self.paths.stop_record(THREAD), 'w') as f:
            json.dump({'at': time.time() - 60, 'session': 's1', 'transcript': transcript}, f)
        code, log = self.run_once()
        self.assertEqual((code, self.client.sent), (0, []))
        self.assertIn('a turn is running', ' '.join(log))
        with open(self.paths.stop_record(THREAD), 'w') as f:                 # the turn ended since
            json.dump({'at': time.time(), 'session': 's1', 'transcript': transcript}, f)
        self.run_once()
        self.assertEqual(len(self.client.sent), 1)

    def test_a_turn_that_ended_without_a_let_through_stop_is_woken_once_its_transcript_is_quiet(self):
        # Esc, a usage limit, an API error (StopFailure, not Stop), a kill or a guard crash: the transcript was
        # written after the last stop record, and no later record comes
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        transcript = os.path.join(self.root, 't.jsonl')
        with open(transcript, 'w') as f:
            f.write('{}\n')
        os.utime(transcript, (NOW - 3 * 3600 + 60, NOW - 3 * 3600 + 60))
        with open(self.paths.stop_record(THREAD), 'w') as f:
            json.dump({'at': NOW - 3 * 3600, 'session': 's1', 'transcript': transcript}, f)
        code, log = self.run_once()
        self.assertEqual((code, len(self.client.sent)), (0, 1), log)
        os.utime(transcript, (NOW - 14 * 60, NOW - 14 * 60))     # written 14 min ago: still taken as running
        self.waits([self.wait('w_aaaaaaaaaa', ended=NOW - 30)])
        code, log = self.run_once()
        self.assertEqual(len(self.client.sent), 1, log)
        self.assertIn('a turn is running', ' '.join(log))
        self.config(watchdog={'busyMinutes': 10})                 # the window is the config's
        self.run_once()
        self.assertEqual(len(self.client.sent), 2)

    # -- T3 down, a deleted thread, a refusal --------------------------------------------------------------------

    def test_t3_down_or_no_slot_is_tried_again_with_the_same_request_id(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        self.client.answer = t3_api.ApiError('POST /api/fork/delegate/notify: connection refused', transient=True)
        code, log = self.run_once()
        self.assertEqual(code, 0, 'T3 not reached is no fault of this unit: the next run sends it')
        self.assertIn(f'{THREAD}: not sent (POST /api/fork/delegate/notify: connection refused)', ' '.join(log))
        with open(self.paths.watchdog()) as f:
            self.assertEqual([v['result'] for v in json.load(f)['woken'].values()], ['sending'])
        self.client.answer = {'state': 'refused', 'code': 'slots_full', 'message': 'no slot'}
        code, log = self.run_once(now=NOW + 120)
        self.assertEqual(code, 0, 'no free slot is no fault: no failed unit every 2 minutes')
        self.assertIn('no agent slot free', ' '.join(log))
        self.client.answer = {'state': 'sent'}
        self.assertEqual(self.run_once(now=NOW + 240)[0], 0)
        rids = [rid for _t, rid, _x in self.client.sent]                  # the slots_full try and the sent one
        self.assertEqual((len(rids), len(set(rids))), (2, 1), 'every try is the same message to T3')
        self.run_once(now=NOW + 360)
        self.assertEqual(len(self.client.sent), 2, 'sent once it got through, then never again')

    def test_a_wake_not_delivered_for_45_minutes_is_escalated_once_and_fails_the_run(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        self.client.answer = {'state': 'refused', 'code': 'slots_full', 'message': 'no slot'}
        self.assertEqual(self.run_once()[0], 0)
        self.assertEqual(self.run_once(now=NOW + 44 * 60)[0], 0, 'a short wait for a slot is no fault')
        self.assertFalse(os.path.exists(self.paths.escalations()))
        for n in range(2):
            code, log = self.run_once(now=NOW + (46 + 2 * n) * 60)
            self.assertEqual(code, 1, 'no slot for so long: any dispatch error looks like this')
            self.assertIn(f'{THREAD}: a wake has not been delivered for {46 + 2 * n} min', ' '.join(log))
        with open(self.paths.escalations()) as f:
            self.assertEqual(f.read().count('watchdog: a wake not delivered for 46 min'), 1, 'escalated once')
        warns = guard.watchdog_status(self.paths, self.env, NOW + 48 * 60)['warnings']
        self.assertTrue(any(f'a watchdog wake for {THREAD} has not been delivered' in w for w in warns), warns)
        self.client.answer = {'state': 'sent'}
        self.assertEqual(self.run_once(now=NOW + 50 * 60)[0], 0)
        warns = guard.watchdog_status(self.paths, self.env, NOW + 50 * 60)['warnings']
        self.assertFalse(any('has not been delivered' in w for w in warns), warns)
        self.assertEqual(len({rid for _t, rid, _x in self.client.sent}), 1, 'the same message every time')

    def test_t3_not_reached_for_long_is_escalated_once_and_never_fails_the_run(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        self.client.answer = t3_api.ApiError('HTTP 503', transient=True)
        for mins in (0, 46, 48):
            self.assertEqual(self.run_once(now=NOW + mins * 60)[0], 0)
        with open(self.paths.escalations()) as f:
            self.assertEqual(f.read().count('watchdog: a wake not delivered for 46 min'), 1)

    def test_an_error_that_a_retry_does_not_mend_fails_the_run(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        self.client.answer = t3_api.ApiError('token file /x is empty')
        code, log = self.run_once()
        self.assertEqual(code, 1)
        self.assertIn('not sent (token file /x is empty)', ' '.join(log))

    def test_an_error_nobody_foresaw_prints_the_lines_so_far_and_its_reason(self):
        self.config(watchdog={'typo': 1})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(guard, 'check_project', side_effect=RuntimeError('first\nsecond')), \
                mock.patch.object(sys, 'stdout', out), mock.patch.object(sys, 'stderr', err):
            self.assertEqual(watchdog.main([], self.env), 1)
        self.assertEqual(out.getvalue(), '')
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn('unknown key(s) typo', lines[0])
        self.assertRegex(lines[1], r'^turn-end-guard watchdog: failed \(RuntimeError: first second\) at \w+\.py:\d+')

    def test_a_deleted_thread_is_not_tried_again_and_is_logged(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa', 'thread_gone')])
        self.client.answer = {'state': 'refused', 'code': 'parent_missing', 'message': 'gone'}
        self.assertEqual(self.run_once()[0], 0)
        self.run_once(now=NOW + 120)
        self.assertEqual(len(self.client.sent), 1)
        with open(self.paths.escalations()) as f:
            self.assertIn('watchdog: gone: parent_missing', f.read())

    # -- state: run again, stopped half-way, old or empty --------------------------------------------------------

    def test_no_config_or_a_broken_one(self):
        os.unlink(self.paths.config)
        self.assertEqual(self.run_once(), (0, [f'no {self.paths.config}: no thread is registered']))
        self.assertFalse(os.path.exists(self.paths.state), 'nothing written without a config')
        with open(self.paths.config, 'w') as f:
            f.write('{"version": 1, "threads": [')
        code, log = self.run_once()
        self.assertEqual(code, 2)
        self.assertIn('cannot be used', log[-1])
        self.config(watchdog={'timeoutSeconds': 1, 'typo': 1})
        code, log = self.run_once()
        self.assertEqual(code, 0)
        self.assertIn('unknown key(s) typo', ' '.join(log))
        self.assertIn('"timeoutSeconds" must be a number from 5 to 120', ' '.join(log))

    def test_a_broken_state_is_set_aside_and_a_newer_one_refused(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        self.run_once()
        with open(self.paths.watchdog(), 'w') as f:
            f.write('{"version": 1, "woken": [')                           # cut by a crash of something else
        code, log = self.run_once(now=NOW + 120)
        self.assertEqual(code, 0, log)
        self.assertTrue(os.path.exists(self.paths.watchdog() + '.broken'))
        self.assertEqual(len(self.client.sent), 2, 'a repeat, never a silence')
        with open(self.paths.watchdog(), 'w') as f:
            json.dump({'version': 2, 'woken': {}}, f)
        code, log = self.run_once(now=NOW + 240)
        self.assertEqual(code, 2)
        self.assertIn('newer than this kit', log[-1])
        with open(self.paths.watchdog()) as f:
            self.assertEqual(json.load(f)['version'], 2, 'left as it is')

    def test_a_ledger_that_cannot_be_read_holds_back_only_its_own_thread(self):
        os.makedirs(self.paths.ledger(THREAD))                               # a folder: open() fails on it
        self.waits([self.wait('w_aaaaaaaaaa'), self.wait('w_bbbbbbbbbb', thread=OTHER)])
        code, log = self.run_once()
        self.assertEqual(code, 1)
        self.assertIn(f'{THREAD}: its ledger or waits cannot be used (IsADirectoryError', ' '.join(log))
        self.assertEqual([t for t, _r, _x in self.client.sent], [OTHER])

    def test_a_kept_wake_without_a_time_is_dropped_and_sent_once_more(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        self.run_once()
        with open(self.paths.watchdog()) as f:
            (key, _v), = json.load(f)['woken'].items()
        for at in ({}, {'at': None}, {'at': 'yesterday'}):
            self.client.sent = []
            with open(self.paths.watchdog(), 'w') as f:
                json.dump({'version': 1, 'woken': {key: dict(at, result='sending', rid='r', text='t')}}, f)
            for n in (1, 2):
                self.assertEqual(self.run_once(now=NOW + 120 * n)[0], 0)
            self.assertEqual(len(self.client.sent), 1, 'a repeat, and then never again')

    def test_a_run_stopped_after_the_send_sends_the_same_message_again(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        real, calls = watchdog.save_state, []

        def crash(*a):
            calls.append(1)
            if len(calls) == 2:                 # the first write is the "sending" mark, before the send
                raise KeyboardInterrupt('killed between the send and the write')
            real(*a)
        watchdog.save_state = crash
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.run_once()
        finally:
            watchdog.save_state = real
        self.run_once(now=NOW + 120)
        (_, r1, t1), (_, r2, t2) = self.client.sent
        self.assertEqual((r1, t1), (r2, t2), 'T3 takes the same request id as the same message')

    def test_one_run_at_a_time_and_a_dry_run_changes_nothing(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        r = subprocess.run([sys.executable, '-I', '-B', HOOK, 'watchdog', '--dry-run'], capture_output=True,
                           text=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f'{THREAD}: would send: [turn-end-guard]', r.stdout)
        self.assertFalse(os.path.exists(self.paths.watchdog()))
        fd = os.open(os.path.join(self.paths.state, 'watchdog.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.assertEqual(self.run_once(), (0, ['another watchdog run is going: this one ends']))
        self.assertEqual(self.client.sent, [])

    def test_a_nonzero_exit_with_a_wait_list_serves_both_the_hook_and_watchdog(self):
        cmd = ['sh', '-c', 'cat "$1"; exit 4', 'list', self.waits_file]
        self.config(projects={'proj': {'waitListCommand': cmd}})
        records = [self.wait('w_aaaaaaaaaa')]
        self.waits(records)
        self.assertEqual(guard.wait_records({'waitListCommand': [cmd]}), (records, None))
        code, log = self.run_once()
        self.assertEqual(code, 0, log)
        self.assertEqual(len(self.client.sent), 1)
        self.assertEqual(watchdog.read_strikes(self.paths), ({}, {}))

    def test_stuck_delivery_is_a_fault_without_a_read_failure_or_a_second_sender(self):
        self.waits([{'id': 'w_aaaaaaaaaa', 'thread': THREAD, 'status': 'firing',
                     'fired_at': NOW, 'last_error': 'slots_full'}])
        self.assertEqual(self.run_once(now=NOW + 60)[0], 0)
        code, log = self.run_once(now=NOW + 900)
        self.assertEqual(code, 1, log)
        self.assertIn(f'{THREAD}: wait w_aaaaaaaaaa delivery pending for 900 s, last error: slots_full', log)
        self.assertEqual(watchdog.read_strikes(self.paths), ({}, {}))
        self.assertEqual(self.client.sent, [])
        self.waits([])
        self.assertEqual(self.run_once(now=NOW + 960)[0], 0)

    def test_a_wait_list_that_fails_is_said_and_tried_again(self):
        cmd = ['sh', '-c', 'echo {} ; exit 4']
        self.config(projects={'proj': {'waitListCommand': cmd}})
        code, log = self.run_once()                 # one failed list (a timeout on a loaded disk) is no fault yet
        self.assertEqual(code, 0)
        self.assertIn('waits not read', log[0])
        self.assertIn('failed (1 of 3 with no good read between', ' '.join(log))
        self.assertEqual([self.run_once()[0] for _ in range(2)], [0, 1])     # the third in a row is
        self.waits([])                               # a run that reads the list sets the count back
        self.config(projects={'proj': {'waitListCommand': ['cat', self.waits_file]}})
        self.run_once()
        self.assertEqual(watchdog.read_strikes(self.paths), ({}, {}))
        with open(watchdog.strikes_path(self.paths), 'w') as f:
            f.write('{broken')                       # broken or old state: counts from 0
        self.assertEqual(watchdog.read_strikes(self.paths), ({}, {}))

    def test_a_source_that_hangs_is_a_warning_first_and_a_fault_after_the_stretch(self):
        hangs = {'proj': {'waitListCommand': ['sleep', '30']}}
        self.config(projects=hangs)
        stretch = watchdog.LIST_UNREAD
        with mock.patch.object(watchdog, 'WAIT_TIMEOUT', 0.05):
            runs = [self.run_once(now=NOW + t) for t in range(0, stretch + 1, 300)]
            self.assertEqual([code for code, _log in runs], [0] * (len(runs) - 1) + [1], runs[-1])
            self.assertIn('its wait list is slow', ' '.join(runs[0][1]))
            self.assertIn('not read for 45 min', ' '.join(runs[-1][1]))
            self.config()                            # a good read ends the stretch: the next slow run only warns
            self.assertEqual(self.run_once(now=NOW + stretch + 120)[0], 0)
            self.assertEqual(watchdog.read_strikes(self.paths), ({}, {}))
            self.config(projects=hangs)
            self.assertEqual(self.run_once(now=NOW + stretch + 240)[0], 0)

    def test_a_slow_run_neither_counts_as_a_failure_nor_clears_the_count(self):
        # "took over" in a failing command's own words is no slow run
        fails, slow = ['sh', '-c', 'echo another server took over the port >&2; exit 1'], ['sleep', '30']
        codes = []
        for cmd in (fails, slow, fails, slow, fails):
            self.config(projects={'proj': {'waitListCommand': cmd}})
            with mock.patch.object(watchdog, 'WAIT_TIMEOUT', 0.05 if cmd is slow else 10):
                codes.append(self.run_once()[0])
        self.assertEqual(codes, [0, 0, 0, 0, 1])

    def test_a_failing_wait_source_holds_back_only_its_own_waits(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n- [ ] y | wake: wait:w_bbbbbbbbbb\n')
        self.waits([self.wait('w_aaaaaaaaaa'), self.wait('w_bbbbbbbbbb', 'waiting')])
        self.config(projects={'proj': {'waitListCommand': [['false'], ['cat', self.waits_file]]}})
        code, log = self.run_once()
        self.assertEqual(code, 0, 'one failure of a source is no fault yet')
        self.assertIn('waits not read (the wait list command false failed', ' '.join(log))
        (thread, rid, text), = self.client.sent
        self.assertIn('w_aaaaaaaaaa', text, "the other source's silent end still wakes its thread")
        # a message kept as sending goes out again even while no source answers
        self.client.answer = t3_api.ApiError('connection refused', transient=True)
        self.waits([self.wait('w_aaaaaaaaaa'), self.wait('w_bbbbbbbbbb', ended=NOW - 60)])
        self.assertEqual(self.run_once(now=NOW + 120)[0], 0)
        self.config(projects={'proj': {'waitListCommand': [['false']]}})
        self.client.answer = {'state': 'sent'}
        self.assertEqual(self.run_once(now=NOW + 240)[0], 1)
        self.assertIn('w_bbbbbbbbbb', self.client.sent[-1][2])
        self.assertEqual(len(self.client.sent), 2, 'nothing taken as ended for the source that failed')

    def test_no_wait_store_yet_is_no_fault(self):
        os.unlink(self.waits_file)              # a fresh T3 has no waits.json yet: `cat` fails on it
        code, log = self.run_once()
        self.assertEqual(code, 0, log)
        self.assertIn(f'no wait store yet ({self.waits_file})', ' '.join(log))

    def test_a_resend_after_a_stop_half_way_never_folds_a_new_end_into_it(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n- [ ] y | wake: wait:w_bbbbbbbbbb\n')
        self.waits([self.wait('w_aaaaaaaaaa'), self.wait('w_bbbbbbbbbb', 'waiting')])
        real, calls = watchdog.save_state, []

        def crash(*a):
            calls.append(1)
            if len(calls) == 2:
                raise KeyboardInterrupt('killed between the send and the write')
            real(*a)
        watchdog.save_state = crash
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.run_once()
        finally:
            watchdog.save_state = real
        self.waits([self.wait('w_aaaaaaaaaa'), self.wait('w_bbbbbbbbbb', ended=NOW + 60)])   # a second end since
        self.assertEqual(self.run_once(now=NOW + 120)[0], 0)
        (_, r1, t1), (_, r2, t2), (_, r3, t3) = self.client.sent
        self.assertEqual((r2, t2), (r1, t1), 'the first wake again, as it was: T3 drops it as the same message')
        self.assertNotEqual(r3, r1)
        self.assertIn('w_bbbbbbbbbb', t3)
        self.assertNotIn('w_aaaaaaaaaa', t3)
        self.run_once(now=NOW + 240)
        self.assertEqual(len(self.client.sent), 3)

    def test_a_state_file_that_cannot_be_written_sends_nothing(self):
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        self.waits([self.wait('w_aaaaaaaaaa')])
        real = watchdog.save_state

        def fail(*a):
            raise OSError(28, 'No space left on device')
        watchdog.save_state = fail
        try:
            for n in range(3):
                self.assertEqual(self.run_once(now=NOW + 120 * n)[0], 2)
        finally:
            watchdog.save_state = real
        self.assertEqual(self.client.sent, [], 'no wake that could not be recorded first: never one per window')


if __name__ == '__main__':
    unittest.main()
