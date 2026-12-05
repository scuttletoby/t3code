"""`t3-heartbeat check` and what it reads, on a fake T3 home in a temporary folder with a loopback HTTP server in a
thread that answers as T3's activity probe. Clocks and the alert sender are the test's own. No root, no systemd.

  python3 -I -B fork-kit/heartbeat/tests/check.test.py
"""
import http.server, json, os, shutil, sys, tempfile, threading, unittest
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
        self.clocks, self.sent, self.lines = Clocks(), [], []
        self.send_ok = True
        self.record()
        self.answer(200, probe_answer(self.pid))

    def record(self, pid=None):
        with open(os.path.join(self.home, 'userdata', 'server-runtime.json'), 'w') as f:
            json.dump({'version': 1, 'pid': pid or self.pid, 'port': self.port,
                       'origin': f'http://127.0.0.1:{self.port}'}, f)

    def answer(self, status, body=b''):
        FakeT3.answer = (status, body)

    def send(self, text):
        self.sent.append(text)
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
        with open(os.path.join(self.home, 'userdata', 'server-runtime.json'), 'w') as f:
            json.dump({'version': 1, 'pid': 1, 'port': 3773, 'origin': 'http://[::1]:3773'}, f)
        self.assertEqual(read.runtime_record(self.home)[0], (1, 3773, '::1'))
        with open(os.path.join(self.home, 'userdata', 'server-runtime.json'), 'w') as f:
            json.dump({'version': 1, 'pid': 1, 'port': 3773, 'origin': 'http://100.64.0.1:3773'}, f)
        self.assertEqual(read.runtime_record(self.home)[0], (1, 3773, '127.0.0.1'))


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

    def test_server_down_alerts_once_per_episode_and_never_signals(self):
        self.server.shutdown()
        self.server.server_close()
        with mock.patch.object(os, 'kill', wraps=os.kill) as kill:
            for _ in range(10):
                self.check()
        self.assertTrue(all(sig == 0 for (_, sig), _ in kill.call_args_list), 'only signal 0 (exists?) is sent')
        self.assertEqual(len(self.sent), 1)
        self.assertIn('did not answer', self.sent[0])
        episode = self.state()['episode']
        self.assertTrue(episode['sent'])
        self.assertIn(episode['key'], ' '.join(self.lines))

    def test_a_restart_shorter_than_reads_is_quiet(self):
        self.check()
        os.unlink(os.path.join(self.home, 'userdata', 'server-runtime.json'))
        self.check()
        self.check()
        self.record()
        for _ in range(3):
            self.check()
        self.assertEqual(self.sent, [])

    def test_sleep_does_not_count(self):
        self.check()
        self.server.shutdown()
        self.server.server_close()
        for _ in range(5):
            self.clocks.tick(seconds=1, slept=3600)     # each read comes right after a resume
            self.check()
        self.assertEqual(self.sent, [])
        self.assertTrue(all('not counted' in line for line in self.lines))

    def test_a_stale_supervisor_heartbeat_alerts(self):
        with open(self.cfg['heartbeatFile'], 'w') as f:
            json.dump({'version': 1, 'writtenAt': '2026-01-01T00:00:00Z', 'intervalSeconds': 30}, f)
        for _ in range(6):
            self.check()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('supervisor heartbeat', self.sent[0])

    def test_a_failed_alert_is_tried_again_then_given_up(self):
        self.send_ok = False
        self.server.shutdown()
        self.server.server_close()
        for _ in range(12):
            self.check()
        self.assertEqual(len(self.sent), judge.MAX_TRIES)
        self.assertEqual(sum('not sent' in line for line in self.lines), judge.MAX_TRIES)
        self.assertEqual(sum('giving up' in line for line in self.lines), 1)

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

    def test_a_bad_section_exits_2_and_says_why(self):
        lines = []
        with self.machine({'home': self.home, 'reads': 1}):
            self.assertEqual(cli.main(['check'], say=lines.append), 2)
        self.assertIn('reads', lines[0])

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
