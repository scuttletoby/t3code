"""playtest-web's steps against the playtest contract (docs/fork/playtest.md): a real dev server on 127.0.0.1 in a
temporary folder, a project file and a state folder of the test's own. No root, no network beyond 127.0.0.1.

  python3 -I -B fork-kit/playtest-web/tests/steps.test.py
"""
import contextlib, io, json, os, secrets, signal, socket, subprocess, sys, threading, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import playtest_fixture as pf  # noqa: E402
from playtest_fixture import config, procs, state, steps, wait_until  # noqa: E402

SESSION, OTHER = pf.SESSION, pf.OTHER


class Claim(pf.Temp):

    def test_claim_starts_the_server_on_the_worktree_in_its_own_session(self):
        code, out, err = self.step('claim')
        self.assertEqual(code, 0, err)
        rec = self.record()
        self.assertEqual(rec['port'], self.base)
        self.assertIn(f'url: http://localhost:{self.base}/', out)
        self.assertEqual(self.get(rec['port']), 'hello from worktree')
        self.assertEqual(os.getsid(rec['pid']), rec['pid'])         # outlives the step's process group
        got = json.loads(self.get(rec['port'], '/env'))
        self.assertEqual((got['PORT'], got['PLAYTEST_WEB_CLAIM']), (str(self.base), rec['mark']))
        self.assertEqual((rec['worktree'], rec['target']), (self.worktree, 'web'))

    def test_claim_twice_by_the_same_session_changes_nothing(self):
        self.assertEqual(self.step('claim')[0], 0)
        before = self.record()
        code, out, err = self.step('claim')
        self.assertEqual(code, 0, err)
        self.assertIn('already holds', out)
        self.assertEqual(self.record(), before)
        self.assertTrue(steps.running(before))

    def test_a_claim_again_after_its_expiry_starts_a_new_one(self):
        """The claim expired and its supervisor has not looked yet (it polls): a claim again ends it and starts a new
        one, never "already holds" for a claim that is over."""
        self.assertEqual(self.step('claim')[0], 0)
        old = self.record()
        old['expires'] = time.time() - 1
        self.store.write(old)
        code, out, err = self.step('claim')
        self.assertEqual(code, 0, err)
        self.assertNotIn('already holds', out)
        new = self.record()
        self.assertNotEqual(new['mark'], old['mark'])
        self.assertGreater(new['expires'], time.time() + 29 * 60)
        self.assertEqual(procs.marked(old['mark']), [])

    def test_a_claim_again_from_another_worktree_is_refused(self):
        """A session's claim is for one worktree: the same session from another is refused, with its server running
        or not, and the claim stays as it was."""
        self.assertEqual(self.step('claim')[0], 0)
        before = self.record()
        code, _, err = self.step('claim', worktree=self.other_worktree)
        self.assertEqual(code, 10, err)
        self.assertIn(f'is for {self.worktree}', err)
        self.assertEqual(self.record(), before)
        self.assertTrue(steps.running(before))
        self.kill_server()
        code, _, err = self.step('claim', worktree=self.other_worktree)
        self.assertEqual(code, 10, err)
        self.assertEqual(self.record()['worktree'], self.worktree)

    def test_a_second_session_gets_the_next_port_and_the_one_after_is_busy(self):
        self.assertEqual(self.step('claim')[0], 0)
        first = self.record()
        code, _, err = self.step('claim', session=OTHER, worktree=self.other_worktree)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.record(OTHER)['port'], self.base + 1)
        self.assertEqual(self.get(self.base + 1), 'hello from other-worktree')
        code, _, err = self.step('claim', session='pt_qqqqqqqqqq')
        self.assertEqual(code, 10, err)                              # busy: never taken over
        self.assertIn('busy', err)
        self.assertIsNone(self.record('pt_qqqqqqqqqq'))
        self.assertEqual(self.record(), first)
        self.assertTrue(steps.running(first))

    def test_a_port_another_program_holds_is_skipped(self):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)     # a TIME_WAIT of an earlier test aside
            s.bind(('127.0.0.1', self.base))
            s.listen()
            code, _, err = self.step('claim')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.record()['port'], self.base + 1)

    def test_a_target_the_project_does_not_list_is_refused(self):
        code, _, err = self.step('claim', target='admin')
        self.assertEqual(code, 10)
        self.assertIn("target 'admin' is not one of this project's (web)", err)
        self.assertEqual(self.store.all(), [])

    def test_a_server_that_never_answers_fails_the_claim_and_release_cleans_up(self):
        self.write_project(command=[sys.executable, '-I', '-c', 'import time; time.sleep(60)'], readySeconds=1)
        code, _, err = self.step('claim')
        self.assertEqual(code, 1)
        self.assertIn('did not answer', err)
        mark = self.record()['mark']
        self.assertEqual(self.step('release')[0], 0)                 # T3 releases a claim that failed
        self.assertEqual(procs.marked(mark), [])
        self.assertIsNone(self.record())


