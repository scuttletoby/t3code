"""`t3-heartbeat check` and what it reads, on a fake T3 home in a temporary folder with a loopback HTTP server in a
thread that answers as T3's activity probe. Clocks and the alert sender are the test's own. No root, no systemd.

  python3 -I -B fork-kit/heartbeat/tests/check.test.py
"""
import http.server, json, os, shutil, socket, sys, tempfile, threading, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(KIT, 'lib'), os.path.join(os.path.dirname(KIT), 'common')]
from heartbeat import cli, judge, read  # noqa: E402


class FakeT3(http.server.BaseHTTPRequestHandler):
    answer = None       # (status, body bytes), or 'hang'

    def do_GET(self):
        answer = type(self).answer
        if answer == 'hang':
            type(self).release.wait(10)
            return
        status, body = answer
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def probe_answer(pid, state='running', activity='zero', reason=None):
    counts = {k: 0 for k in ('activeRuns', 'queuedRuns', 'pendingRequests', 'backgroundTasks', 'terminalCommands')}
    activity = counts if activity == 'zero' else activity
    return json.dumps({'probeVersion': 1, 'quiet': reason is None, 'reason': reason, 'state': state, 'pid': pid,
                       'serverVersion': '0.0.0-test', 'activity': activity}).encode()


class Clocks:
    def __init__(self):
        self.boot, self.slept, self.mono, self.now = 'boot-a', 0.0, 100.0, 1_800_000_000.0

    def boot_id(self):
        return self.boot

    def suspended(self):
        return self.slept

    def awake(self):
        return self.mono

    def wall(self):
        return self.now

    def tick(self, seconds=60.0, slept=0.0):
        self.mono += seconds
        self.slept += slept
        self.now += seconds + slept


class Home(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='t3-heartbeat-test-')
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.home = os.path.join(self.dir, 'home')
        os.makedirs(os.path.join(self.home, 'userdata'))
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeT3)
        FakeT3.release = threading.Event()
        self.addCleanup(FakeT3.release.set)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        self.pid = os.getpid()
        self.cfg = {'home': self.home, 'reads': 3, 'timeoutSeconds': 1, 'stateDir': os.path.join(self.dir, 'state'),
                    'heartbeatFile': os.path.join(self.home, 'userdata', cli.HEARTBEAT_NAME)}
        self.clocks, self.sent, self.events, self.lines = Clocks(), [], [], []
        self.send_ok = True
        self.record()
        self.answer(200, probe_answer(self.pid))

    def record(self, pid=None, port=None, host='127.0.0.1'):
        port = port or self.port
        with open(os.path.join(self.home, 'userdata', 'server-runtime.json'), 'w') as f:
            json.dump({'version': 1, 'pid': pid or self.pid, 'port': port, 'origin': f'http://{host}:{port}'}, f)

    def answer(self, status, body=b''):
        FakeT3.answer = (status, body)

    def send(self, text, event=cli.EVENT):
        self.sent.append(text)
        self.events.append(event)
        return (True, '') if self.send_ok else (False, 'the alert command exited 1')

    def check(self, **kw):
        code = cli.check(self.cfg, say=self.lines.append, clocks=self.clocks, send=self.send, **kw)
        self.clocks.tick()
        return code

    def state(self):
        with open(os.path.join(self.cfg['stateDir'], 'state.json')) as f:
            return json.load(f)

    def problem(self):
        return read.server_problem(self.home, 1)


