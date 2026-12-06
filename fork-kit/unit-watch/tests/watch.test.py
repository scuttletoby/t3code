"""`unit-watch scan` and what it keeps, on a fake world: systemd's failed units, journal lines, T3's message route and
the clock are the test's own. No root, no systemd, no network.

  python3 -I -B fork-kit/unit-watch/tests/watch.test.py
"""
import json, os, shutil, sys, tempfile, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(KIT, 'lib'), os.path.join(os.path.dirname(KIT), 'common')]
import machine_file, t3_api  # noqa: E402
from unit_watch import cli, judge  # noqa: E402

HOUR = 3600
# a made-up GitHub-style token, built at run time so the source holds no token-shaped string
FAKE_TOKEN = 'gh' + 'p_' + 'Example0Not0A0Real0Token0Value00'


class FakeApi:
    def __init__(self):
        self.mode, self.sent, self.calls = 'up', [], 0

    def notify(self, thread, request_id, text):
        self.calls += 1
        if self.mode == 'down':
            raise t3_api.ApiError('POST /api/fork/delegate/notify: connection refused')
        if self.mode == 'gone':
            return {'state': 'refused', 'code': 'parent_missing', 'message': f'thread {thread} is gone'}
        if self.mode == 'full':
            return {'state': 'refused', 'code': 'slots_full', 'message': 'no agent slot is free'}
        if self.mode == 'crash':
            raise KeyboardInterrupt('stopped half-way')
        self.sent.append((thread, request_id, text))
        return {'state': 'sent'}


class FakeWorld:
    def __init__(self):
        self.api, self.t = FakeApi(), 1_800_000_000.0
        self.units = {'user': {}, 'system': {}}     # {scope: {name: {property: value}}}
        self.lines = {}                             # {name: [message, ...]}
        self.broken, self.resets = set(), []

    def now(self):
        return self.t

    def fail(self, name, scope='user', at='Mon 2027-01-11 04:00:00 UTC', result='exit-code', status='1'):
        self.units[scope][name] = {'Id': name, 'ActiveState': 'failed', 'Result': result, 'ExecMainStatus': status,
                                   'StateChangeTimestamp': at}

    def heal(self, name, scope='user'):
        self.units[scope].pop(name, None)

    def systemctl(self, scope, *args):
        if scope in self.broken:
            raise cli.Broken(f'systemctl --{scope} {args[0]} exited 1: Failed to connect to bus')
        units = self.units[scope]
        if args[0] == 'list-units':
            return ''.join(f'{n} loaded failed failed {n}\n' for n in units)
        if args[0] == 'show':
            names = args[args.index('--') + 1:]
            return '\n\n'.join('\n'.join(f'{k}={v}' for k, v in units[n].items()) for n in names) + '\n'
        if args[0] == 'reset-failed':
            names = args[args.index('--') + 1:]
            self.resets.append(list(names))
            for n in names:
                units.pop(n, None)
            return ''
        raise AssertionError(args)

    def journal(self, scope, unit, n):
        return [json.dumps({'__REALTIME_TIMESTAMP': str(int(self.t * 1e6)), 'SYSLOG_IDENTIFIER': unit.split('.')[0],
                            'MESSAGE': m}) for m in self.lines.get(unit, [])[-n:]]