class Release(pf.Temp):

    def test_release_stops_the_server_and_frees_the_port(self):
        self.assertEqual(self.step('claim')[0], 0)
        rec = self.record()
        code, out, err = self.step('release')
        self.assertEqual(code, 0, err)
        self.assertIn(f'port {self.base} is free', out)
        self.assertEqual(procs.marked(rec['mark']), [])
        self.assertTrue(procs.port_free(self.base))
        self.assertIsNone(self.record())

    def test_release_after_the_server_died(self):
        self.assertEqual(self.step('claim')[0], 0)
        self.kill_server()
        code, _, err = self.step('release')
        self.assertEqual(code, 0, err)
        self.assertIsNone(self.record())
        code, out, _ = self.step('release')                          # again: nothing to release
        self.assertEqual(code, 0)
        self.assertIn('nothing to release', out)

    def test_release_needs_no_project_file(self):
        """The owner removed the project's file mid-session: the session still ends and its server stops."""
        self.assertEqual(self.step('claim')[0], 0)
        rec = self.record()
        os.unlink(os.path.join(self.etc, 'demo.json'))
        self.assertEqual(self.step('renew')[0], 1)
        code, _, err = self.step('release')
        self.assertEqual(code, 0, err)
        self.assertEqual(procs.marked(rec['mark']), [])
        self.assertIsNone(self.record())

    def test_release_with_no_claim_and_with_a_record_it_cannot_read(self):
        self.assertEqual(self.step('release')[0], 0)
        self.store.ensure()
        with open(self.store.path(SESSION), 'w') as f:
            f.write('{torn')
        self.assertEqual(self.step('release')[0], 0)


class Renew(pf.Temp):

    def test_renew_only_moves_the_expiry_forward(self):
        self.assertEqual(self.step('claim')[0], 0)
        rec = self.record()
        rec['expires'] += 3600                                       # later than a renew would set
        self.store.write(rec)
        self.assertEqual(self.step('renew')[0], 0)
        self.assertEqual(self.record()['expires'], rec['expires'])
        rec['expires'] = time.time() + 60
        self.store.write(rec)
        self.assertEqual(self.step('renew')[0], 0)
        self.assertGreater(self.record()['expires'], time.time() + 29 * 60)

    def test_renew_with_the_server_gone_keeps_the_claim_and_push_starts_it_again(self):
        self.assertEqual(self.step('claim')[0], 0)
        before = self.record()
        self.kill_server()
        code, out, err = self.step('renew')
        self.assertEqual(code, 0, err)
        self.assertIn('not running', out)
        self.assertIn('the next push starts it again', out)
        self.assertEqual(self.record()['port'], before['port'])      # the port stays this session's
        code, out, err = self.step('push', round_='1')
        self.assertEqual(code, 0, err)
        self.assertIn('started it again', out)
        after = self.record()
        self.assertNotEqual(after['mark'], before['mark'])
        self.assertEqual(after['port'], before['port'])
        self.assertEqual(self.get(after['port']), 'hello from worktree')

    def test_renew_without_a_claim_is_claim_gone(self):
        code, _, err = self.step('renew')
        self.assertEqual(code, 10)
        self.assertIn('holds no claim', err)


