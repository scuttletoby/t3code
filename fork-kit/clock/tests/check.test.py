"""clock-check's decisions: the settings (a missing section is role system), the SNTP answer, the offset verdict
with its unknown count, the role checks and one alert per episode. No network, no clock, no root: every reading is
passed in.

  python3 -I -B fork-kit/clock/tests/check.test.py
"""
import json, os, shutil, sys, tempfile, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(KIT, 'lib'), os.path.join(os.path.dirname(KIT), 'common')]
import machine_file  # noqa: E402
from clock import chrony, cli, judge, roles, settings, sntp  # noqa: E402


class Settings(unittest.TestCase):
    def test_no_section_or_no_file_is_role_system_with_the_defaults(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, 'machine.json')
        want = {'role': 'system', 'limitSeconds': 1.0, 'servers': list(settings.DEFAULT_SERVERS), 'unknownRuns': 3}
        self.assertEqual(settings.read(path, os.geteuid()), want)          # no file
        with open(path, 'w') as f:
            json.dump({'version': 1, 'alert': {'command': ['/bin/true']}}, f)
        os.chmod(path, 0o644)
        self.assertEqual(settings.read(path, os.geteuid()), want)          # no section
        with open(path, 'w') as f:
            json.dump({'version': 1, 'clock': {'role': 'owner', 'limitSeconds': 0.5}}, f)
        self.assertEqual(settings.read(path, os.geteuid())['role'], 'owner')

    def test_a_bad_section_is_refused_never_taken_for_system(self):
        for section in ({'role': 'leader'}, {'servers': ['one.example']}, {'limitSeconds': True},
                        {'limitSeconds': 0}, {'servers': ['a.example', 'a.example']}, {'roles': 'owner'}):
            with self.subTest(section=section), self.assertRaises(machine_file.MachineFileError):
                settings.parse(section, 'machine.json: clock')


def reply(sent, t2, t3, stratum=2, mode=4, echo=None):
    return bytes([mode, stratum]) + bytes(22) + (echo or sent[40:48]) + sntp.to_ntp(t2) + sntp.to_ntp(t3)


class Sntp(unittest.TestCase):
    def test_offset_from_an_answer_and_refused_answers(self):
        t1 = 1_800_000_000.25
        sent = sntp.request(t1)
        # the server is 2 s ahead; 0.1 s each way
        self.assertAlmostEqual(sntp.offset(sent, reply(sent, t1 + 2.1, t1 + 2.1), t1, t1 + 0.2), 2.0, places=6)
        for bad in (reply(sent, t1, t1, stratum=0), reply(sent, t1, t1, mode=3),
                    reply(sent, t1, t1, echo=sntp.to_ntp(t1 - 5)), reply(sent, t1, t1)[:40]):
            with self.assertRaises(ValueError):
                sntp.offset(sent, bad, t1, t1)


class Judge(unittest.TestCase):
    def test_the_offset_is_the_median_and_needs_two_answers(self):
        self.assertEqual(judge.reading([0.1, 5.0, 0.2], 1.0), ('ok', 0.2, 3))     # one wrong server is outvoted
        self.assertEqual(judge.reading([1.5, None, 1.7], 1.0), ('drift', 1.6, 2))
        self.assertEqual(judge.reading([0.1, None, None], 1.0), ('unknown', None, 1))

    def test_unknown_alerts_only_after_the_runs_in_a_row_and_never_ends_an_alert(self):
        state = dict(judge.new_state(), alerted='drift')
        for n in (1, 2):
            state, problems, informative = judge.step(state, 'unknown', None, 1.0, 3, [])
            self.assertEqual((problems, informative), ([], False))
            self.assertEqual(judge.decide(state, problems, informative), (None, None))   # the drift alert stays
        state, problems, informative = judge.step(state, 'unknown', None, 1.0, 3, [])
        self.assertEqual(judge.decide(state, problems, informative), ('alert', 'unknown'))
        state, problems, informative = judge.step(state, 'ok', 0.0, 1.0, 3, [])
        self.assertEqual(state['unknowns'], 0)


def roles_run(active=(), tracking='', sources='', synced='yes'):
    def run(argv):
        if argv[:2] == ['systemctl', 'is-active']:
            return (0, 'active\n') if argv[2] in active else (3, 'inactive\n')
        if argv[:2] == ['systemctl', 'show']:
            return (0, '4242\n') if argv[-1] in active else (0, '0\n')
        if argv[:3] == ['chronyc', '-n', 'tracking']:
            return 0, tracking
        if argv[:3] == ['chronyc', '-n', 'sources']:
            return 0, sources
        return 0, synced + '\n'
    return run


def kit_args(pid):
    return ['/usr/sbin/chronyd', '-F', '1', '-f', chrony.CONF] if pid == 4242 else []


SOURCES = ('MS Name/IP address         Stratum Poll Reach LastRx Last sample\n' + '=' * 79 + '\n'
           '#* PHC0                          0   3   377     6    -12ns[  -21ns] +/- 1234ns\n')


