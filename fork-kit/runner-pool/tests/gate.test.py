"""dockergate, end to end through handle(): a request goes in on one side of a socket pair, a fake dockerd listens on
the other. Each refusal answers 403 with the gate's message and never reaches dockerd; what passes reaches it with the
API version pinned and the JSON written again (so a key dockerd would read is a key the gate judged). The requests are
what the docker CLI, buildx and Docker Compose (up --wait, ps -aq, top, port, down -v) send, and the raw forms the CLI
never sends (an unknown or duplicate key, a lower-case key Go would still read, endpoints off the list, framing
tricks). The live walls (dockerd's own refusals, the uid walls) are the proof's (proof/runner-pool-proof.py).

  python3 -I -B fork-kit/runner-pool/tests/gate.test.py
"""
import json, os, select, socket, sys, tempfile, threading, unittest

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, 'lib'))
import dockergate  # noqa: E402

JOB = '/var/lib/runner-pool/job/web-1'
IMG = 'python:3.12-alpine'
REFUSED = b'runner-pool dockergate: refused'


class Gate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.upstream = os.path.join(cls.tmp.name, 'dockerd.sock')
        cls.listener = socket.socket(socket.AF_UNIX)
        cls.listener.bind(cls.upstream)
        cls.listener.listen(8)
        cls.table = dockergate.routes(JOB)

    @classmethod
    def tearDownClass(cls):
        cls.listener.close()
        cls.tmp.cleanup()

    def ask(self, raw):
        """(status, what dockerd got or None). Whoever answers first, dockerd (accepted here) or the gate's 403."""
        client, server = socket.socketpair()
        t = threading.Thread(target=dockergate.handle, args=(server, self.upstream, self.table))
        t.start()
        client.sendall(raw)
        got = None
        ready, _, _ = select.select([client, self.listener], [], [])
        if self.listener in ready:
            up, _ = self.listener.accept()
            reader = dockergate.Reader(up)
            head = reader.until(b'\r\n\r\n', 1 << 16)
            _, _, headers = dockergate.parse_head(head)
            n = int(dockergate.one(headers, 'content-length') or 0)
            body = b''.join(reader.sized(n))
            got = (head.decode(), body)
            up.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}')
            up.close()
        answer = b''
        while True:
            data = client.recv(65536)
            if not data:
                break
            answer += data
        client.close()
        t.join()
        status = int(answer.split(b' ', 2)[1]) if answer.startswith(b'HTTP/1.1 ') else 0
        if status == 403:
            self.assertIn(REFUSED, answer)
            self.assertIsNone(got, 'a refused request reached dockerd')
        return status, got

    def req(self, method, path, body=None, headers=()):
        lines = [f'{method} {path} HTTP/1.1', 'Host: docker', *headers]
        data = b''
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            lines += ['Content-Type: application/json', f'Content-Length: {len(data)}']
        return ('\r\n'.join(lines) + '\r\n\r\n').encode() + data

    def passes(self, method, path, body=None):
        status, got = self.ask(self.req(method, path, body))
        self.assertEqual(status, 200, f'{method} {path} {body} was refused')
        return got

    def refused(self, method, path, body=None, raw=None):
        status, _ = self.ask(raw if raw is not None else self.req(method, path, body))
        self.assertEqual(status, 403, f'{method} {path} {body} passed')

    def create(self, host=None, **more):
        body = {'Image': IMG, 'Cmd': ['true'], **more}
        if host is not None:
            body['HostConfig'] = host
        return body

    # ---- what clients send ----------------------------------------------------------------------------------------

    def test_cli_and_compose_requests_pass(self):
        q = '%7B%22label%22%3A%7B%22com.docker.compose.project%3Dp%22%3Atrue%7D%7D'
        for method, path, body in [
            ('GET', '/_ping', None), ('GET', '/v1.51/version', None), ('GET', '/info', None),
            ('POST', f'/v1.47/images/create?fromImage={IMG}', None),
            ('POST', '/v1.47/containers/create?name=p-web-1', self.create(
                {'Binds': [f'{JOB}/ctx:/ctx:ro'], 'NetworkMode': 'p_default', 'PidsLimit': 0, 'PortBindings': {'8000/tcp': [
                    {'HostIp': '', 'HostPort': ''}]}, 'Mounts': [{'Type': 'volume', 'Source': 'p_data',
                                                                  'Target': '/data', 'VolumeOptions': {}}]},
                Healthcheck={'Test': ['CMD', 'true'], 'Interval': 1000000000}, Labels={'a': 'b'},
                NetworkingConfig={'EndpointsConfig': {'p_default': {'Aliases': ['web']}}})),
            # Compose: up --wait, ps -aq, top, port, down -v.
            ('GET', f'/v1.47/containers/json?all=1&filters={q}', None),
            ('GET', '/v1.47/containers/abc/json', None),
            ('GET', '/v1.47/containers/abc/top?ps_args=-ef', None),
            ('GET', '/v1.47/containers/abc/top', None),
            ('GET', f'/v1.47/networks?filters={q}', None),
            ('GET', '/v1.47/networks/p_default', None),
            ('POST', '/v1.47/networks/create', {'Name': 'p_default', 'CheckDuplicate': True, 'Driver': 'bridge',
                                                'Labels': {'com.docker.compose.network': 'default'}}),
            ('POST', '/v1.47/networks/p_default/connect', {'Container': 'abc', 'EndpointConfig': {
                'Aliases': ['web']}}),
            ('POST', '/v1.47/networks/p_default/disconnect', {'Container': 'abc', 'Force': True}),
            ('DELETE', '/v1.47/networks/p_default', None),
            ('POST', '/v1.47/volumes/create', {'Name': 'p_data', 'Driver': 'local', 'Labels': {'x': 'y'}}),
            ('GET', f'/v1.47/volumes?filters={q}', None),
            ('GET', '/v1.47/volumes/p_data', None),
            ('DELETE', '/v1.47/volumes/p_data?force=1', None),
            ('POST', '/v1.47/containers/abc/stop?t=10', None),
            ('DELETE', '/v1.47/containers/abc?v=1&force=1', None),
            ('POST', '/v1.47/containers/abc/exec', {'Cmd': ['true'], 'AttachStdout': True}),
        ]:
            with self.subTest(path=path):
                head, sent = self.passes(method, path, body)
                self.assertTrue(head.split(' ')[1].startswith(f'/v{dockergate.API}/'), head)
                if body is not None:
                    self.assertEqual(json.loads(sent), body)

    def test_json_is_written_again(self):
        """dockerd gets the parsed JSON re-encoded, never the client's bytes (whitespace and escapes differ)."""
        raw = b'{"Image" :  "python:3.12-alpine",\n "Cmd": ["\\u0074rue"]}'
        _, sent = self.passes('POST', '/containers/create', raw)
        self.assertEqual(sent, b'{"Image":"python:3.12-alpine","Cmd":["true"]}')

    # ---- refusals: containers -------------------------------------------------------------------------------------

    def test_container_walls(self):
        for what, host in [
            ('privileged', {'Privileged': True}),
            ('seccomp', {'SecurityOpt': ['seccomp=unconfined']}),
            ('apparmor', {'SecurityOpt': ['apparmor=unconfined']}),
            ('label', {'SecurityOpt': ['label=disable']}),
            ('systempaths', {'SecurityOpt': ['systempaths=unconfined']}),
            ('no-new-privileges off', {'SecurityOpt': ['no-new-privileges=false']}),
            ('cap-add', {'CapAdd': ['SYS_ADMIN']}),
            ('device', {'Devices': [{'PathOnHost': '/dev/kmsg', 'PathInContainer': '/dev/kmsg'}]}),
            ('device rule', {'DeviceCgroupRules': ['c 1:11 rwm']}),
            ('gpus', {'DeviceRequests': [{'Count': -1, 'Capabilities': [['gpu']]}]}),
            ('host ipc', {'IpcMode': 'host'}), ('host pid', {'PidMode': 'host'}),
            ('host net', {'NetworkMode': 'host'}), ('host userns', {'UsernsMode': 'host'}),
            ('host uts', {'UTSMode': 'host'}), ('host cgroupns', {'CgroupnsMode': 'host'}),
            ('bind /', {'Binds': ['/:/host']}), ('bind /etc', {'Binds': ['/etc:/x']}),
            ('bind next to the job', {'Binds': [JOB + 'x:/x']}),
            ('bind out with ..', {'Binds': [f'{JOB}/../web-2:/x']}),
            ('mount /etc', {'Mounts': [{'Type': 'bind', 'Source': '/etc', 'Target': '/x'}]}),
            ('volume over a host path', {'Mounts': [{'Type': 'volume', 'Target': '/x', 'VolumeOptions': {
                'DriverConfig': {'Name': 'local', 'Options': {'type': 'none', 'o': 'bind', 'device': '/etc'}}}}]}),
            ('sysctl', {'Sysctls': {'net.ipv4.ip_forward': '1'}}), ('cgroup parent', {'CgroupParent': '/'}),
            ('runtime', {'Runtime': 'runc'}), ('oom-kill-disable', {'OomKillDisable': True}),
            ('pids-limit -1', {'PidsLimit': -1}), ('pids-limit -2', {'PidsLimit': -2}), ('masked paths', {'MaskedPaths': []}),
            ('lower-case privileged (Go reads it)', {'privileged': True}),
            ('unknown field', {'Bogus': True}),
        ]:
            with self.subTest(what):
                self.refused('POST', '/v1.47/containers/create', self.create(host))

    def test_json_shape(self):
        self.refused('POST', '/containers/create', b'{"Image":"a","Image":"b"}')
        self.refused('POST', '/containers/create', b'{"Image":"a","image":"b"}')
        self.refused('POST', '/containers/create', b'{"Image":"a","HostConfig":{"Memory":NaN}}')
        self.refused('POST', '/containers/create', b'["Image"]')
        self.refused('POST', '/containers/create', b'{"Image":')
        self.refused('POST', '/containers/abc/exec', {'Cmd': ['true'], 'Privileged': True})

    def test_networks_and_volumes(self):
        self.refused('POST', '/networks/create', {'Name': 'n', 'Driver': 'macvlan'})
        self.refused('POST', '/networks/create', {'Name': 'n', 'Options': {'com.docker.network.bridge.name': 'x'}})
        self.refused('POST', '/networks/create', {'Name': 'n', 'Ingress': True})
        self.refused('POST', '/networks/n/connect', {'Container': 'a', 'EndpointConfig': {'DriverOpts': {'a': 'b'}}})
        self.refused('POST', '/volumes/create', {'Name': 'v', 'DriverOpts': {'o': 'bind', 'device': '/etc'}})
        self.refused('POST', '/volumes/create', {'Name': 'v', 'Driver': 'nfs'})

    def test_endpoints_off_the_list(self):
        for method, path in [('GET', '/plugins'), ('POST', '/plugins/pull'), ('GET', '/swarm'), ('GET', '/secrets'),
                             ('GET', '/configs'), ('GET', '/nodes'), ('GET', '/services'), ('GET', '/system/df'),
                             ('POST', '/containers/prune'), ('POST', '/volumes/prune'), ('POST', '/build/prune'),
                             ('GET', '/containers/abc/archive?path=/'), ('PUT', '/containers/abc/archive?path=/'),
                             ('GET', '/containers/abc/export'), ('POST', '/containers/abc/update'),
                             ('POST', '/containers/abc/commit'), ('POST', '/images/a/push'), ('POST', '/auth'),
                             ('GET', '/containers/abc/top?ps_args=-o%20pid%2Cargs%20-e'),
                             ('GET', '/containers/abc/top?ps_args=--file%3D/etc/shadow'),
                             ('POST', '/build?bogus=1'),
                             ('GET', '/containers/../plugins'), ('GET', '/containers/%2e%2e/plugins'),
                             ('GET', '//plugins'), ('GET', '/containers/json?all=1;filters=x'),
                             ('GET', '/containers/json?all=1&all=1')]:
            with self.subTest(path=path):
                self.refused(method, path)

    def test_classic_build_network_host(self):
        for mode in ('host', 'container:abc', 'HOST'):
            with self.subTest(mode):
                self.refused('POST', f'/build?networkmode={mode}', raw=(
                    f'POST /build?networkmode={mode} HTTP/1.1\r\nHost: docker\r\nContent-Type: application/x-tar\r\n'
                    'Content-Length: 0\r\n\r\n').encode())

    def test_network_never_host(self):
        for net in ('host', 'HOST', 'abc123', 'deadbeef'):
            with self.subTest(net):
                self.refused('POST', '/containers/create', self.create({'NetworkMode': net}))
                self.refused('POST', '/containers/create', self.create(
                    NetworkingConfig={'EndpointsConfig': {net: {}}}))
                self.refused('POST', f'/networks/{net}/connect', {'Container': 'a'})
        self.passes('POST', '/containers/create', self.create({'NetworkMode': 'proj_default'},
                                                              NetworkingConfig={'EndpointsConfig': {'proj_default': {}}}))
        self.passes('POST', '/networks/proj_default/connect', {'Container': 'a'})
        # NetworkID names the network ahead of its key: never set by a client.
        nid = {'proj_default': {'NetworkID': 'host'}}
        self.refused('POST', '/containers/create', self.create({'NetworkMode': 'proj_default'},
                                                               NetworkingConfig={'EndpointsConfig': nid}))
        self.refused('POST', '/networks/proj_default/connect', {'Container': 'a', 'EndpointConfig': nid['proj_default']})

    def upgrade(self, answer, then):
        """An upgrade request with `then` sent right behind it; dockerd answers `answer` and keeps the connection.
        (what reached dockerd after the request, what the client got)."""
        client, server = socket.socketpair()
        t = threading.Thread(target=dockergate.handle, args=(server, self.upstream, self.table))
        t.start()
        client.sendall(self.req('POST', '/containers/abc/attach?stream=1&stdout=1',
                                headers=('Connection: Upgrade', 'Upgrade: tcp')) + then)
        up, _ = self.listener.accept()
        reader = dockergate.Reader(up)
        reader.until(b'\r\n\r\n', 1 << 16)
        up.sendall(answer)
        after = bytes(reader.buf)
        up.settimeout(5)
        try:
            while True:
                data = up.recv(65536)
                if not data:
                    break
                after += data
                if answer.startswith(b'HTTP/1.1 101'):
                    break
        except socket.timeout:
            self.fail('the gate kept the connection to dockerd open')
        up.close()
        got = b''
        while True:
            data = client.recv(65536)
            if not data:
                break
            got += data
        client.close()
        t.join()
        return after, got

    def test_upgrade_only_after_dockerd_switched(self):
        evil = self.req('POST', '/containers/create', self.create({'Privileged': True}))
        for answer in (b'HTTP/1.1 404 Not Found\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}',
                       b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n',
                       b'HTTP/1.1 500 Error\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n'):
            with self.subTest(answer[:12]):
                after, got = self.upgrade(answer, evil)
                self.assertEqual(after, b'', 'bytes after a failed upgrade reached dockerd')
                self.assertIn(b'Connection: close', got)
        after, got = self.upgrade(b'HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n\r\nout', b'in')
        self.assertEqual(after, b'in')
        self.assertTrue(got.endswith(b'out'))

    def test_framing(self):
        for what, raw in [
            ('both lengths', b'POST /containers/create HTTP/1.1\r\nContent-Length: 2\r\nTransfer-Encoding: chunked'
                             b'\r\n\r\n{}'),
            ('length twice', b'POST /containers/create HTTP/1.1\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}'),
            ('gzip coding', b'POST /containers/create HTTP/1.1\r\nTransfer-Encoding: gzip\r\n\r\n'),
            ('bare LF', b'GET /info HTTP/1.1\nHost: docker\r\n\r\n'),
            ('folded header', b'GET /info HTTP/1.1\r\nHost: docker\r\n x\r\n\r\n'),
            ('HTTP/1.0', b'GET /info HTTP/1.0\r\n\r\n'),
            ('a body where none goes', b'GET /info HTTP/1.1\r\nContent-Length: 2\r\n\r\n{}'),
            ('Expect', b'POST /containers/create HTTP/1.1\r\nExpect: 100-continue\r\nContent-Length: 2\r\n\r\n{}'),
        ]:
            with self.subTest(what):
                self.refused(None, None, raw=raw)


if __name__ == '__main__':
    unittest.main()