class Push(pf.Temp):

    def test_push_keeps_the_running_server_and_it_serves_the_new_round(self):
        self.assertEqual(self.step('claim')[0], 0)
        before = self.record()
        self.write(os.path.join(self.worktree, 'index.html'), 'round one')
        code, out, err = self.step('push', round_='1')
        self.assertEqual(code, 0, err)
        self.assertIn(f'url: http://localhost:{self.base}/', out)
        self.assertEqual(self.record(), before)
        self.assertEqual(self.get(before['port']), 'round one')

    def test_push_without_this_sessions_claim_or_from_another_worktree_is_refused(self):
        self.assertEqual(self.step('push')[0], 10)
        self.assertEqual(self.step('claim')[0], 0)
        code, _, err = self.step('push', session=OTHER)
        self.assertEqual(code, 10)
        self.assertIn('holds no claim', err)
        code, _, err = self.step('push', worktree=self.other_worktree)
        self.assertEqual(code, 10)
        self.assertIn('not ' + self.other_worktree, err)


class Restart(pf.Temp):

    def test_t3_restart_mid_session_keeps_the_same_server(self):
        """T3 stops and starts again: the server is not T3's child, and the renew T3 runs once after it starts finds
        it, from T3's own folder; the next round uses it as it is."""
        self.assertEqual(self.step('claim')[0], 0)
        before = self.record()
        code, _, err = self.step('renew', cwd=self.mkdir('t3-after-restart'))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.record()['pid'], before['pid'])
        self.assertTrue(steps.running(before))
        self.assertEqual(self.step('push', round_='2')[0], 0)
        self.assertEqual(self.record()['mark'], before['mark'])

    def test_a_claim_a_restart_cut_half_way_is_released(self):
        """T3 stopped while claim ran, after the record was written and before the server started: T3 ends the
        session as claim-failed and runs release, which finds no process and frees the port."""
        self.store.ensure()
        self.store.write({'version': 1, 'session': SESSION, 'target': 'web', 'worktree': self.worktree,
                          'port': self.base, 'since': time.time(), 'expires': time.time() + 600, 'mark': 'f' * 32,
                          'pid': None, 'exited': None})
        code, _, err = self.step('release')
        self.assertEqual(code, 0, err)
        self.assertIsNone(self.record())
        self.assertEqual(self.step('claim', session=OTHER)[0], 0)
        self.assertEqual(self.record(OTHER)['port'], self.base)

    def test_a_claim_nobody_renews_ends_by_itself(self):
        """T3 is gone: the supervisor stops the server at the claim's expiry and frees the port, with no step."""
        self.assertEqual(self.step('claim')[0], 0)
        rec = self.record()
        rec['expires'] = time.time() - 1
        self.store.write(rec)
        self.assertTrue(wait_until(lambda: self.record() is None))
        self.assertTrue(wait_until(lambda: procs.marked(rec['mark']) == []))
        self.assertTrue(procs.port_free(rec['port']))
        self.assertEqual(self.step('renew')[0], 10)                  # T3 back: the claim is gone