class ServerRead(Home):
    def test_a_probe_answer_is_healthy(self):
        self.assertIsNone(self.problem())

    def test_the_probe_off_still_answers(self):
        self.answer(404, json.dumps({'error': 'activity probe is off (server.activityProbe)'}).encode())
        self.assertIsNone(self.problem())

    def test_no_runtime_record_is_no_server(self):
        os.unlink(os.path.join(self.home, 'userdata', 'server-runtime.json'))
        self.assertIn('no T3 server is running', self.problem())

    def test_a_dead_pid_is_no_server(self):
        with mock.patch.object(read, 'is_alive', lambda pid: False):
            self.assertIn('is not running', read.server_problem(self.home, 1, alive=read.is_alive))

    def test_nothing_listening_is_no_answer(self):
        self.server.shutdown()
        self.server.server_close()
        self.assertIn('did not answer', self.problem())

    def test_a_hung_server_is_no_answer(self):
        FakeT3.answer = 'hang'
        self.assertIn('did not answer', self.problem())

    def test_stopping_and_unreadable_thread_state_are_trouble(self):
        self.answer(200, probe_answer(self.pid, state='stopping', activity=None, reason='T3 is stopping'))
        self.assertIn('is stopping', self.problem())
        self.answer(200, probe_answer(self.pid, activity=None, reason='thread state could not be read'))
        self.assertIn('thread state could not be read', self.problem())

    def test_another_process_on_the_port_is_trouble(self):
        self.answer(200, probe_answer(self.pid + 1))
        self.assertIn('answered', self.problem())

    def test_a_record_with_an_ipv6_or_remote_origin_asks_loopback(self):
        self.record(pid=1, port=3773, host='[::1]')
        self.assertEqual(read.runtime_record(self.home)[0], (1, 3773, '::1', '::1'))
        self.record(pid=1, port=3773, host='100.64.0.1')
        self.assertEqual(read.runtime_record(self.home)[0], (1, 3773, '127.0.0.1', '100.64.0.1'))

    def test_no_answer_from_a_non_loopback_origin_says_so(self):
        """A server bound only to T3CODE_HOST=<LAN IP> never answers on loopback: the alert says why."""
        self.server.shutdown()
        self.server.server_close()
        self.record(host='100.64.0.1')
        self.assertIn('its origin is 100.64.0.1, not loopback', self.problem())
        self.record()
        self.assertNotIn('loopback', self.problem())


class HeartbeatFile(Home):
    def write(self, value):
        with open(self.cfg['heartbeatFile'], 'w') as f:
            f.write(value if isinstance(value, str) else json.dumps(value))

    def test_absent_is_none(self):
        self.assertIsNone(read.heartbeat_file(self.cfg['heartbeatFile']))

    def test_a_node_iso_time_is_read(self):
        self.write({'version': 1, 'writtenAt': '2026-12-05T10:00:00.123Z', 'intervalSeconds': 30})
        got = read.heartbeat_file(self.cfg['heartbeatFile'])
        self.assertEqual(got['intervalSeconds'], 30)
        self.assertAlmostEqual(got['writtenAt'], 1796464800.123, places=3)

    def test_bad_ones_are_bad(self):
        for value in ('not json', {'version': 2, 'writtenAt': '2026-12-05T10:00:00Z', 'intervalSeconds': 30},
                      {'version': 1, 'writtenAt': '2026-12-05T10:00:00', 'intervalSeconds': 30},
                      {'version': 1, 'writtenAt': '2026-12-05T10:00:00Z', 'intervalSeconds': 0}):
            with self.subTest(value=value):
                self.write(value)
                self.assertIn('bad', read.heartbeat_file(self.cfg['heartbeatFile']))