class Scan(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='unit-watch-test-')
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.cfg = machine_file.fields({'threadId': 'thread-orch', 'stateDir': os.path.join(self.dir, 'state')},
                                       cli.SPEC, 'test')
        self.cfg.update(machineName='box-a', stateDir=os.path.join(self.dir, 'state'))
        self.w, self.out = FakeWorld(), []

    def scan(self, **cfg):
        self.out = []
        return cli.scan(dict(self.cfg, **cfg), self.w, self.out.append)

    def state(self):
        with open(os.path.join(self.cfg['stateDir'], 'state.json')) as f:
            return json.load(f)

    def texts(self):
        return [t for _, _, t in self.w.api.sent]

    def test_a_failed_unit_gives_one_short_actionable_alert_with_its_last_lines_redacted(self):
        self.w.fail('records-sync.service')
        self.w.lines['records-sync.service'] = [f'line {i}' for i in range(1, 9)] + [f'push {FAKE_TOKEN} refused']
        self.assertEqual(self.scan(), 0)
        self.assertEqual(len(self.w.api.sent), 1)
        thread, rid, text = self.w.api.sent[0]
        self.assertEqual(thread, 'thread-orch')
        self.assertTrue(rid.startswith('unit-watch:1:'))
        self.assertIn('[unit-watch] box-a: 1 systemd unit failed.', text)
        self.assertIn('user unit records-sync.service FAILED (exit-code, exit status 1) at Mon 2027-01-11 04:00:00 UTC',
                      text)
        lines = [x for x in text.splitlines() if x.startswith('  | ')]
        self.assertEqual(len(lines), 5)                                   # the last 5, no more
        self.assertTrue(lines[-1].endswith('records-sync: push *** refused'))
        self.assertNotIn(FAKE_TOKEN, text)
        self.assertNotIn(FAKE_TOKEN, '\n'.join(self.out))
        self.assertIn('Look: journalctl --user -u records-sync.service -n 50 --no-pager; '
                      'systemctl --user status records-sync.service', text)
        self.assertLessEqual(len(text), t3_api.NOTIFY_MAX)
        self.assertIn(text, '\n'.join(self.out))                          # the journal has it too
        self.assertEqual(self.state()['outbox'], [])

    def test_a_unit_that_stays_failed_is_not_alerted_again_within_the_reminder_time(self):
        self.w.fail('records-sync.service')
        self.assertEqual(self.scan(), 0)
        for _ in range(5):
            self.w.t += 30 * 60
            self.w.fail('records-sync.service', at='Mon 2027-01-11 05:00:00 UTC')   # failed again on its next run
            self.assertEqual(self.scan(), 0)
        self.assertEqual(len(self.w.api.sent), 1)
        self.assertEqual(self.state()['units']['user:records-sync.service']['failedAt'],
                         'Mon 2027-01-11 05:00:00 UTC')

    def test_a_reminder_every_six_hours_while_it_stays_failed(self):
        self.w.fail('records-sync.service')
        self.assertEqual(self.scan(), 0)
        self.w.t += 6 * HOUR
        self.assertEqual(self.scan(), 0)
        self.w.t += 1 * HOUR
        self.assertEqual(self.scan(), 0)
        self.assertEqual(len(self.w.api.sent), 2)
        self.assertIn('records-sync.service STILL FAILED (exit-code, exit status 1), failing since', self.texts()[1])
        self.assertIn('(6 h 0 min)', self.texts()[1])
        self.w.t += 5 * HOUR
        self.assertEqual(self.scan(), 0)
        self.assertEqual(len(self.w.api.sent), 3)
        self.assertEqual(self.state()['units']['user:records-sync.service']['alerts'], 3)

    def test_a_recovered_unit_gets_one_line_and_a_new_failure_is_a_new_streak(self):
        self.w.fail('records-sync.service')
        self.scan()
        self.w.t += 2 * HOUR
        self.w.heal('records-sync.service')
        self.assertEqual(self.scan(), 0)
        self.assertEqual(len(self.w.api.sent), 2)
        self.assertIn('[unit-watch] box-a: units recovered.', self.texts()[1])
        self.assertIn('user unit records-sync.service recovered: no longer failed', self.texts()[1])
        self.assertIn('2 h 0 min', self.texts()[1])
        self.assertEqual(self.state()['units'], {})
        self.scan()
        self.assertEqual(len(self.w.api.sent), 2)                          # green stays quiet
        self.w.t += 60
        self.w.fail('records-sync.service')
        self.scan()
        self.assertEqual(len(self.w.api.sent), 3)
        self.assertIn('FAILED', self.texts()[2])

    def test_allowlisted_units_are_never_alerted_and_a_kept_one_is_dropped_quietly(self):
        self.w.fail('xdg-desktop-portal-gnome.service')
        self.w.fail('snapd.service', scope='system')
        self.assertEqual(self.scan(scopes=['user', 'system'], allow=['xdg-desktop-portal*', 'system:snapd.*']), 0)
        self.assertEqual(self.w.api.sent, [])
        self.w.fail('flaky.service')
        self.scan(allow=['xdg-desktop-portal*'])
        self.assertEqual(len(self.w.api.sent), 1)
        self.assertNotIn('portal', self.texts()[0])
        self.assertEqual(self.scan(allow=['xdg-desktop-portal*', 'flaky.service']), 0)   # allowlisted later: no "recovered"
        self.assertEqual(len(self.w.api.sent), 1)
        self.assertEqual(self.state()['units'], {})

    def test_t3_down_keeps_the_alert_and_sends_it_on_a_later_scan_never_twice(self):
        self.w.fail('records-sync.service')
        self.w.api.mode = 'down'
        self.assertEqual(self.scan(), 1)
        queued = self.state()['outbox']
        self.assertEqual(len(queued), 1)
        self.assertIn('connection refused', queued[0]['error'])
        self.assertIn('records-sync.service FAILED', '\n'.join(self.out))      # the journal has the text meanwhile
        self.w.t += 120
        self.assertEqual(self.scan(), 1)                                   # still down: kept, no second message
        self.assertEqual(len(self.state()['outbox']), 1)
        self.assertEqual(self.state()['outbox'][0]['tries'], 2)
        self.w.api.mode = 'full'                                           # T3 up, no slot to wake the thread
        self.w.t += 120
        self.assertEqual(self.scan(), 1)
        self.w.api.mode = 'up'
        self.w.t += 120
        self.assertEqual(self.scan(), 0)
        self.assertEqual(len(self.w.api.sent), 1)
        self.assertEqual(self.w.api.sent[0][1], queued[0]['id'])            # the same request id: one message
        self.assertEqual(self.state()['outbox'], [])

    def test_no_thread_or_a_gone_thread_is_journal_only_and_a_failed_run(self):
        self.w.fail('records-sync.service')
        self.assertEqual(self.scan(threadId=''), 2)
        self.assertIn('no threadId', self.out[-1])
        self.assertIn('records-sync.service FAILED', '\n'.join(self.out))
        self.w.api.mode = 'gone'
        self.assertEqual(self.scan(), 2)
        self.assertIn('is gone', self.out[-1])
        self.assertEqual(len(self.state()['outbox']), 1)                    # kept for when the thread is fixed
        self.w.api.mode = 'up'
        self.assertEqual(self.scan(), 0)
        self.assertEqual(len(self.w.api.sent), 1)

    def test_first_install_with_units_already_failed_sends_one_message_for_all(self):
        for name in ('a.service', 'b.service', 'c.service'):
            self.w.fail(name)
        self.w.fail('d.service', scope='system')
        self.assertEqual(self.scan(scopes=['user', 'system']), 0)
        self.assertEqual(len(self.w.api.sent), 1)
        text = self.texts()[0]
        self.assertIn('4 systemd units failed', text)
        self.assertIn('Look: journalctl -u d.service -n 50 --no-pager; systemctl status d.service', text)
        self.assertIn('(no journal lines this user can read', text)

    def test_many_failed_units_are_cut_to_one_message_that_says_how_many_more(self):
        for i in range(40):
            self.w.fail(f'job-{i:02}.service')
            self.w.lines[f'job-{i:02}.service'] = ['x' * 300] * 5
        self.assertEqual(self.scan(), 0)
        text = self.texts()[0]
        self.assertLessEqual(len(text), t3_api.NOTIFY_MAX)
        self.assertIn('40 systemd units failed', text)
        self.assertRegex(text, r'\.\.\. and \d+ more: unit-watch status')
        self.assertEqual(len(self.state()['units']), 40)

    def test_a_stop_after_the_verdict_sends_the_kept_message_next_time_without_a_new_one(self):
        self.w.fail('records-sync.service')
        self.w.api.mode = 'crash'
        with self.assertRaises(KeyboardInterrupt):
            self.scan()
        self.assertEqual(len(self.state()['outbox']), 1)
        self.w.api.mode = 'up'
        self.assertEqual(self.scan(), 0)
        self.assertEqual(len(self.w.api.sent), 1)

    def test_empty_or_broken_state_starts_again_and_a_newer_one_is_refused_untouched(self):
        os.makedirs(self.cfg['stateDir'])
        path = os.path.join(self.cfg['stateDir'], 'state.json')
        self.w.fail('records-sync.service')
        for content in ('', '{not json', '{"version": 1}'):
            with self.subTest(content=content):
                with open(path, 'w') as f:
                    f.write(content)
                self.assertEqual(self.scan(), 0)
                self.assertIn('starting again', '\n'.join(self.out))
                self.assertTrue(os.path.exists(path + '.broken'))
        self.assertEqual(len(self.w.api.sent), 3)                          # at least once: alerted again each time
        with open(path, 'w') as f:
            f.write('{"version": 99}')
        with self.assertRaisesRegex(cli.Broken, 'newer than this kit knows'):    # main() exits 2 on it
            self.scan()
        with open(path) as f:
            self.assertEqual(f.read(), '{"version": 99}')

    def test_a_scope_systemd_cannot_read_is_a_failed_run_and_never_called_recovered(self):
        self.w.fail('d.service', scope='system')
        self.scan(scopes=['user', 'system'])
        self.w.broken.add('system')
        self.assertEqual(self.scan(scopes=['user', 'system']), 2)
        self.assertEqual(len(self.w.api.sent), 1)
        self.assertEqual(list(self.state()['units']), ['system:d.service'])

    def test_its_own_failed_runs_are_not_alerted_and_are_reset_once_everything_is_sent(self):
        self.w.fail('unit-watch@records-sync.service')
        self.w.fail('unit-watch@timer.service')
        self.w.fail('run-u123.service')                                    # systemd-run's: left out by default
        self.assertEqual(self.scan(), 0)
        self.assertEqual(self.w.api.sent, [])
        self.assertEqual(self.w.resets, [['unit-watch@records-sync.service', 'unit-watch@timer.service']])
        self.w.api.mode = 'down'
        self.w.fail('unit-watch@timer.service')
        self.w.fail('records-sync.service')
        self.assertEqual(self.scan(), 1)
        self.assertEqual(len(self.w.resets), 1)                            # not while a message waits

    def test_the_example_machine_file_section_parses(self):
        with open(os.path.join(os.path.dirname(KIT), 'common', 'machine.example.json'), encoding='utf-8') as f:
            section = json.load(f)[cli.KIT]
        cfg = machine_file.fields(section, cli.SPEC, 'example')
        self.assertTrue(cfg['threadId'])
        self.assertTrue(cfg['tokenFile'].startswith('file:'))
        machine_file._check_no_secrets(section, 'example')


class Text(unittest.TestCase):
    def test_spans_read_well(self):
        self.assertEqual(judge.span(59 * 60), '59 min')
        self.assertEqual(judge.span(6 * HOUR + 5 * 60), '6 h 5 min')
        self.assertEqual(judge.span(3 * 86400 + 2 * HOUR), '3 days 2 h')


if __name__ == '__main__':
    unittest.main(verbosity=2)