class Roles(unittest.TestCase):
    def test_follower_owner_and_system(self):
        self.assertEqual(roles.check('follower', 'linux', roles_run())[1], [])
        self.assertIn('systemd-timesyncd runs', roles.check('follower', 'linux',
                                                            roles_run({'systemd-timesyncd.service'}))[1][0][1])
        good = roles_run({'chrony.service'}, 'Leap status     : Normal\n', SOURCES)
        self.assertEqual(roles.check('owner', 'linux', good, kit_args)[1], [])
        for args in (['/usr/sbin/chronyd', '-F', '1', '-x', '-f', chrony.CONF], ['/usr/sbin/chronyd', '-F', '1']):
            self.assertEqual([k for k, _ in roles.check('owner', 'linux', good, lambda pid: args)[1]],
                             ['chrony-args'])                 # -x leaves the clock alone; no -f: the pool settings
        two = roles_run({'chrony.service', 'systemd-timesyncd.service'}, 'Leap status     : Not synchronised\n',
                        SOURCES.replace('#*', '#?') + '^* 162.159.200.1   3   6  377  20  +1ms[+1ms] +/- 10ms\n')
        # two owners, unsynced, no PHC, network
        self.assertEqual(len(roles.check('owner', 'linux', two, kit_args)[1]), 4)
        keys = set()
        for ip in ('162.159.200.1', '185.125.190.56'):     # a pool's addresses change: still the same episode
            net = roles_run({'chrony.service'}, 'Leap status     : Normal\n',
                            SOURCES + f'^+ {ip}   3   6  377  20  +1ms[+1ms] +/- 10ms\n')
            keys.add(judge.episode(judge.step(judge.new_state(), 'ok', 0.0, 1.0, 3,
                                              roles.check('owner', 'linux', net, kit_args)[1])[1]))
        self.assertEqual(keys, {'role:chrony-network'})
        self.assertEqual(roles.check('system', 'linux', roles_run(synced='no'))[1][0][0], 'unsynced')
        self.assertEqual(roles.check('system', 'darwin', roles_run(synced='no'))[1], [])
        self.assertTrue(roles.check('follower', 'darwin', roles_run())[1])


class Check(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.cfg = settings.parse({'role': 'follower'}, 'test')
        self.sent, self.lines, self.channel_up, self.pauses = [], [], True, []

    def send(self, text, event=cli.EVENT):
        self.sent.append((event, text))
        return (True, '') if self.channel_up else (False, 'channel down')

    def run_check(self, *readings, active=()):
        """One check; each reading is the servers' offsets of one ask (a second one if the first is over)."""
        readings = list(readings)

        def answers(servers):
            offsets = readings.pop(0) if len(readings) > 1 else readings[0]
            return [(s, o, '' if o is not None else 'timeout') for s, o in zip(servers, offsets)]
        return cli.check(self.cfg, self.lines.append, self.send, answers, roles_run(active), 'linux', self.dir,
                         pause=self.pauses.append)

    def test_one_alert_per_episode_kept_across_a_failed_send_then_recovery(self):
        self.assertEqual(self.run_check([0.01, 0.02, 0.0]), 0)
        self.assertIn('offset +0.010 s, 3/3 servers answered', self.lines[-1])
        self.channel_up = False
        self.assertEqual(self.run_check([11.3, 11.2, 11.4]), 1)        # the alert could not be sent ...
        self.channel_up = True
        self.assertEqual(self.run_check([11.3, 11.2, 11.4]), 1)        # ... so it is sent on the next check
        self.assertEqual(self.run_check([-11.3, -11.2, 9.0]), 1)       # the same drift: no second alert
        self.assertEqual([e for e, _ in self.sent], ['clock-wrong', 'clock-wrong'])
        self.assertIn('clock is 11.30 s behind real time (limit 1 s)', self.sent[-1][1])
        self.assertEqual(self.pauses, [cli.RECHECK_SECONDS] * 3)        # each over-limit reading was read again
        self.assertEqual(self.run_check([0.0, 0.1, 0.0], active={'chrony.service'}), 1)     # two owners: a new episode
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.run_check([0.0, 0.1, 0.0]), 0)
        self.assertIn('recovered', self.lines[-1])
        with open(os.path.join(self.dir, 'state.json')) as f:
            self.assertEqual(json.load(f), judge.new_state())

    def test_a_first_reading_over_the_limit_alerts_only_when_the_second_is_too(self):
        self.assertEqual(self.run_check([-9.0, -9.1, -8.9], [0.01, 0.0, 0.02]), 0)     # stepped meanwhile (a resume)
        self.assertEqual((self.sent, self.pauses), ([], [cli.RECHECK_SECONDS]))
        self.assertIn('offset +0.010 s', self.lines[-1])
        self.assertEqual(self.run_check([-9.0, -9.1, -8.9], [-9.0, -9.0, -9.0]), 1)
        self.assertIn('clock is 9.00 s ahead of real time', self.sent[-1][1])

    def test_a_state_file_of_the_wrong_types_starts_again(self):
        path = os.path.join(self.dir, 'state.json')
        for bad in ({'version': 1, 'unknowns': '2', 'alerted': None}, {'version': 1, 'unknowns': True, 'alerted': None},
                    {'version': 1, 'unknowns': 0, 'alerted': 7}):
            with open(path, 'w') as f:
                json.dump(bad, f)
            self.assertEqual(cli.load(path)[0], judge.new_state())
            self.assertIn('not one this kit knows', cli.load(path)[1])

    def test_a_broken_machine_file_alerts_once_per_cause_and_exits_2(self):
        machine = os.path.join(self.dir, 'machine.json')
        with open(machine, 'w') as f:
            json.dump({'version': 1, 'clock': {'role': 'boss'}}, f)
        os.chmod(machine, 0o644)
        old = cli.MACHINE_FILE, cli.MACHINE_OWNER
        cli.MACHINE_FILE, cli.MACHINE_OWNER = machine, os.geteuid()
        self.addCleanup(lambda: setattr(cli, 'MACHINE_FILE', old[0]) or setattr(cli, 'MACHINE_OWNER', old[1]))
        state_dir = os.path.join(self.dir, 'not-yet')       # the folder is made for the marker
        for _ in range(2):
            self.assertEqual(cli.main(['check'], self.lines.append, self.send, state_dir), 2)
        self.assertEqual([e for e, _ in self.sent], ['check-failed'])


if __name__ == '__main__':
    unittest.main()
