"""Tests for fork-kit/common/t3_codex_usage_relay.py: both ends of the outbound Codex usage relay
(serve/ask on the receiving host and connect on the outbound machine). No SSH daemon, no network.

  python3 -I -B fork-kit/common/tests/t3_codex_usage_relay.test.py
"""
import datetime
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest

COMMON = Path(__file__).resolve().parents[1]
RELAY_PATH = COMMON / 't3_codex_usage_relay.py'
READER_PATH = COMMON / 't3_codex_usage.py'
sys.path.insert(0, str(COMMON))
import t3_codex_usage  # noqa: E402
import t3_codex_usage_relay as relay  # noqa: E402

NOW = datetime.datetime(2026, 12, 27, 12, 0, tzinfo=datetime.timezone.utc)


def wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def accepts(sock_path):
    """True once a server listens on the socket. A stale socket file refuses. Its inode number says nothing:
    ext4 gives the new socket the number the unlinked stale one had."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        try:
            probe.connect(str(sock_path))
        except (FileNotFoundError, ConnectionRefusedError):
            return False
    return True


def stop_proc(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass


class UsageRelayTest(unittest.TestCase):
    def setUp(self):
        # Short prefix in /tmp so AF_UNIX socket paths stay well below the 108-byte limit.
        self.tmp = Path(tempfile.mkdtemp(prefix='ur-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state_dir = self.tmp / 'state'
        self.bridge_cfg = self.tmp / 'bridge.json'
        self.write_json(self.bridge_cfg, {
            'peers': ['peer-a', 'peer-b'],
            'stateDir': str(self.state_dir),
            'askTimeoutSeconds': 2.0,
            'serveTimeoutSeconds': 1.5,
        })

    def write_json(self, path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def write_script(self, name, body):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8')
        return path

    def write_codex_cache(self, home, instance, used, age_min=5, email='user@example.com', workspace='ws-secret-1'):
        checked = (NOW - datetime.timedelta(minutes=age_min)).isoformat()
        week = {
            'id': 'primary', 'kind': 'weekly', 'label': 'Weekly', 'usedPercent': used,
            'windowDurationMins': 10080, 'resetsAt': (NOW + datetime.timedelta(days=3)).isoformat(),
        }
        self.write_json(Path(home) / 'caches' / f'{instance}.json', {
            'driver': 'codex',
            'auth': {
                'status': 'authenticated', 'email': email, 'workspaceId': workspace,
                'accessToken': 'tok_secret_value_12345', 'refreshToken': 'rt_secret_67890',
            },
            'usageLimits': {'checkedAt': checked, 'windows': [week]},
        })

    def start_connect_to_serve(self, peer, client_cfg_path):
        """Start `connect --once` whose sshCommand spawns `serve <peer>` directly over stdio."""
        proc = subprocess.Popen(
            [sys.executable, '-I', '-B', str(RELAY_PATH), 'connect', '--config', str(client_cfg_path), '--once'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(stop_proc, proc)
        sock = self.state_dir / f'{peer}.sock'

        self.assertTrue(wait_for(lambda: accepts(sock), timeout=5.0), f'no server on {sock}; proc={proc.poll()}')
        return proc, sock

    def ask_cmd(self, peer, cfg_path=None):
        return [
            sys.executable, '-I', '-B', str(RELAY_PATH),
            'ask', peer, '--config', str(cfg_path or self.bridge_cfg),
        ]

    def test_end_to_end_relay_feeds_shared_usage_and_keeps_secrets_local(self):
        local_home = self.tmp / 'local-t3'
        remote_home = self.tmp / 'remote-t3'
        self.write_codex_cache(local_home, 'codex_shared', 97, age_min=60)
        self.write_codex_cache(remote_home, 'codex_shared', 5, age_min=2)

        # Wrap real t3_codex_usage.py to emit a stderr warning too: stderr must never cross the relay.
        noisy_reader = self.write_script('noisy_reader.py', (
            'import subprocess, sys\n'
            'sys.stderr.write("secret-stderr-token-must-not-cross\\n")\n'
            'sys.stderr.flush()\n'
            f'r = subprocess.run([sys.executable, "-I", "-B", {str(READER_PATH)!r}, *sys.argv[1:]],\n'
            '                   input=sys.stdin.buffer.read(), capture_output=True, check=True)\n'
            'sys.stdout.buffer.write(r.stdout)\n'
        ))
        client_cfg = self.write_json(self.tmp / 'client.json', {
            'sshCommand': [
                sys.executable, '-I', '-B', str(RELAY_PATH),
                'serve', 'peer-a', '--config', str(self.bridge_cfg),
            ],
            'allowedInstances': ['codex_shared'],
            't3Home': str(remote_home),
            'reader': str(noisy_reader),
            'lockFile': str(self.tmp / 'client.lock'),
        })
        self.start_connect_to_serve('peer-a', client_cfg)

        # Direct ask checks the raw JSON crossing the relay contains no email, raw workspace id, token or stderr.
        req = {'instanceId': 'codex_shared', 'now': NOW.isoformat(), 'usage': {'maxUsedPercent': 95}}
        res = subprocess.run(self.ask_cmd('peer-a'), input=json.dumps(req), capture_output=True, text=True, check=True)
        raw_out = res.stdout
        for forbidden in ('user@example.com', 'ws-secret-1', 'tok_secret_value_12345', 'rt_secret_67890',
                          'secret-stderr-token-must-not-cross'):
            self.assertNotIn(forbidden, raw_out)
        parsed = json.loads(raw_out)
        self.assertIsNone(parsed['hold'])
        self.assertEqual(len(parsed['readings']), 1)
        self.assertEqual(parsed['readings'][0]['instanceId'], 'codex_shared')

        # SharedUsage picks the newer remote reading (5%) to clear the stale local 97% hold on the same account.
        usage_cfg = {
            'cacheDir': str(local_home / 'caches'),
            'remoteCodexUsage': {'env-a': self.ask_cmd('peer-a')},
        }
        shared = t3_codex_usage.SharedUsage()
        self.assertIsNone(shared.problem(usage_cfg, None, 'codex_shared', NOW))
        self.assertIsNone(shared.problem(usage_cfg, 'env-a', 'codex_shared', NOW))

    def test_unknown_field_arrives_whole(self):
        future_reader = self.write_script('future_reader.py', (
            'import json, sys\n'
            'req = json.load(sys.stdin)\n'
            'assert req["instanceId"] == "codex_a"\n'
            'print(json.dumps({\n'
            '    "hold": None,\n'
            '    "readings": [],\n'
            '    "futureField": {"nested": [1, True, "ok"], "flag": False},\n'
            '    "schemaVersion": 42,\n'
            '}))\n'
        ))
        client_cfg = self.write_json(self.tmp / 'client-future.json', {
            'sshCommand': [
                sys.executable, '-I', '-B', str(RELAY_PATH),
                'serve', 'peer-a', '--config', str(self.bridge_cfg),
            ],
            'allowedInstances': ['codex_a'],
            'reader': str(future_reader),
            'lockFile': str(self.tmp / 'future.lock'),
        })
        self.start_connect_to_serve('peer-a', client_cfg)

        req = {'instanceId': 'codex_a', 'now': NOW.isoformat(), 'usage': {}}
        res = subprocess.run(self.ask_cmd('peer-a'), input=json.dumps(req), capture_output=True, text=True, check=True)
        ans = json.loads(res.stdout)
        self.assertEqual(ans, {
            'hold': None,
            'readings': [],
            'futureField': {'nested': [1, True, 'ok'], 'flag': False},
            'schemaVersion': 42,
        })

    def test_allowed_names_come_from_config_not_code(self):
        # Instance ID rule matches t3_codex_usage.valid_instance_id.
        for sample in ('codex', 'codex_2', 'codex_a1b2c3d4-0001', '', '1bad', '../evil', 'a' * 65):
            self.assertEqual(relay.valid_instance_id(sample), t3_codex_usage.valid_instance_id(sample), sample)

        # Unconfigured peer name is refused by both serve and ask (exit 2).
        for mode in ('serve', 'ask'):
            r = subprocess.run(
                [sys.executable, '-I', '-B', str(RELAY_PATH), mode, 'unlisted-peer',
                 '--config', str(self.bridge_cfg)],
                input='{}', capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 2, (mode, r.stderr))
            self.assertEqual(r.stdout, '')

        # Unknown key or invalid peer name in bridge config is refused (exit 2).
        for bad in ({'peers': ['peer-a'], 'typo': 1}, {'peers': ['../escape']}, {'peers': []}):
            bad_cfg = self.write_json(self.tmp / 'bad-bridge.json', bad)
            with self.assertRaises(relay.ConfigError):
                relay.load_bridge_config(bad_cfg)

        # An unconfigured instanceId returns a fixed hold, and the reader never hears that name. A reader from before
        # `readings` adds none, one that fails leaves the link up, and no other field is passed on as that name's.
        asked = self.tmp / 'asked'
        spy_reader = self.write_script('spy_reader.py', (
            'import json, sys\nfrom pathlib import Path\n'
            f'log = Path({str(asked)!r})\nfirst = not log.exists()\n'
            'with log.open("a") as f:\n    f.write(json.load(sys.stdin)["instanceId"] + "\\n")\n'
            'print(\'{"hold": null, "about": "codex_allowed"}\' if first else "broken")\n'
        ))
        client_cfg = self.write_json(self.tmp / 'client-allow.json', {
            'sshCommand': [
                sys.executable, '-I', '-B', str(RELAY_PATH),
                'serve', 'peer-a', '--config', str(self.bridge_cfg),
            ],
            'allowedInstances': ['codex_allowed'],
            'reader': str(spy_reader),
            'lockFile': str(self.tmp / 'allow.lock'),
        })
        self.start_connect_to_serve('peer-a', client_cfg)

        req = {'instanceId': 'codex_other', 'now': NOW.isoformat(), 'usage': {}}
        for _ in range(2):
            res = subprocess.run(
                self.ask_cmd('peer-a'), input=json.dumps(req), capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(res.stdout), {'hold': 'Unconfigured Codex instance'})
        self.assertEqual(asked.read_text(), 'codex_allowed\n' * 2)

    def test_an_account_with_another_name_on_the_peer_is_judged_by_its_newest_reading(self):
        local_home, remote_home = self.tmp / 'local-t3', self.tmp / 'remote-t3'
        self.write_codex_cache(local_home, 'codex_here', 5, age_min=60)
        self.write_codex_cache(local_home, 'codex_only_here', 5, age_min=60, email='here@example.com')
        self.write_codex_cache(remote_home, 'codex_there', 97, age_min=2)
        self.write_codex_cache(remote_home, 'codex_unlisted', 50, age_min=2, email='other@example.com')
        client_cfg = self.write_json(self.tmp / 'client-names.json', {
            'sshCommand': [
                sys.executable, '-I', '-B', str(RELAY_PATH),
                'serve', 'peer-a', '--config', str(self.bridge_cfg),
            ],
            'allowedInstances': ['codex_there'],
            't3Home': str(remote_home),
            'lockFile': str(self.tmp / 'names.lock'),
        })
        self.start_connect_to_serve('peer-a', client_cfg)

        for name, hold in (('codex_there', 'codex_there is full (Weekly 97%)'),
                           ('codex_here', 'Unconfigured Codex instance'),
                           ('codex_unlisted', 'Unconfigured Codex instance')):
            req = {'instanceId': name, 'now': NOW.isoformat(), 'usage': {}}
            res = subprocess.run(
                self.ask_cmd('peer-a'), input=json.dumps(req), capture_output=True, text=True, check=True)
            answer = json.loads(res.stdout)
            self.assertEqual((answer['hold'], [r['instanceId'] for r in answer.get('readings', ())]),
                             (hold, ['codex_there']))

        usage_cfg = {'cacheDir': str(local_home / 'caches'), 'remoteCodexUsage': {'env-a': self.ask_cmd('peer-a')}}
        shared = t3_codex_usage.SharedUsage()
        self.assertEqual(
            [shared.problem(usage_cfg, env, name, NOW) for env, name in (
                (None, 'codex_only_here'), (None, 'codex_here'), ('env-a', 'codex_here'))],
            [None, 'codex_here is full (Weekly 97%)', 'Unconfigured Codex instance'])

    def scripted_peer(self, name, body):
        """A reader command that runs `body` with `name` (the asked instance), `count` (earlier questions) and `full`
        (an answer with a newer 97% reading of the account of `codex_a`)."""
        home = self.tmp / f'{name}-home'
        self.write_codex_cache(home, 'codex_a', 97, age_min=2)
        reading = t3_codex_usage.account_readings({}, NOW, home)
        log = self.tmp / f'{name}.log'
        script = self.write_script(f'{name}.py', (
            'import json, sys\nfrom pathlib import Path\n'
            f'log = Path({str(log)!r})\nname = json.load(sys.stdin)["instanceId"]\n'
            'count = len(log.read_text().split()) if log.exists() else 0\n'
            'with log.open("a") as f:\n    f.write(name + "\\n")\n'
            f'full = {{"hold": "codex_a is full (Weekly 97%)", "readings": {reading!r}}}\n' + body))
        return [sys.executable, '-I', '-B', str(script)], log

    def test_an_older_relay_that_does_not_know_the_first_name_is_asked_again_with_the_next(self):
        local_home = self.tmp / 'local-t3'
        self.write_codex_cache(local_home, 'codex_a', 5, age_min=60)
        self.write_codex_cache(local_home, 'codex_only_here', 5, age_min=60, email='here@example.com')
        command, log = self.scripted_peer('old-relay', (
            'print(json.dumps(full if name == "codex_a" else {"hold": "Unconfigured Codex instance"}))\n'))
        usage_cfg = {'cacheDir': str(local_home / 'caches'), 'remoteCodexUsage': {'env-a': command}}
        shared = t3_codex_usage.SharedUsage()
        self.assertEqual(
            [shared.problem(usage_cfg, None, name, NOW) for name in (
                'codex_only_here', 'codex_only_here', 'codex_a', 'codex_a')],
            [None, None, *['codex_a is full (Weekly 97%)'] * 2])
        self.assertEqual(log.read_text().split(), ['codex_only_here', 'codex_a'])

    def test_a_failed_later_question_keeps_the_readings_of_the_pass_but_still_holds(self):
        local_home = self.tmp / 'local-t3'
        self.write_codex_cache(local_home, 'codex_a', 5, age_min=60)
        command, _ = self.scripted_peer('flaky', 'print(json.dumps(full)) if count == 0 else sys.exit(1)\n')
        usage_cfg = {'cacheDir': str(local_home / 'caches'), 'remoteCodexUsage': {'env-a': command}}
        shared = t3_codex_usage.SharedUsage()
        full = 'codex_a is full (Weekly 97%)'
        self.assertEqual(shared.problem(usage_cfg, 'env-a', 'codex_a', NOW), full)
        # The machine that failed stays held: its kept reading is not its answer.
        for name in ('codex_b', 'codex_a'):
            self.assertIn('did not return a reading', shared.problem(usage_cfg, 'env-a', name, NOW))
        self.assertEqual(shared.problem(usage_cfg, None, 'codex_a', NOW), full)

    def test_an_ssh_command_notices_a_dead_link_unless_it_sets_its_own_check(self):
        interval, count = ['-o', 'ServerAliveInterval=15'], ['-o', 'ServerAliveCountMax=3']
        windows_ssh = 'C:\\Windows\\System32\\OpenSSH\\ssh.exe'
        for command, expected in (
            (['ssh', '-T', 'relay-host'], ['ssh', *interval, *count, '-T', 'relay-host']),
            ([windows_ssh, 'relay-host'], [windows_ssh, *interval, *count, 'relay-host']),
            (['ssh', '-oserveraliveinterval=5', 'relay-host'],
             ['ssh', *count, '-oserveraliveinterval=5', 'relay-host']),
            (['own-transport', 'relay-host'], ['own-transport', 'relay-host']),
        ):
            cfg = self.write_json(self.tmp / 'client-ssh.json', {
                'sshCommand': command, 'allowedInstances': ['codex_a']})
            self.assertEqual(relay.load_client_config(cfg)['sshCommand'], expected)

    def test_size_limit_invalid_json_and_timeouts_fail_closed(self):
        cases = (
            ('oversized', 'import json; print(json.dumps({"hold": None, "pad": "x" * 40000}))\n'),
            ('non_json', 'print("not json at all")\n'),
            ('non_object', 'print("[1, 2, 3]")\n'),
            ('nan_number', 'print(\'{"hold": null, "n": NaN}\')\n'),
            ('reader_exit_1', 'import sys; sys.exit(1)\n'),
            ('partial_stall', 'import sys, time; sys.stdout.write(\'{"hold":\'); sys.stdout.flush(); time.sleep(10)\n'),
        )
        fast_bridge = self.write_json(self.tmp / 'fast-bridge.json', {
            'peers': ['peer-a'],
            'stateDir': str(self.state_dir),
            'askTimeoutSeconds': 0.8,
            'serveTimeoutSeconds': 0.5,
        })
        for label, body in cases:
            with self.subTest(case=label):
                bad_peer = self.write_script(f'peer_{label}.py', (
                    'import sys\n'
                    'sys.stdin.readline()\n'
                    + body
                ))
                # Connect serve directly to the misbehaving peer script over stdio pipes.
                srv = subprocess.Popen(
                    [sys.executable, '-I', '-B', str(RELAY_PATH), 'serve', 'peer-a', '--config', str(fast_bridge)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                peer = subprocess.Popen(
                    [sys.executable, '-I', '-B', str(bad_peer)],
                    stdin=srv.stdout, stdout=srv.stdin, stderr=subprocess.PIPE,
                )
                srv.stdout.close()
                srv.stdin.close()
                try:
                    sock = self.state_dir / 'peer-a.sock'
                    self.assertTrue(wait_for(sock.exists, timeout=3.0))
                    t0 = time.monotonic()
                    hold, readings = t3_codex_usage.usage_answer(
                        {'remoteCodexUsage': {'env-a': self.ask_cmd('peer-a', fast_bridge)}},
                        'env-a', 'codex_a', NOW,
                    )
                    elapsed = time.monotonic() - t0
                    self.assertIn('did not return a reading', hold)
                    self.assertEqual(readings, [])
                    self.assertLess(elapsed, 3.0, f'{label} hung past timeout')
                finally:
                    stop_proc(peer)
                    stop_proc(srv)

    def test_private_socket_and_one_server_per_name(self):
        reader = self.write_script('ok_reader.py', 'print(\'{"hold": null, "readings": []}\')\n')
        client_cfg = self.write_json(self.tmp / 'client-one.json', {
            'sshCommand': [
                sys.executable, '-I', '-B', str(RELAY_PATH),
                'serve', 'peer-a', '--config', str(self.bridge_cfg),
            ],
            'allowedInstances': ['codex_a'],
            'reader': str(reader),
            'lockFile': str(self.tmp / 'one.lock'),
        })
        self.start_connect_to_serve('peer-a', client_cfg)

        dir_mode = stat.S_IMODE(os.lstat(self.state_dir).st_mode)
        sock_mode = stat.S_IMODE(os.lstat(self.state_dir / 'peer-a.sock').st_mode)
        self.assertEqual(dir_mode & 0o077, 0, oct(dir_mode))
        self.assertEqual(sock_mode & 0o077, 0, oct(sock_mode))

        # A second serve for the same peer is refused and leaves the running socket intact.
        dup_srv = subprocess.run(
            [sys.executable, '-I', '-B', str(RELAY_PATH), 'serve', 'peer-a', '--config', str(self.bridge_cfg)],
            input=b'', capture_output=True, timeout=3,
        )
        self.assertEqual(dup_srv.returncode, 1)
        self.assertIn(b'already running', dup_srv.stderr)

        # A second connect using the same lockFile is refused.
        dup_conn = subprocess.run(
            [sys.executable, '-I', '-B', str(RELAY_PATH), 'connect', '--config', str(client_cfg), '--once'],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=3,
        )
        self.assertEqual(dup_conn.returncode, 1)
        self.assertIn(b'already running', dup_conn.stderr)

        # The original server still answers.
        req = {'instanceId': 'codex_a', 'now': NOW.isoformat(), 'usage': {}}
        res = subprocess.run(self.ask_cmd('peer-a'), input=json.dumps(req), capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(res.stdout), {'hold': None, 'readings': []})

    def test_state_stale_socket_stale_lock_halfway_stop_and_no_peer(self):
        # 1. No peer at all: usage_answer reports "no reading", never None.
        cfg_usage = {'remoteCodexUsage': {'env-a': self.ask_cmd('peer-a')}}
        hold, readings = t3_codex_usage.usage_answer(cfg_usage, 'env-a', 'codex_a', NOW)
        self.assertIn('did not return a reading', hold)
        self.assertEqual(readings, [])

        # 2. Start server+client, then SIGKILL both so a stale socket and stale locks remain on disk.
        reader = self.write_script('ok_reader2.py', 'print(\'{"hold": null, "readings": []}\')\n')
        client_cfg = self.write_json(self.tmp / 'client-state.json', {
            'sshCommand': [
                sys.executable, '-I', '-B', str(RELAY_PATH),
                'serve', 'peer-a', '--config', str(self.bridge_cfg),
            ],
            'allowedInstances': ['codex_a'],
            'reader': str(reader),
            'lockFile': str(self.tmp / 'state-client.lock'),
        })
        proc, sock = self.start_connect_to_serve('peer-a', client_cfg)

        # Find and SIGKILL both connect and its serve child (via a standalone serve for exact control).
        stop_proc(proc)
        self.assertFalse(sock.exists(), 'SIGTERM on serve should unlink its socket')

        # Now start serve directly and SIGKILL it to simulate power loss / OOM kill leaving a stale socket.
        r_fd, w_fd = os.pipe()
        srv = subprocess.Popen(
            [sys.executable, '-I', '-B', str(RELAY_PATH), 'serve', 'peer-a', '--config', str(self.bridge_cfg)],
            stdin=r_fd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        os.close(r_fd)
        self.addCleanup(os.close, w_fd)
        self.assertTrue(wait_for(sock.exists, timeout=3.0))
        srv.send_signal(signal.SIGKILL)
        srv.wait(timeout=3)
        stop_proc(srv)
        self.assertTrue(sock.exists(), 'SIGKILL leaves a stale socket on disk')
        self.assertFalse(accepts(sock), 'nothing listens on the stale socket')
        self.assertTrue((self.state_dir / 'peer-a.lock').exists())

        # Ask against the stale socket must fail closed as "no reading", never "no hold".
        hold, readings = t3_codex_usage.usage_answer(cfg_usage, 'env-a', 'codex_a', NOW)
        self.assertIn('did not return a reading', hold)
        self.assertEqual(readings, [])

        # Starting connect+serve again recovers over the stale socket and stale lock files.
        proc2, sock2 = self.start_connect_to_serve('peer-a', client_cfg)

        # A local caller that connects and drops or sends garbage does not kill serve.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw_client:
            raw_client.connect(str(sock2))
            raw_client.sendall(b'not-json\n')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw_client:
            raw_client.connect(str(sock2))

        hold, readings = t3_codex_usage.usage_answer(cfg_usage, 'env-a', 'codex_a', NOW)
        self.assertIsNone(hold)
        self.assertEqual(readings, [])
        stop_proc(proc2)

    def test_old_peer_answering_only_hold_still_works(self):
        local_home = self.tmp / 'old-local-t3'
        self.write_codex_cache(local_home, 'codex_a', 5, age_min=2)
        old_reader = self.write_script('old_reader.py', (
            'import json, sys\n'
            'req = json.load(sys.stdin)\n'
            'print(json.dumps({"hold": "codex_a is full (Weekly 97%)" if req["instanceId"] == "codex_a" else None}))\n'
        ))
        client_cfg = self.write_json(self.tmp / 'client-old.json', {
            'sshCommand': [
                sys.executable, '-I', '-B', str(RELAY_PATH),
                'serve', 'peer-a', '--config', str(self.bridge_cfg),
            ],
            'allowedInstances': ['codex_a', 'codex_b'],
            'reader': str(old_reader),
            'lockFile': str(self.tmp / 'old.lock'),
        })
        self.start_connect_to_serve('peer-a', client_cfg)

        usage_cfg = {
            'cacheDir': str(local_home / 'caches'),
            'remoteCodexUsage': {'env-old': self.ask_cmd('peer-a')},
        }
        shared = t3_codex_usage.SharedUsage()
        self.assertEqual(shared.problem(usage_cfg, 'env-old', 'codex_a', NOW), 'codex_a is full (Weekly 97%)')
        self.assertIsNone(shared.problem(usage_cfg, 'env-old', 'codex_b', NOW))


if __name__ == '__main__':
    unittest.main()