class Project(pf.Temp):

    def test_the_env_file_reaches_the_server_and_must_be_outside_the_worktree(self):
        env_file = os.path.join(self.tmp, 'demo.env')
        self.write(env_file, '# the project\nGREETING=hi there\n', mode=0o600)
        self.write_project(envFile=env_file)
        self.assertEqual(self.step('claim')[0], 0)
        self.assertEqual(json.loads(self.get(self.base, '/env'))['GREETING'], 'hi there')
        self.assertEqual(self.step('release')[0], 0)
        inside = os.path.join(self.worktree, '.env')
        self.write(inside, 'GREETING=agent\n', mode=0o600)
        self.write_project(envFile=inside)
        code, _, err = self.step('claim')
        self.assertEqual(code, 1)
        self.assertIn('must not be in the worktree', err)

    def test_the_env_file_never_moves_the_supervisors_state(self):
        """XDG_STATE_HOME in the app's env file reaches the app, not the supervisor: it keeps the claims' folder."""
        elsewhere = os.path.join(self.tmp, 'elsewhere')
        env_file = os.path.join(self.tmp, 'demo.env')
        self.write(env_file, f'XDG_STATE_HOME={elsewhere}\nGREETING=hi\n', mode=0o600)
        self.write_project(envFile=env_file)
        code, _, err = self.step('claim')
        self.assertEqual(code, 0, err)
        got = json.loads(self.get(self.base, '/env'))
        self.assertEqual((got['GREETING'], got['XDG_STATE_HOME']), ('hi', elsewhere))
        mark = self.record()['mark']
        self.assertEqual(self.step('release')[0], 0)
        self.assertEqual(procs.marked(mark), [])

    def read_env(self, path):
        try:
            return config.read_env_file(path, self.worktree)
        except config.ConfigError as e:
            return str(e)

    def test_an_env_file_that_is_a_fifo_is_refused_without_waiting(self):
        fifo = os.path.join(self.tmp, 'demo.env')
        os.mkfifo(fifo, 0o600)
        got = []
        t = threading.Thread(target=lambda: got.append(self.read_env(fifo)), daemon=True)
        t.start()
        t.join(5)
        blocked = t.is_alive()
        if blocked:                                                  # let it go: a writer opens the other end
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            t.join(5)
        self.assertFalse(blocked)
        self.assertIn('not a plain file', got[0])

    def test_an_env_file_whose_folder_link_moves_into_the_worktree_is_refused(self):
        """A folder link in the path is checked, then turned to the worktree before the open: the file read is the
        one checked, by what was opened."""
        outside = self.mkdir('outside')
        self.write(os.path.join(outside, 'demo.env'), 'GREETING=owner\n', mode=0o600)
        self.write(os.path.join(self.worktree, 'demo.env'), 'GREETING=agent\n', mode=0o600)
        link = os.path.join(self.tmp, 'env-folder')
        os.symlink(outside, link)
        path, real_open = os.path.join(link, 'demo.env'), os.open

        def swap_then_open(p, *a, **kw):
            if p == path:
                os.unlink(link)
                os.symlink(self.worktree, link)
            return real_open(p, *a, **kw)
        with mock.patch.object(config.os, 'open', swap_then_open):
            self.assertIn('must not be in the worktree', str(self.read_env(path)))

    def test_a_project_file_that_could_run_agent_code_is_refused(self):
        for over, says in (({'command': ['node_modules/.bin/next', 'dev']}, 'full path'),
                           ({'ports': {'from': 80, 'to': 81}}, '"ports"'),
                           ({'extra': 1}, "unknown key 'extra'")):
            with self.subTest(says=says):
                self.write_project(**over)
                code, _, err = self.step('claim')
                self.assertEqual(code, 1)
                self.assertIn(says, err)
                self.assertEqual(self.store.all(), [])

    def test_a_project_file_root_does_not_own_is_refused(self):
        pf.config.OWNER_UID = os.getuid() + 1                        # undone by the fixture's patch
        code, _, err = self.step('claim')
        self.assertEqual(code, 1)
        self.assertIn('not root', err)
        self.assertEqual(self.store.all(), [])


