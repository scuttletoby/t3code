"""Shared by the playtest-web tests: a project file, a state folder and a worktree of their own in a temporary folder,
and a small dev server. No root, no network beyond 127.0.0.1.

The kit reads the project file at its fixed folder; a test points config.CONFIG_DIR at a folder in the temporary
folder, owned by the user who runs it (config.OWNER_UID). The steps run in this process (steps.main with an
environment of the test's own, as T3 would pass it); the supervisor a claim starts is a real process of the kit's
bin/playtest-web, in its own session, as on a host. Every server a test starts is stopped by its mark at the end."""
import contextlib, io, json, os, shutil, signal, socket, sys, tempfile, time, unittest, urllib.request
from unittest import mock

sys.dont_write_bytecode = True

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(KIT, 'lib'), os.path.join(os.path.dirname(KIT), 'common')]

from playtestweb import config, procs, state, steps  # noqa: E402,F401

SESSION, OTHER = 'pt_abcdefgh23', 'pt_zyxwvuts72'

# The dev server: answers / with the worktree's index.html (read again on every request, like a hot-reload server)
# and /env with the environment the kit gave it.
DEV_SERVER = '''
import http.server, json, os, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/env':
            body = json.dumps({k: os.environ.get(k) for k in ('PORT', 'GREETING', 'PLAYTEST_WEB_CLAIM')}).encode()
        else:
            with open('index.html', 'rb') as f:
                body = f.read()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()
'''


def free_ports(n):
    """`n` ports in a row that nothing listens on now."""
    for _ in range(200):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            base = s.getsockname()[1]
        if base + n <= 65535 and all(procs.port_free(p) for p in range(base, base + n)):
            return base
    raise AssertionError('no free ports')


def wait_until(check, seconds=15.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.1)
    return check()


class Temp(unittest.TestCase):
    PORTS = 2

    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o022))
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='playtest-web-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.etc = os.path.join(self.tmp, 'etc')
        os.makedirs(self.etc)
        self.worktree = self.mkdir('worktree')
        self.other_worktree = self.mkdir('other-worktree')
        for w in (self.worktree, self.other_worktree):
            self.write(os.path.join(w, 'index.html'), f'hello from {os.path.basename(w)}')
        self.server = os.path.join(self.tmp, 'dev-server.py')
        self.write(self.server, DEV_SERVER)
        for p in (mock.patch.object(config, 'CONFIG_DIR', self.etc),
                  mock.patch.object(config, 'OWNER_UID', os.getuid()),
                  mock.patch.object(steps, 'POLL_SECONDS', 0.2)):
            p.start()
            self.addCleanup(p.stop)
        self.base = free_ports(self.PORTS)
        self.write_project()
        self.store = state.Store(self.env(), 'demo')
        self.addCleanup(self.stop_everything)

    def mkdir(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        return path

    def write(self, path, text, mode=0o644):
        with open(path, 'w') as f:
            f.write(text)
        os.chmod(path, mode)

    def write_project(self, **over):
        data = {'version': 1, 'command': [sys.executable, '-I', self.server, '{port}'],
                'ports': {'from': self.base, 'to': self.base + self.PORTS - 1}, 'targets': ['web'],
                'leaseMinutes': 30, 'readySeconds': 15}
        data.update(over)
        data = {k: v for k, v in data.items() if v is not None}
        self.write(os.path.join(self.etc, 'demo.json'), json.dumps(data))

    def env(self, session=SESSION, worktree=None, step='claim', target='web', round_='0'):
        return {'HOME': self.tmp, 'XDG_STATE_HOME': os.path.join(self.tmp, 'state'),
                'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'T3_PLAYTEST_SESSION': session,
                'T3_PLAYTEST_TARGET': target, 'T3_PLAYTEST_WORKTREE': worktree or self.worktree,
                'T3_PLAYTEST_STEP': step, 'T3_PLAYTEST_ROUND': round_, 'T3_PLAYTEST_PROJECT': 'p1',
                'T3_PLAYTEST_THREAD': 't1', 'T3_PLAYTEST_NOTE': ''}

    def step(self, name, session=SESSION, cwd=None, **kw):
        """(exit code, stdout, stderr) of one step, run as T3 runs it: in the worktree (claim, push) or in T3's own
        folder (renew, release), with the session's facts in the environment."""
        out, err = io.StringIO(), io.StringIO()
        if cwd is None:
            cwd = kw.get('worktree') or self.worktree if name in ('claim', 'push') else self.mkdir_once('t3-state')
        old = os.getcwd()
        os.chdir(cwd)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = steps.main([name, '--project', 'demo'], env=self.env(session, step=name, **kw))
        finally:
            os.chdir(old)
        return code, out.getvalue(), err.getvalue()

    def mkdir_once(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path, exist_ok=True)
        return path

    def record(self, session=SESSION):
        return self.store.read(session)

    def get(self, port, path='/'):
        with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=5) as r:
            return r.read().decode()

    def kill_server(self, session=SESSION):
        """The dev server dies (a crash, the OOM killer); its supervisor sees it, records the exit and ends."""
        rec = self.record(session)
        server = [p for p in procs.marked(rec['mark']) if p != rec['pid']]
        self.assertTrue(server)
        for pid in server:
            os.kill(pid, signal.SIGKILL)
        self.assertTrue(wait_until(lambda: not steps.running(rec) and self.record(session).get('exited') is not None))
        self.assertFalse(procs.answers(rec['port']))

    def stop_everything(self):
        for rec in self.store.all():
            procs.stop(rec.get('mark'), grace=1)
