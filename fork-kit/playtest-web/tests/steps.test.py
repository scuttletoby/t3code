"""playtest-web's steps against the playtest contract (docs/fork/playtest.md): a real dev server on 127.0.0.1 in a
temporary folder, a project file and a state folder of the test's own. No root, no network beyond 127.0.0.1.

  python3 -I -B fork-kit/playtest-web/tests/steps.test.py
"""
import json, os, sys, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import playtest_fixture as pf  # noqa: E402
from playtest_fixture import procs, steps, wait_until  # noqa: E402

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
        import socket
        with socket.socket() as s:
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


if __name__ == '__main__':
    unittest.main()