class Ports(pf.Temp):

    def test_a_port_held_on_ipv6_only_is_skipped(self):
        """A program listening on [::1] only (Node binds "localhost" there): the port is not free."""
        with self.v6_listener(self.base):
            self.assertFalse(procs.port_free(self.base))
            code, _, err = self.step('claim')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.record()['port'], self.base + 1)

    def test_a_listener_the_claim_did_not_start_never_makes_it_ready(self):
        """Another program took the port after it was picked: the server cannot listen and stops, and the claim
        fails; that program's answer is never taken for the server's."""
        with socket.socket() as s, mock.patch.object(procs, 'port_free', lambda port: True):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(('127.0.0.1', self.base))
            s.listen()
            code, _, err = self.step('claim')
        self.assertEqual(code, 1, err)
        self.assertIn('stopped', err)

    def test_a_port_another_program_also_listens_on_fails_the_claim(self):
        """The server listens on 127.0.0.1 and another program took [::1] of the same port meanwhile: a browser
        that opens localhost could get either, so the claim fails and the server stops."""
        with self.v6_listener(self.base), mock.patch.object(procs, 'port_free', lambda port: True):
            code, _, err = self.step('claim')
        self.assertEqual(code, 1, err)
        self.assertIn('another program', err)
        self.assertTrue(wait_until(lambda: procs.marked(self.record()['mark']) == []))

    def test_a_server_listening_beyond_loopback_is_stopped_and_the_claim_fails(self):
        self.write_project(command=[sys.executable, '-I', self.server, '{port}', '0.0.0.0'])
        code, _, err = self.step('claim')
        self.assertEqual(code, 1, err)
        self.assertIn('0.0.0.0', err)
        mark = self.record()['mark']
        self.assertTrue(wait_until(lambda: procs.marked(mark) == []))
        self.assertEqual(self.step('release')[0], 0)

    def test_claims_of_two_projects_never_pick_the_same_port(self):
        """Two projects with the same range, the first server not listening yet when the second picks."""
        self.write_project('demo2')
        with mock.patch.object(procs, 'port_free', lambda port: True):
            self.assertEqual(self.step('claim')[0], 0)
            code, _, err = self.step('claim', session=OTHER, project='demo2', worktree=self.other_worktree)
        self.assertEqual(code, 0, err)
        self.assertEqual(state.Store(self.env(), 'demo2').read(OTHER)['port'], self.base + 1)
        self.assertEqual(self.get(self.base + 1), 'hello from other-worktree')


class Stop(pf.Temp):

    def test_a_pid_that_names_another_process_by_signal_time_is_never_signalled(self):
        """The scan found the mark at a pid, that process ended and the pid now names a process no claim started:
        it gets no signal (the mark is read again through a handle on the process, after the scan)."""
        other = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(60)'])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        scans, real = iter([[other.pid]]), procs.marked
        with mock.patch.object(procs, 'marked', lambda mark, skip=(): next(scans, None) or real(mark, skip)):
            self.assertTrue(procs.stop('ab' * 16, grace=0.5))
        time.sleep(0.3)
        self.assertIsNone(other.poll())

    def test_a_stopped_process_whose_pid_is_taken_again_counts_as_stopped(self):
        """The process signalled ended; its pid now names a live process (here: the zombie check says so). The stop
        worked: no "did not stop"."""
        mark = secrets.token_hex(16)
        p = self.marked_process(mark)
        real = procs._zombie
        with mock.patch.object(procs, '_zombie', lambda pid: False if pid == p.pid else real(pid)):
            start = time.monotonic()
            self.assertTrue(procs.stop(mark, grace=1))
        self.assertLess(time.monotonic() - start, 1)


    def test_a_stop_never_reaches_the_process_that_runs_it_or_its_parents(self):
        """A T3 started from a shell inside a dev server's tree carries that claim's mark: the release it runs stops
        the claim's processes, never T3 (here: the parent of the process that stops the mark)."""
        mark = secrets.token_hex(16)
        stop = (f'import sys; sys.path[:0] = [{os.path.join(pf.KIT, "lib")!r}]; from playtestweb import procs; '
                f'sys.exit(0 if procs.stop({mark!r}, grace=1) else 3)')
        parent = (f'import subprocess, sys; r = subprocess.run([sys.executable, "-I", "-c", {stop!r}]); '
                  'print("alive", r.returncode)')
        r = subprocess.run([sys.executable, '-I', '-c', parent], capture_output=True, timeout=60,
                           env={'PATH': os.environ.get('PATH', '/usr/bin:/bin'), procs.MARK: mark})
        self.assertEqual((r.returncode, r.stdout.decode().strip()), (0, 'alive 0'))