class Check(Home):
    def test_healthy_reads_say_nothing_and_send_nothing(self):
        for _ in range(5):
            self.assertEqual(self.check(), 0)
        self.assertEqual((self.lines, self.sent), ([], []))
        self.assertIsNone(self.state()['episode'])

    def test_episodes_through_check_and_it_never_signals(self):
        """judge.test.py has the rules; these rows check that cli.check feeds them its clocks, sender and state.
        D: the recorded port refuses (the pid is alive), S: the same right after a resume, U: T3 answers."""
        dead = socket.socket()
        dead.bind(('127.0.0.1', 0))
        dead_port = dead.getsockname()[1]
        dead.close()
        rows = (  # (reads, alert channel works, alerts sent, a line every row's journal has that many times)
            ('D' * 10, True, 1, ('did not answer', 10)),
            ('UDDUUU', True, 0, ('failed read', 2)),
            ('U' + 'S' * 5, True, 0, ('not counted', 5)),
            ('D' * 12, False, judge.MAX_TRIES, ('giving up', 1)),
        )
        with mock.patch.object(os, 'kill', wraps=os.kill) as kill:
            for reads, send_ok, alerts, (said, times) in rows:
                with self.subTest(reads=reads, send_ok=send_ok):
                    self.cfg['stateDir'] = tempfile.mkdtemp(dir=self.dir)
                    self.sent, self.lines, self.send_ok = [], [], send_ok
                    for read_ in reads:
                        self.record(port=self.port if read_ == 'U' else dead_port)
                        if read_ == 'S':
                            self.clocks.tick(seconds=1, slept=3600)
                        self.assertEqual(self.check(), 0)
                    self.assertEqual(len(self.sent), alerts)
                    self.assertEqual(sum(said in line for line in self.lines), times, self.lines)
                    if alerts:
                        self.assertIn('did not answer', self.sent[0])
                        self.assertIn(self.state()['episode']['key'], ' '.join(self.lines))
        self.assertTrue(kill.call_args_list)
        self.assertTrue(all(sig == 0 for (_, sig), _ in kill.call_args_list), 'only signal 0 (exists?) is sent')

    def test_a_stale_supervisor_heartbeat_alerts(self):
        with open(self.cfg['heartbeatFile'], 'w') as f:
            json.dump({'version': 1, 'writtenAt': '2026-01-01T00:00:00Z', 'intervalSeconds': 30}, f)
        for _ in range(6):
            self.check()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('supervisor heartbeat', self.sent[0])

    def test_a_stop_between_save_and_send_sends_on_the_next_run(self):
        """At least once: the episode is saved unsent before the alert; a run killed there sends it next time."""
        self.server.shutdown()
        self.server.server_close()
        self.check()
        self.check()

        def killed(text):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            cli.check(self.cfg, say=self.lines.append, clocks=self.clocks, send=killed)
        self.assertFalse(self.state()['episode']['sent'])
        self.clocks.tick()
        self.check()
        self.assertEqual(len(self.sent), 1)
        self.check()
        self.assertEqual(len(self.sent), 1)

    def test_a_broken_state_file_starts_again_and_a_newer_one_is_refused(self):
        os.makedirs(self.cfg['stateDir'])
        path = os.path.join(self.cfg['stateDir'], 'state.json')
        with open(path, 'w') as f:
            f.write('{half')
        self.assertEqual(self.check(), 0)
        self.assertIn('starting again', self.lines[0])
        with open(path, 'w') as f:
            json.dump({'version': judge.STATE_VERSION + 1}, f)
        with self.assertRaises(cli.StateError):
            self.check()
        with open(path) as f:
            self.assertEqual(json.load(f), {'version': judge.STATE_VERSION + 1})

    def test_owner_events_are_sent_once_each_and_forgotten_once_handled(self):
        """The supervisor's owner events (its alerts file): each key once, under its own event name, also over a
        rerun; a key it no longer lists is forgotten; a broken told file starts again (at least once)."""
        self.cfg['alertsFile'] = os.path.join(self.home, 'userdata', cli.ALERTS_NAME)

        def alerts(*keys):
            with open(self.cfg['alertsFile'], 'w') as f:
                json.dump({'version': 1, 'alerts': [{'key': k, 'text': f'Supervisor: {k}', 'since': 'x'}
                                                    for k in keys]}, f)
        self.check()
        self.assertEqual(self.sent, [])
        alerts('a')
        self.check()
        self.check()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('Supervisor: a', self.sent[0])
        self.assertEqual(self.events, [cli.OWNER_EVENT])
        alerts('a', 'b')
        self.check()
        self.assertEqual(len(self.sent), 2)
        with open(os.path.join(self.cfg['stateDir'], cli.OWNER_TOLD_NAME), 'w') as f:
            f.write('{half')
        alerts('b')
        self.check()
        self.assertEqual(len(self.sent), 3)
        self.assertIn('starting again', ' '.join(self.lines))
        with open(self.cfg['alertsFile'], 'w') as f:
            f.write('{half')
        self.check()
        self.assertEqual(len(self.sent), 3)
        self.assertIn('owner events not read', self.lines[-1])

    def test_a_second_check_at_once_reads_nothing(self):
        import fcntl
        os.makedirs(self.cfg['stateDir'])
        fd = os.open(os.path.join(self.cfg['stateDir'], 'lock'), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.assertEqual(self.check(), 0)
        self.assertIn('another check is running', self.lines[0])
        self.assertFalse(os.path.exists(os.path.join(self.cfg['stateDir'], 'state.json')))


class Main(Home):
    def machine(self, section):
        path = os.path.join(self.dir, 'machine.json')
        with open(path, 'w') as f:
            json.dump({'version': 1, 'heartbeat': section}, f)
        os.chmod(path, 0o644)
        os.chmod(self.dir, 0o755)
        return mock.patch.multiple(cli, MACHINE_FILE=path, MACHINE_OWNER=os.getuid())

    def test_settings_fill_defaults(self):
        with self.machine({'home': self.home}):
            cfg = cli.settings()
        self.assertEqual(cfg['reads'], 3)
        self.assertEqual(cfg['heartbeatFile'], os.path.join(self.home, 'userdata', cli.HEARTBEAT_NAME))

    def test_the_example_section_is_valid(self):
        with open(os.path.join(os.path.dirname(KIT), 'common', 'machine.example.json'), encoding='utf-8') as f:
            example = json.load(f)['heartbeat']
        with self.machine(example):
            self.assertEqual(cli.settings()['reads'], example['reads'])

    def test_a_check_that_cannot_run_exits_2_and_alerts_once_per_cause(self):
        runtime = os.path.join(self.dir, 'run')
        os.makedirs(runtime)
        lines, sent, ok = [], [], [True]

        def main(section, command='check'):
            with self.machine(section), mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': runtime}):
                return cli.main([command], say=lines.append,
                                send=lambda text: (sent.append(text) or (ok[0], 'the alert command exited 1')))
        bad = {'home': self.home, 'reads': 1, 'stateDir': self.cfg['stateDir']}
        for _ in range(3):
            self.assertEqual(main(bad), 2)
        self.assertEqual(len(sent), 1)
        self.assertIn('reads', sent[0])
        self.assertIn('reads', lines[0])
        self.assertEqual(main(bad, 'status'), 2)
        self.assertEqual(len(sent), 1, 'status tells the terminal only')
        self.assertEqual(main({**bad, 'reads': 3, 'timeoutSeconds': 0}), 2)
        self.assertEqual(len(sent), 2, 'another cause alerts again')
        self.assertEqual(main({**bad, 'reads': 3}), 0)
        self.assertFalse(os.path.exists(os.path.join(runtime, cli.BROKEN_NAME)), 'a check that ran forgets it')
        ok[0] = False
        for _ in range(5):
            self.assertEqual(main(bad), 2)
        self.assertEqual(len(sent), 2 + judge.MAX_TRIES, 'a failing channel is tried a bounded number of times')

    def test_status_changes_nothing(self):
        lines = []
        with self.machine({'home': self.home, 'stateDir': self.cfg['stateDir']}):
            self.assertEqual(cli.main(['status'], say=lines.append), 0)
        self.assertIn('now: healthy', lines[-1])
        self.assertFalse(os.path.exists(self.cfg['stateDir']))

    def test_help(self):
        import contextlib, io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(['--help']), 0)
            self.assertEqual(cli.main(['restart']), 2)
        self.assertIn('t3-heartbeat check', out.getvalue())
        self.assertIn('t3-heartbeat check', err.getvalue())


if __name__ == '__main__':
    unittest.main()