class Lease(pf.Temp):

    def test_an_end_that_could_not_stop_the_server_keeps_the_claim(self):
        """Stop failed (a process of the claim outlived TERM and KILL): renew of an expired claim, and claim or push
        over a server that is down, keep the record and its mark, so the next release still finds what is left."""
        for step, expires in (('renew', -1), ('claim', 600), ('push', 600)):
            with self.subTest(step=step):
                mark = secrets.token_hex(16)
                self.marked_process(mark)
                self.store.write({'version': 1, 'session': SESSION, 'target': 'web', 'worktree': self.worktree,
                                  'port': self.base, 'since': time.time(), 'expires': time.time() + expires,
                                  'mark': mark, 'pid': None, 'exited': 0})
                with mock.patch.object(procs, 'stop', lambda *a, **kw: False):
                    code, _, err = self.step(step)
                self.assertEqual(code, 1, err)
                self.assertIn('did not stop', err)
                self.assertEqual(self.record()['mark'], mark)
                self.assertEqual(self.step('release')[0], 0)
                self.assertEqual(procs.marked(mark), [])

    def supervise(self, expires, argv):
        mark = secrets.token_hex(16)
        self.store.write({'version': 1, 'session': SESSION, 'target': 'web', 'worktree': self.worktree,
                          'port': self.base, 'since': time.time(), 'expires': time.time() + expires, 'mark': mark,
                          'pid': None, 'exited': None})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(steps.supervise('demo', SESSION, mark, argv, self.env()), 0)

    def test_the_supervisor_ends_an_expired_claim_only_once_its_server_stopped(self):
        calls = []

        def stop(mark, grace=10.0, skip=()):
            calls.append(self.record() is not None)
            return len(calls) > 1                                    # fails once, then works
        with mock.patch.object(procs, 'stop', stop):
            self.supervise(0.1, [sys.executable, '-I', '-c', 'pass'])
        self.assertEqual(calls, [True, True])
        self.assertIsNone(self.record())

    def test_the_supervisor_never_starts_a_server_for_a_claim_past_its_expiry(self):
        flag = os.path.join(self.tmp, 'started')
        self.supervise(-1, [sys.executable, '-I', '-c', f'open({flag!r}, "w").close()'])
        self.assertFalse(os.path.exists(flag))
        self.assertIsNone(self.record())

    def test_the_server_stops_when_its_supervisor_dies(self):
        """The supervisor is the lease; with it gone (killed) and nobody to renew, the server does not live on."""
        self.assertEqual(self.step('claim')[0], 0)
        rec = self.record()
        os.kill(rec['pid'], signal.SIGKILL)
        self.assertTrue(wait_until(lambda: procs.marked(rec['mark']) == []))


class Records(pf.Temp):

    def test_a_damaged_claim_of_another_session_never_blocks_the_project(self):
        """A record that reads as JSON with fields of the wrong kind: it counts as expired and its server, found by
        its mark, is stopped; the claim goes on."""
        mark = secrets.token_hex(16)
        self.marked_process(mark)
        self.store.write({'version': 1, 'session': OTHER, 'expires': 'soon', 'port': 'x', 'mark': mark, 'pid': 'p',
                          'worktree': 3, 'exited': []})
        code, out, err = self.step('claim')
        self.assertEqual(code, 0, err)
        self.assertIn(f'ended the expired claim of {OTHER}', out)
        self.assertEqual(procs.marked(mark), [])
        self.assertIsNone(self.record(OTHER))

    def test_the_supervisor_of_a_damaged_record_stops_its_server(self):
        self.assertEqual(self.step('claim')[0], 0)
        rec = self.record()
        rec['expires'] = 'later'
        self.store.write(rec)
        self.assertTrue(wait_until(lambda: procs.marked(rec['mark']) == []))
        self.assertIsNone(self.record())

    def test_supervise_takes_only_a_session_id_and_a_mark_of_the_kit(self):
        for session, mark in (('../x', 'ab' * 16), ('pt_x', 'ab' * 16), (SESSION, '../m'), (SESSION, '')):
            with self.subTest(session=session, mark=mark), contextlib.redirect_stderr(io.StringIO()):
                code = steps.main(['supervise', '--project', 'demo', '--session', session, '--mark', mark, '--',
                                   sys.executable, '-c', 'pass'], env=self.env())
                self.assertEqual(code, 2)


if __name__ == '__main__':
    unittest.main()
