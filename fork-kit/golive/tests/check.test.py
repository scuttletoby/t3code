"""t3-golive check on a fake machine (tests/golive_fixture.py): ready, nothing to do, every refusal, and that it
writes nothing to the T3 home, never stops or starts the service and runs the staged build with an empty HOME and a
bare PATH. No root, no systemd, no real T3.  python3 -I -B fork-kit/golive/tests/check.test.py"""
import io, json, os, shutil, subprocess, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import golive_fixture as fx  # noqa: E402
from golive import check, coldcopy, config, journal, live, quiet  # noqa: E402


class CheckBase(unittest.TestCase):
    def setUp(self):
        self.m = fx.Machine()
        self.addCleanup(self.m.close)

    def check(self, *args):
        out, err = io.StringIO(), io.StringIO()
        code = check.main(['check', *args], out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def check_json(self):
        code, out, err = self.check('--json')
        result = json.loads(out) if out else None
        return code, result, err

    def failed(self, result):
        return {c['name']: c['detail'] for c in result['checks'] if not c['ok']}


class Ready(CheckBase):
    def test_ready_prints_the_plan_and_touches_nothing(self):
        self.m.standard()
        before = self.m.snapshot()
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        self.assertIn('Ready. Plan:', out)
        self.assertIn(f'{fx.LIVE} -> {fx.TARGET}', out)
        self.assertIn('the report counts 40 threads', out)
        self.assertNotIn('FAIL', out)
        self.assertEqual(self.m.snapshot(), before, 'check changed the T3 home')
        # The service manager was only asked, never told (before the report, and again after it: fork #180);
        # nothing was started detached.
        self.assertEqual([c[:2] for c in self.m.calls('systemctl-calls.jsonl')], [['--user', 'show']] * 2)
        self.assertEqual(self.m.calls('systemd-run-calls.jsonl'), [])
        # The staged build ran the report with the home named, an empty HOME and a bare PATH.
        [call] = self.m.calls('stub-t3-calls.jsonl')
        self.assertEqual(call['argv'], ['__fork-report', '--base-dir', self.m.home])
        self.assertEqual(call['env']['PATH'], '/usr/bin:/bin')
        self.assertNotEqual(call['env']['HOME'], os.environ.get('HOME'))
        self.assertEqual(call['cwd'], call['env']['HOME'])
        self.assertFalse(os.path.exists(call['env']['HOME']), 'the empty HOME was not removed')

    def test_json_names_the_live_server(self):
        self.m.standard()
        code, result, _ = self.check_json()
        self.assertEqual(code, 0)
        self.assertTrue(result['ok'])
        self.assertEqual(result['live']['version'], fx.LIVE)
        self.assertEqual(result['live']['pid'], self.m.server.pid)
        self.assertEqual(result['live']['binary'], os.path.join(self.m.home, 'runtime/versions', fx.LIVE, 't3'))
        self.assertEqual(result['pendingMigrations'], [82, 83])

    def test_log_lines_before_the_report_are_tolerated(self):
        self.m.standard()
        self.m.set_report(fx.report(), prefix='INFO something {not json}\n')
        self.assertEqual(self.check()[0], 0)

    def test_already_on_the_target_is_nothing_to_do(self):
        self.m.standard(version=fx.TARGET)
        code, out, _ = self.check()
        self.assertEqual(code, 0)
        self.assertIn('already runs', out)
        self.assertEqual(self.m.calls('stub-t3-calls.jsonl'), [])

    def test_no_database_and_nothing_ever_ran_is_nothing_to_protect(self):
        self.m.config()
        os.makedirs(self.m.path('home/userdata'))
        self.m.service(LoadState='not-found', ActiveState='inactive', UnitFileState='', FragmentPath='', MainPID=0)
        code, result, _ = self.check_json()
        self.assertEqual((code, result['ok'], result['nothing']), (0, True, 'no-database'), result)
        self.assertTrue(all(c['ok'] for c in result['checks']), result)
        self.assertIn('use the normal installer', ' '.join(result['info']))


class ForkFeatures(CheckBase):
    """Fork #529: from the second switch on the live build is a fork build, and features may be on. check records
    which (the switch keeps them as they are: `before` and verify require the same list) instead of refusing."""
    LIVE_FORK = '0.1.10-nightly.20261113.4600.fork.1'

    def passes(self, live, fork):
        self.m.standard(version=live)
        self.m.set_report(fx.report(fork=fork))
        before = self.m.snapshot()
        code, result, err = self.check_json()
        self.assertEqual((code, result['ok']), (0, True), (err, self.failed(result)))
        self.assertEqual(self.m.snapshot(), before)
        return result, {c['name']: c['detail'] for c in result['checks']}

    ON = {'featuresOn': ['agentSlots', 'waitFor'], 'featuresWhere': {'agentSlots': ['server'], 'waitFor': ['server']},
          'features': {**fx.report()['fork']['features'], 'agentSlots': 'on', 'waitFor': 'on'}}

    def fork(self, **over):
        return {**self.ON, **over, 'features': {**self.ON['features'], **over.pop('features', {})}}

    def live_says(self, fork):
        self.m.set_live_report(fx.report(version=self.LIVE_FORK, fork=fork))

    def refused_by_live(self, live_fork, target_fork, *words):
        self.m.standard(version=self.LIVE_FORK)
        self.m.set_report(fx.report(fork=target_fork))
        if live_fork is not None:
            self.live_says(live_fork)
        before = self.m.snapshot()
        code, result, err = self.check_json()
        self.assertEqual((code, result['ok']), (1, False), err)
        failed = self.failed(result)
        self.assertEqual(list(failed), ['fork features'], failed)
        for word in words:
            self.assertIn(word, failed['fork features'])
        self.assertNotIn('features', result)  # nothing for a switch to keep
        self.assertEqual(self.m.snapshot(), before)
        return failed['fork features']

    def test_a_fork_build_live_with_features_on_passes_and_records_them(self):
        # Both builds read the same: the live build's own report, run beside the running T3, and the target's.
        self.m.set_live_report(fx.report(version=self.LIVE_FORK, fork=self.ON))
        result, detail = self.passes(self.LIVE_FORK, self.ON)
        self.assertEqual(result['features']['on'], ['agentSlots', 'waitFor'])
        self.assertEqual(result['features']['values']['waitFor'], 'on')
        self.assertEqual(result['features']['where'], {'agentSlots': ['server'], 'waitFor': ['server']})
        self.assertIn('kept as they are (the live build reads the same): agentSlots (server), waitFor (server)',
                      detail['fork features'])
        ran = [c['argv'][0] for c in self.m.calls('stub-t3-calls.jsonl')]
        self.assertEqual(ran.count('__fork-report'), 2, 'the live build and the target each give one report')

    def test_order_alone_is_no_change(self):
        self.live_says(self.fork(featuresOn=['waitFor', 'agentSlots'], featuresWhere={
            'waitFor': ['server', 'project:p1'], 'agentSlots': ['server']}))
        self.passes(self.LIVE_FORK, self.fork(featuresWhere={'agentSlots': ['server'],
                                                             'waitFor': ['project:p1', 'server']}))

    def test_a_feature_the_target_reads_on_and_the_live_build_off_refuses_before_anything_stops(self):
        # Lens B's case: the target adds feature X on by default (or reads a key the old build ignored).
        live_fork = self.fork()
        live_fork['features'] = {k: v for k, v in live_fork['features'].items() if k != 'newThing'}
        said = self.refused_by_live(live_fork, self.fork(featuresOn=['agentSlots', 'waitFor', 'newThing'],
                                                         features={'newThing': 'on'}),
                                    'the target build reads other fork features than the live build',
                                    f'newThing: not in its report in the live {self.LIVE_FORK}, "on" in the target')
        self.assertNotIn('agentSlots', said)
        self.assertEqual([c['argv'][0] for c in self.m.calls('stub-t3-calls.jsonl')].count('__fork-report'), 2)

    def test_a_feature_only_one_build_knows_passes_when_it_is_off_there(self):
        # #1757: the old build never reports a new name, so no setting could clear the refusal.
        new_off = self.fork(features={'newThing': 'off'})
        for live_fork, target in ((self.fork(), new_off), (new_off, self.fork())):
            self.live_says(live_fork)
            result, detail = self.passes(self.LIVE_FORK, target)
            self.assertIn('known to one of the two builds only: newThing', detail['fork features'])
            self.assertEqual(result['features']['values'], dict(target['features']))  # what the switch compares later
        # Anything but plainly off still refuses: another value, or on in a place.
        self.refused_by_live(self.fork(), self.fork(features={'newThing': 'dry'}), 'newThing: not in its report')
        self.refused_by_live(self.fork(), self.fork(features={'newThing': 'off'}, featuresOn=[
            'agentSlots', 'newThing', 'waitFor'], featuresWhere={**self.ON['featuresWhere'], 'newThing': ['project:p1']}),
            'newThing: not in its report')
        self.refused_by_live(self.fork(features={'newThing': 'on'}, featuresOn=['agentSlots', 'newThing', 'waitFor']),
                             self.fork(), 'newThing: "on" in the live')

    def test_a_value_change_with_the_same_names_on_refuses(self):
        # usagePacingGate advise -> enforce (design 4.7 stages exactly this): on in both, so the names agree.
        self.refused_by_live(self.fork(featuresOn=['usagePacingGate'], features={'usagePacingGate': 'advise'}),
                             self.fork(featuresOn=['usagePacingGate'], features={'usagePacingGate': 'enforce'}),
                             'usagePacingGate: "advise" in the live', '"enforce" in the target')

    def test_a_change_of_where_a_feature_is_on_refuses(self):
        self.refused_by_live(self.fork(), self.fork(featuresWhere={'agentSlots': ['server'],
                                                                   'waitFor': ['server', 'project:p1']}),
                             'waitFor: on in server in the live', 'in project:p1, server in the target')

    def test_a_feature_the_target_reads_off_and_the_live_build_on_refuses_too(self):
        self.refused_by_live(self.fork(), self.fork(featuresOn=['agentSlots'], featuresWhere={
            'agentSlots': ['server']}, features={'waitFor': 'off'}), 'waitFor: "on" in the live', '"off" in the target')

    def test_a_live_build_without_a_report_of_its_own(self):
        # Old state: an older fork build gives no report this kit reads (here a `sleep` copy fails, like a build
        # without `__fork-report` or of another report version). With features on the kit cannot tell whether
        # they are kept, so it refuses; with all off (the safe side) it passes and says why.
        self.refused_by_live(None, self.ON, f'the live build {self.LIVE_FORK} gives no report of its own',
                             'switch them off first')
        for value in (fx.report(version=self.LIVE_FORK, reportVersion=2), 'no json here',
                      fx.report(version=self.LIVE_FORK, fork={'featuresOn': None})):
            with self.subTest(str(value)[:30]):
                self.m.set_live_report(value)
                self.refused_by_live(None, self.ON, 'gives no report of its own')
        self.m.set_live_report(None)
        result, detail = self.passes(self.LIVE_FORK, {'featuresOn': []})
        self.assertEqual(result['features']['on'], [])
        self.assertIn('all off (the live build', detail['fork features'])
        self.assertIn('gives no report of its own', detail['fork features'])

    def test_a_refusal_changes_nothing_and_a_rerun_passes_once_both_builds_agree(self):
        # State: run again after the owner set the new feature off in settings (both builds now read it off).
        self.refused_by_live(self.fork(), self.fork(featuresOn=['agentSlots', 'waitFor', 'newThing'],
                                                    features={'newThing': 'on'}), 'newThing')
        self.live_says(self.fork(features={'newThing': 'off'}))
        self.passes(self.LIVE_FORK, self.fork(features={'newThing': 'off'}))

    def test_a_target_report_without_the_features_map_refuses(self):
        self.live_says(self.ON)
        self.refused_by_live(self.ON, {**self.ON, 'features': None}, 'no fork.featuresOn list and fork.features map')

    def test_all_off_is_recorded_as_an_empty_list(self):
        # Empty state (an empty or missing settings file decodes to all off): the list is [] and check passes,
        # on an upstream live build (the first switch) and on a fork build alike.
        for live, said in ((fx.LIVE, 'all off'), (self.LIVE_FORK, 'all off (the live build reads the same)')):
            with self.subTest(live):
                self.m.set_live_report(fx.report(version=live))
                result, detail = self.passes(live, {'featuresOn': []})
                self.assertEqual(result['features']['on'], [])
                self.assertEqual(detail['fork features'], said)


class UpdatesThroughTheKit(CheckBase):
    def test_automatic_updates_refuse_until_update_command_names_the_kit(self):
        # #1656: on a golive-managed home every update is a switch: T3 hands it to updateCommand, the kit's
        # bin/t3-golive-update; automatic updates that would install past the kit refuse
        self.m.standard()
        self.m.set_report(fx.report(fork={'settings': {'automaticUpdates': True}}))
        code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        self.assertIn('automatic updates are on and updateCommand is not set',
                      self.failed(result)['updates through the kit'])
        self.m.write('home/userdata/settings.json', json.dumps({'updateCommand': check.UPDATE_COMMAND}))
        code, result, err = self.check_json()
        self.assertEqual((code, result['ok']), (0, True), (err, self.failed(result)))


class NothingToDoNeverHidesARefusal(CheckBase):
    """"Nothing to do" (exit 0) only when no check failed: a half switch, a half restore, a stopped service, a
    dead server or a run to settle always refuse, and the refusal names what was found."""

    def refused(self, *names):
        before = self.m.snapshot()
        code, result, err = self.check_json()
        self.assertEqual(code, 1, (err, result))
        self.assertFalse(result['ok'])
        self.assertNotIn('nothing', result)
        self.assertNotIn('plan', result)
        failed = self.failed(result)
        for name in names:
            self.assertIn(name, failed, failed)
        self.assertEqual(self.m.snapshot(), before)
        return failed

    def kill_a_run_half_way(self, command='switch', step='update'):
        code = KILLED.format(paths=[os.path.join(fx.KIT, 'lib'), fx.COMMON], state=self.m.state, command=command,
                             step=step)
        subprocess.run([sys.executable, '-I', '-B', '-c', code], stdin=subprocess.DEVNULL, timeout=60)
        self.assertIsNotNone(journal.unfinished(self.m.state))

    def test_switch_killed_after_the_update_with_the_service_failed(self):
        # upstream's update wrote activeVersion = target; the new server never came up and the unit failed.
        self.m.standard()
        self.kill_a_run_half_way()
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': fx.TARGET}))
        fx.kill(self.m.server)
        self.m.server = None
        self.m.unit(ActiveState='failed', MainPID=0)
        failed = self.refused('journal', 'boot service', 'live server', 'no half switch')
        self.assertIn('step "update" started', failed['journal'])
        self.assertIn('settle', failed['journal'])

    def test_half_switch_without_a_journal_is_named(self):
        # The same half switch, the run already settled (or done by hand): still refused, and named.
        self.m.standard()
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': fx.TARGET}))
        os.remove(self.m.path('home/userdata/server-runtime.json'))
        failed = self.refused('live server', 'no half switch')
        self.assertIn(f'says {fx.TARGET} is active but no server of it runs', failed['no half switch'])

    def test_on_the_target_but_a_check_fails_is_refused(self):
        self.m.standard(version=fx.TARGET)
        self.m.write('home/runtime/.restart-pending', '')
        code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        self.assertIn('no markers', self.failed(result))
        self.assertIn(f'already runs {fx.TARGET}', ' '.join(result['info']))
        os.remove(self.m.path('home/runtime/.restart-pending'))
        self.kill_a_run_half_way()
        self.refused('journal')

    def test_restore_killed_with_the_database_moved_aside(self):
        self.m.standard()
        self.kill_a_run_half_way(command='back', step='restore')
        os.rename(self.m.path('home/userdata/statev2.sqlite'), self.m.path('home/userdata/statev2.sqlite.aside'))
        failed = self.refused('journal', 'database')
        self.assertIn('statev2.sqlite.aside', failed['database'])
        self.assertIn('restore may have stopped half-way', failed['database'])
        self.assertIn('t3code.service is installed', failed['database'])

    def test_a_database_moved_aside_with_no_service_is_not_nothing_to_protect(self):
        # fork #187: a restore stopped half-way on a home whose unit was also removed must not say "use the normal
        # installer" (it would install over the only copy of the data).
        self.m.config()
        self.m.write('home/userdata/statev2.sqlite.golive-aside-20261115T120000Z', b'SQLite format 3\0')
        self.m.service(LoadState='not-found', ActiveState='inactive', UnitFileState='', FragmentPath='', MainPID=0)
        code, result, _ = self.check_json()
        self.assertEqual(code, 1, result)
        self.assertNotIn('nothing', result)
        self.assertIn('statev2.sqlite.golive-aside-20261115T120000Z', self.failed(result)['database'])
        self.assertNotIn('use the normal installer', ' '.join(result['info']))

    def test_live_boot_service_with_no_database(self):
        self.m.standard()
        os.remove(self.m.path('home/userdata/statev2.sqlite'))
        failed = self.refused('database')
        self.assertIn('server-runtime.json', failed['database'])
        self.assertNotIn('installer', json.dumps(self.check_json()[1]))

    def test_home_setting_names_the_wrong_existing_folder(self):
        self.m.standard()
        for wrong in ('wrong-empty', 'wrong-with-userdata'):
            with self.subTest(wrong):
                os.makedirs(self.m.path(wrong + ('/userdata' if 'userdata' in wrong else '')))
                self.m.config(home=self.m.path(wrong))
                failed = self.refused('boot service', 'database')
                self.assertIn(f'serves {self.m.home!r}', failed['boot service'])

    def test_a_folder_that_is_not_a_t3_home(self):
        self.m.config()
        os.makedirs(self.m.home)
        self.m.service(LoadState='not-found', ActiveState='inactive', UnitFileState='', FragmentPath='', MainPID=0)
        self.assertIn('not a T3 home', self.refused('T3 home')['T3 home'])

    def test_no_database_with_a_run_to_settle(self):
        self.m.config()
        os.makedirs(self.m.path('home/userdata'))
        self.m.service(LoadState='not-found', ActiveState='inactive', UnitFileState='', FragmentPath='', MainPID=0)
        self.kill_a_run_half_way()
        self.refused('journal')


class Refusals(CheckBase):
    def refused(self, name, contains=''):
        before = self.m.snapshot()
        code, result, err = self.check_json()
        self.assertEqual(code, 1, err)
        self.assertFalse(result['ok'])
        failed = self.failed(result)
        self.assertIn(name, failed, failed)
        self.assertIn(contains, failed[name])
        self.assertNotIn('plan', result)
        self.assertEqual(self.m.snapshot(), before)
        self.assertTrue(all(c[1] == 'show' for c in self.m.calls('systemctl-calls.jsonl')))
        return failed

    def test_a_stray_server_on_the_home_refuses_with_the_fix(self):
        self.m.standard()
        stray = self.m.spawn_stray()
        # another tool's `serve` (npm, mkdocs) that inherited T3CODE_HOME is never one: only t3 goes without --base-dir
        other = self.m.spawn_stray(['serve'], env={**os.environ, 'T3CODE_HOME': self.m.home})
        failed = self.refused('no stray server', f'kill {stray.pid}')
        self.assertIn('desktop app connected over SSH', failed['no stray server'])
        self.assertNotIn(f'pid {other.pid} ', failed['no stray server'])
        self.assertNotIn(self.m.home, failed['no stray server'])  # the command without its values
        self.assertIsNone(stray.poll())  # check only names it

    def test_a_desktop_ssh_tunnel_to_the_port_refuses_unless_the_owner_says_it_may(self):
        self.m.standard()
        port = self.m.port
        # A tunnel's client socket (127.0.0.1:40000 -> the T3 port), owned by an sshd session this user cannot read.
        self.m.write('net/tcp', fx.TCP_HEAD + f'   0: 0100007F:9C40 0100007F:{port:04X} 01 00000000:00000000 '
                                              f'00:00000000 00000000  {os.getuid()}        0 987654321 1\n')
        sshd = self.m.write('bin/sshd', open(shutil.which('sleep', path='/usr/bin:/bin'), 'rb').read(), mode=0o755)
        session = subprocess.Popen([sshd, '600'], stdin=subprocess.DEVNULL)
        self.addCleanup(fx.kill, session)
        failed = self.refused('desktop SSH clients', '--ssh-clients-ok')
        self.assertNotIn('127.0.0.1', failed['desktop SSH clients'])  # pids and the user only, never addresses
        code, out, err = self.check('--ssh-clients-ok')
        self.assertEqual(code, 0, out + err)

    def test_a_t3_that_verify_could_not_ask_refuses_before_anything_stops(self):
        self.m.listen('127.0.0.2')
        self.m.standard()
        self.assertEqual(self.check()[0], 0)
        # a record without the host (an older build's): only loopback is left to ask, and nothing listens there
        self.m.runtime_file(pid=self.m.server.pid, serverVersion=fx.LIVE, host=None)
        failed = self.refused('http')
        self.assertIn(f'http://127.0.0.1:{self.m.port} does not answer', failed['http'])
        self.assertIn('a switch could not verify T3 here', failed['http'])

    def test_not_a_boot_service(self):
        self.m.standard()
        self.m.service(LoadState='not-found', ActiveState='inactive', UnitFileState='', FragmentPath='', MainPID=0)
        self.refused('boot service', 'not run as a boot service')
        self.refused('live server', 'not started by the boot service')

    def test_service_serves_another_home(self):
        self.m.standard()
        os.makedirs(self.m.path('other'))
        self.m.unit(home=self.m.path('other'))
        self.refused('boot service', 'other')

    def test_unit_home_must_be_absolute_and_the_same_folder(self):
        # A relative home is read from the service's folder, not the kit's: refused even when it would resolve to
        # this home from where check runs. A link to the home is the same folder and passes.
        self.m.standard()
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.m.root)
        self.m.unit(home='home')
        self.refused('boot service', "'home'")
        os.symlink(self.m.home, self.m.path('home-link'))
        self.m.unit(home=self.m.path('home-link'))
        code, result, _ = self.check_json()
        self.assertEqual(code, 0, self.failed(result))

    def test_service_stopped_or_disabled(self):
        self.m.standard()
        self.m.unit(UnitFileState='disabled')
        self.refused('boot service', 'enabled: False')

    def test_server_not_started_by_the_service(self):
        self.m.standard()
        self.m.unit(MainPID=1)
        self.refused('live server', 'not started by the boot service')

    def test_no_running_server(self):
        self.m.standard()
        os.remove(os.path.join(self.m.home, 'userdata/server-runtime.json'))
        self.refused('live server', 'no server is running')

    def test_runtime_file_names_a_dead_pid(self):
        self.m.standard()
        fx.kill(self.m.server)
        self.refused('live server', 'is not running')

    def test_runtime_file_names_another_program(self):
        self.m.standard()
        self.m.runtime_file(pid=os.getpid())
        self.refused('live server', 'not a runtime of this home')

    def test_runtime_file_disagrees_with_the_process(self):
        self.m.standard()
        self.m.runtime_file(pid=self.m.server.pid, serverVersion='0.1.8')
        self.refused('live server', 'says version 0.1.8 but the process runs 0.1.9')

    def test_server_binary_deleted_on_disk(self):
        self.m.standard()
        os.remove(self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'))
        self.refused('live server', 'deleted or replaced')

    def test_pending_update(self):
        self.m.standard()
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': fx.LIVE, 'update': {
            'id': 'u', 'fromVersion': fx.LIVE, 'targetVersion': '0.1.10', 'dbPath': '/x', 'status': 'pending'}}))
        self.refused('no update in flight', 'pending')

    def test_bad_or_missing_service_state(self):
        self.m.standard()
        self.m.write('home/runtime/service-state.json', '[]')
        self.refused('no update in flight', 'not a service state')

    def test_markers(self):
        self.m.standard()
        for marker in ('home/runtime/.restart-pending', 'home/runtime/.service-stopping',
                       'home/runtime/db-backup/abc/.restore-pending'):
            with self.subTest(marker=marker):
                self.m.write(marker, '')
                try:
                    self.refused('no markers', os.path.basename(marker))
                finally:
                    os.remove(self.m.path(marker))
        self.assertEqual(self.check()[0], 0)

    def test_the_report_never_runs_while_t3_is_not_running_steadily(self):
        # Fork #180: a report reading the home while T3 stops keeps SQLite from tidying its WAL at the stop (a WAL
        # with frames and its -shm stay; a copy then takes the WAL without the -shm). check ran the report whatever
        # the service did; now it runs only beside a T3 that every check before it found running steadily.
        cases = {
            'stopping': lambda: self.m.unit(ActiveState='deactivating'),
            'stopped': lambda: self.m.unit(ActiveState='inactive', MainPID=0),
            'stop marker': lambda: self.m.write('home/runtime/.service-stopping', ''),
            'restart marker': lambda: self.m.write('home/runtime/.restart-pending', ''),
            'update pending': lambda: self.m.write('home/runtime/service-state.json', json.dumps({
                'protocol': 3, 'activeVersion': fx.LIVE, 'update': {'targetVersion': '0.1.10', 'status': 'pending'}})),
            'no server': lambda: os.remove(os.path.join(self.m.home, 'userdata/server-runtime.json')),
        }
        for name, make in cases.items():
            with self.subTest(name):
                self.m.standard()
                for marker in ('.service-stopping', '.restart-pending'):
                    if os.path.exists(self.m.path(f'home/runtime/{marker}')):
                        os.remove(self.m.path(f'home/runtime/{marker}'))
                if os.path.exists(self.m.path('stub-t3-calls.jsonl')):
                    os.remove(self.m.path('stub-t3-calls.jsonl'))
                make()
                code, result, _ = self.check_json()
                self.assertEqual(code, 1)
                self.assertEqual(self.m.calls('stub-t3-calls.jsonl'), [], 'the report ran')
                self.assertIn('report', self.failed(result))
                self.assertIn('not run', self.failed(result)['report'])

    def test_t3_stopping_during_the_report_refuses_its_answer(self):
        # Fork #180: T3 can be stopped from outside the kit (the owner, the auto-updater) while the report reads.
        # The live server is read again after it: if it stopped, restarted or began an update, the answer is not used.
        real = check.live.fork_report
        for name, change in {
            'stopping': lambda: self.m.service(**{**json.load(open(self.m.path('service.json'))),
                                                   'ActiveState': 'deactivating'}),
            'stop marker': lambda: self.m.write('home/runtime/.service-stopping', ''),
            'restarted': lambda: self.m.spawn_server(fx.LIVE),
            # Fork #300 item 4: the auto-updater names an update while the report reads.
            'update pending': lambda: self.m.write('home/runtime/service-state.json', json.dumps({
                'protocol': 3, 'activeVersion': fx.LIVE, 'update': {'targetVersion': '0.1.10', 'status': 'pending'}})),
        }.items():
            with self.subTest(name):
                self.m.standard()
                if os.path.exists(self.m.path('home/runtime/.service-stopping')):
                    os.remove(self.m.path('home/runtime/.service-stopping'))
                ran = []

                def report(*a, **kw):
                    out = real(*a, **kw)
                    change()
                    ran.append(out)
                    return out
                with mock.patch.object(check.live, 'fork_report', report):
                    code, result, _ = self.check_json()
                self.assertEqual(len(ran), 1, 'the report must have run for this probe')
                self.assertEqual(code, 1, result)
                self.assertNotIn('plan', result)
                self.assertIn('T3 steady during the report', self.failed(result))
                if name == 'update pending':
                    self.assertIn('an update to 0.1.10 is pending', self.failed(result)['T3 steady during the report'])
                # Fork #300 item 5: the answer is not used, so the result does not carry it either: a caller that
                # reads counts or providers from a refused check finds none.
                for key in ('counts', 'pendingMigrations', 'providers', 'featuresOn'):
                    self.assertNotIn(key, result)

    def test_target_older_than_live(self):
        self.m.standard(target='0.1.8')
        self.refused('target is newer', '0.1.9 -> 0.1.8')

    def test_a_machine_that_follows_releases_is_not_judged_by_a_pin_behind_the_live_build(self):
        # #2622: no move writes the pin back, so in follow mode it goes stale at every release.
        self.m.standard()
        for pin, said in (('0.1.8', 'golive.targetVersion 0.1.8 is behind t3 0.1.9'), (None, 'pins no golive.target')):
            with self.subTest(pin=pin):
                self.m.config(targetVersion=pin, releaseBaseUrl='https://releases.example.test/download')
                before = self.m.snapshot()
                for _ in range(2):  # run again: the same answer, nothing written
                    code, result, err = self.check_json()
                    self.assertEqual((code, result['ok'], result['nothing']), (0, True, 'already-on-target'), err)
                    self.assertTrue(any(said in i and '--target <version>' in i for i in result['info']), result)
                self.assertEqual(self.m.snapshot(), before)
                code, out, _ = self.check('--target', '0.1.8')  # a build that is asked for is judged as ever
                self.assertEqual(code, 1)
                self.assertIn('target is newer: 0.1.9 -> 0.1.8', out)
                self.assertEqual(self.check('--target', fx.TARGET)[0], 0)
                self.m.write('home/runtime/.restart-pending', '')  # and no other refusal hides behind the note
                self.refused('no markers')
                os.remove(self.m.path('home/runtime/.restart-pending'))
        for command in ('stage', 'rehearse', 'switch', 'rollout'):  # no pin at all: these need a build
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(check.main([command], out=out, err=err), 1)
            self.assertIn('name the build', err.getvalue())
        self.assertEqual(self.m.calls('systemd-run-calls.jsonl'), [])

    def test_staged_archive_does_not_match_its_checksum(self):
        self.m.standard()
        line = open(self.m.path('stage/SHA256SUMS')).read()
        self.m.write('stage/SHA256SUMS', '0' * 64 + line[64:])
        self.refused('target staged', 'does not match its SHA256SUMS line')

    def test_staged_runtime_differs_from_the_archive(self):
        self.m.standard()
        self.m.write(f'stage/{fx.TARGET}/lib/runtime.txt', 'changed')
        self.refused('target staged', 'differs')

    def test_staged_runtime_has_an_extra_file(self):
        self.m.standard()
        self.m.write(f'stage/{fx.TARGET}/extra.js', 'x')
        self.refused('target staged', 'extra.js')

    def test_staged_runtime_not_extracted(self):
        self.m.standard()
        os.remove(self.m.path(f'stage/{fx.TARGET}/t3'))
        self.refused('target staged', 'is missing')

    def test_staged_t3_is_not_executable(self):
        self.m.standard()
        os.chmod(self.m.path(f'stage/{fx.TARGET}/t3'), 0o644)
        self.refused('target staged', 'is not an executable')

    def test_staged_runtime_holds_a_link(self):
        self.m.standard()
        os.makedirs(self.m.path('elsewhere'))
        os.symlink(self.m.path('elsewhere'), self.m.path(f'stage/{fx.TARGET}/linked'))
        self.refused('target staged', 'holds links')

    def test_no_checksums(self):
        self.m.standard()
        os.remove(self.m.path('stage/SHA256SUMS'))
        self.refused('target staged', 'SHA256SUMS')

    def test_staged_build_is_another_version(self):
        self.m.standard()
        self.m.set_report(fx.report(version='0.1.10-nightly.20261114.4682'))
        self.refused('report: target build')

    def test_fork_feature_switched_on_before_the_first_switch(self):
        # The live build is upstream (no fork features): the first switch starts with all off (design 4.7).
        self.m.standard()
        self.m.set_report(fx.report(fork={'featuresOn': ['waitFor']}))
        self.assertIn('not a fork build', self.refused('fork features', 'waitFor')['fork features'])

    def test_fork_feature_switched_on_names_where(self):
        # Where, so a deleted project's override or a stale thread entry can be cleared.
        self.m.standard()
        self.m.set_report(fx.report(fork={'featuresOn': ['handoff', 'waitFor'], 'featuresWhere': {
            'handoff': ['project:p1', 'project:p1/thread:t1'], 'waitFor': ['server']}}))
        self.refused('fork features', 'handoff (project:p1, project:p1/thread:t1), waitFor (server)')

    def test_a_report_without_the_features_list_refuses(self):
        # Missing state: a report that does not say which features are on cannot be kept as it is.
        for fork in ({'featuresOn': None}, {'featuresOn': 'waitFor'}, {'featuresOn': [1]}):
            with self.subTest(fork):
                self.m.standard()
                self.m.set_report(fx.report(fork=fork))
                self.refused('fork features', 'no fork.featuresOn list')

    def test_report_not_ok_names_its_problems(self):
        self.m.standard()
        self.m.set_report(fx.report(ok=False, problems=[{'code': 'settings-unreadable', 'message': 'bad json'}]))
        self.refused('report: home readable', 'settings-unreadable: bad json')

    def test_report_of_another_version_or_none(self):
        self.m.standard()
        for value in (fx.report(reportVersion=2), 'no json here', '{"half": '):
            with self.subTest(value=str(value)[:20]):
                self.m.set_report(value)
                self.refused('report')

    def test_not_enough_free_disk(self):
        self.m.standard()
        self.m.config(freeFloorMb=1 << 40)
        self.refused('free disk', 'need')

    def free_disk(self, free, backups_elsewhere=False):
        """Pretend each folder has `free(path)` bytes free; optionally put the backups on another disk."""
        real_stat, real_statvfs = os.stat, os.statvfs

        def statvfs(path):
            st = real_statvfs(path)
            return os.statvfs_result((1, 1, st.f_blocks, free(path), free(path)) + tuple(st)[5:])

        def stat(path, *a, **k):
            st = real_stat(path, *a, **k)
            if backups_elsewhere and path == self.m.backups:
                fields = list(st)
                fields[2] = st.st_dev + 1
                return os.stat_result(fields)
            return st
        return mock.patch.multiple(check.os, statvfs=statvfs, stat=stat)

    def test_free_disk_is_twice_the_database_plus_floor(self):
        from golive import coldcopy
        self.m.standard()
        self.m.config(freeFloorMb=0)
        db = 4096 + 16 + 1024  # the fixture's database with its WAL
        with mock.patch.object(coldcopy, 'supports_reflink', return_value=False):
            # Two btrfs subvolumes with distinct st_dev can still fill one disk together.
            with self.free_disk(lambda path: 2 * db - 1, backups_elsewhere=True), \
                    mock.patch.object(coldcopy, '_btrfs_fsid', return_value=b'x' * 16):
                self.refused('free disk', 'need')
            with self.free_disk(lambda path: 2 * db):
                self.assertEqual(self.check()[0], 0)
        # A tiny clone works, but a restore's files would not be (no-copy-on-write folders): the restore's answer counts.
        with mock.patch.object(coldcopy, 'supports_reflink', return_value=True), \
                mock.patch.object(coldcopy, 'restores_by_reflink', return_value=False), \
                self.free_disk(lambda path: 2 * db - 1):
            self.refused('free disk', 'need')
        # With CoW reflink, copying shares extents so only database growth + tiny overhead + floor is needed.
        with mock.patch.object(coldcopy, 'supports_reflink', return_value=True):
            need = db + coldcopy.reflink_overhead(db)
            with self.free_disk(lambda path: need - 1):
                self.refused('free disk', 'need')
            with self.free_disk(lambda path: need):
                self.assertEqual(self.check()[0], 0)

    def test_free_disk_respects_shared_disk_section_and_reserve_configs(self):
        from golive import coldcopy
        self.m.standard()
        # Shared top-level "disk" section in machine.json (e.g. 15% reserve) applies even when freeFloorMb=0.
        with open(self.m.path('etc/machine.json')) as f:
            doc = json.load(f)
        doc['golive']['freeFloorMb'] = 0
        doc['disk'] = {'minFreePct': 15, 'minFreeGb': 0}
        self.m.write('etc/machine.json', json.dumps(doc))
        total = 1000 * check.MB
        real_statvfs = os.statvfs

        def fake_vfs(avail):
            def statvfs(path):
                st = real_statvfs(path)
                return os.statvfs_result((1, 1, total, avail, avail) + tuple(st)[5:])
            return mock.patch.object(check.os, 'statvfs', statvfs)

        with mock.patch.object(coldcopy, 'supports_reflink', return_value=True):
            with fake_vfs(140 * check.MB):  # below 15% (150 MB)
                self.refused('free disk', 'machine disk reserve')
            with fake_vfs(160 * check.MB):  # above 15% + tiny test DB
                self.assertEqual(self.check()[0], 0)

        # External job reserve config (e.g. backup tool with min_free_pct / min_free_gb) also raises the floor.
        ext = self.m.write('etc/backup-reserve.json', json.dumps({'min_free_pct': 20, 'min_free_gb': 0}))
        doc['golive']['diskReserveConfigs'] = [ext]
        self.m.write('etc/machine.json', json.dumps(doc))
        with mock.patch.object(coldcopy, 'supports_reflink', return_value=True):
            with fake_vfs(180 * check.MB):  # above 15% shared, below 20% external
                self.refused('free disk', 'reserve')
            with fake_vfs(210 * check.MB):
                self.assertEqual(self.check()[0], 0)

        # Unreadable reserve config fails closed (never silently ignored).
        os.unlink(ext)
        self.refused('free disk', 'cannot read disk reserve config')

    @mock.patch('golive.coldcopy._btrfs_fsid', return_value=None)
    def test_backups_on_another_disk_need_the_database_on_each(self, _fsid):
        self.m.standard()
        self.m.config(freeFloorMb=0)
        db = 4096 + 16 + 1024
        with self.free_disk(lambda path: db, backups_elsewhere=True):
            code, result, _ = self.check_json()
        self.assertEqual(code, 0, self.failed(result))
        self.assertEqual({c['name'] for c in result['checks'] if 'disk' in c['name']},
                         {'free disk (home)', 'free disk (backups)'})
        with self.free_disk(lambda path: db - 1 if path == self.m.backups else 10 * db, backups_elsewhere=True):
            self.refused('free disk (backups)', 'need')

    def test_every_reason_is_listed_at_once(self):
        self.m.standard(target='0.1.8')
        self.m.write('home/runtime/.restart-pending', '')
        os.remove(self.m.path('stage/SHA256SUMS'))
        failed = self.refused('no markers')
        self.assertTrue({'target is newer', 'target staged'} <= set(failed), failed)

    def test_missing_home(self):
        self.m.config(home=self.m.path('nowhere'))
        self.assertEqual(self.check()[0], 1)
        self.assertFalse(os.path.exists(self.m.path('nowhere')))


    def test_a_service_manager_error_still_prints_json(self):
        self.m.standard()
        self.m.write('bin/systemctl', '#!/bin/sh\necho no bus >&2\nexit 1\n', mode=0o755)
        code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        self.assertIn('no bus', self.failed(result)['boot service'])


    def test_an_unexpected_error_still_prints_json(self):
        # fork #187 nit: --json always prints JSON (never empty output), and it never reads as ok.
        self.m.standard()
        with mock.patch.object(check, '_checks', side_effect=KeyError('surprise')):
            code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        self.assertIs(result['ok'], False)
        self.assertIn('surprise', self.failed(result)['check ran'])


class CountsReportToReport(unittest.TestCase):
    """Fork #181: thread and project counts are compared report with report (the same build's way of counting on
    both sides), never with `t3 thread list` (one project, no sub-agents)."""

    def counts(self, **over):
        return fx.report(database={'counts': {**fx.report()['database']['counts'], **over}})

    def test_equal_reports_have_no_difference(self):
        self.assertEqual(live.compare_counts(self.counts(), self.counts()), [])

    def test_every_count_that_differs_is_named(self):
        said = live.compare_counts(self.counts(), self.counts(threads=39, threadsArchived=3))
        self.assertEqual(said, ['threads: 40 before, 39 after', 'threadsArchived: 2 before, 3 after'])

    def test_a_count_a_report_could_not_read_is_never_equal(self):
        # Fail toward refusing: a missing count (an older or newer schema reads as null), a missing database, no
        # report at all, or a count that is not a whole number cannot be shown equal.
        for before, after in ((self.counts(threads=None), self.counts(threads=None)),
                              (self.counts(), fx.report(database={'state': 'missing', 'counts': None})),
                              (None, self.counts()),
                              (self.counts(threads=True), self.counts(threads=1)),
                              (self.counts(projects=3.0), self.counts())):
            with self.subTest(before=str(before)[:40], after=str(after)[:40]):
                said = live.compare_counts(before, after)
                self.assertTrue(said and any('cannot be compared' in d for d in said), said)

    def test_the_plan_says_what_is_counted_and_with_what_it_is_compared(self):
        m = fx.Machine()
        self.addCleanup(m.close)
        m.standard()
        out = io.StringIO()
        self.assertEqual(check.main(['check'], out=out, err=io.StringIO()), 0)
        self.assertIn('40 threads (sub-agent and archived ones included, all projects), 3 projects', out.getvalue())
        self.assertIn('never with t3 thread list', out.getvalue())


class CannotRun(CheckBase):
    def test_no_machine_file_prints_a_template(self):
        code, _, err = self.check()
        self.assertEqual(code, 2)
        self.assertIn('not there', err)
        self.assertIn('"golive": {', err)
        self.assertIn('"stateDir"', err)

    def test_kit_folders_inside_the_t3_home_are_refused(self):
        # check promises to write nothing in the home: its lock (stateDir) must not be there, nor the backups or
        # the staged build. Nothing is created.
        self.m.standard()
        for key in ('stateDir', 'backupDir', 'stageDir'):
            for inside in ('home', 'home/kit'):
                with self.subTest(key=key, inside=inside):
                    self.m.config(**{key: self.m.path(inside)})
                    before = self.m.snapshot()
                    code, _, err = self.check()
                    self.assertEqual(code, 2, err)
                    self.assertIn(f'golive.{key}', err)
                    self.assertIn('inside it', err)
                    self.assertEqual(self.m.snapshot(), before, 'check wrote into the T3 home')
        os.symlink(self.m.home, self.m.path('home-link'))
        self.m.config(stateDir=self.m.path('home-link/kit'))
        self.assertEqual(self.check()[0], 2)

    def test_the_example_machine_file_section_is_accepted(self):
        with open(os.path.join(fx.COMMON, 'machine.example.json')) as f:
            section = json.load(f)['golive']
        cfg = config.Config(section)
        self.assertEqual((cfg.home, cfg.free_floor_mb), (section['home'], section['freeFloorMb']))
        self.assertEqual(set(section), set(config.SPEC))

    def test_the_state_folder_comes_from_the_machine_file_only(self):
        # A detached run (a transient user unit) and a shell see different environments; both must use the same
        # lock and journal, so no environment variable moves them.
        self.m.standard()
        self.m.config(stateDir=None)
        code, _, err = self.check()
        self.assertEqual(code, 2)
        self.assertIn('"stateDir" is missing', err)
        self.m.config()
        for xdg in ('a', 'b'):
            with mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.m.path(xdg), 'HOME': self.m.path(xdg)}):
                self.assertEqual(config.load().state_dir, self.m.state)
                self.assertEqual(self.check()[0], 0)
            self.assertFalse(os.path.exists(self.m.path(xdg)))

    def test_machine_file_problems_are_named(self):
        cases = {
            'unknown key': ({'version': 1, 'golive': {'home': '/h', 'targetVersion': '1.0.0', 'stageDir': '/s',
                                                      'backupDir': '/b', 'quietCommand': 'x'}}, 'quietCommand'),
            'missing key': ({'version': 1, 'golive': {'home': '/h'}}, 'missing'),
            'no target and no releaseBaseUrl': ({'version': 1, 'golive': {'home': '/h', 'stageDir': '/s',
                                                                          'backupDir': '/b', 'stateDir': '/st'}},
                                                '"targetVersion" is missing'),
            'newer version': ({'version': 2, 'golive': {}}, 'version 2'),
            'no section': ({'version': 1, 'heavy': {}}, 'no "golive" section'),
            'relative path': ({'version': 1, 'golive': {'home': 'h', 'targetVersion': '1.0.0', 'stageDir': '/s',
                                                        'backupDir': '/b'}}, 'absolute'),
            'bad version': ({'version': 1, 'golive': {'home': '/h', 'targetVersion': 'latest', 'stageDir': '/s',
                                                      'backupDir': '/b'}}, 'exact version'),
            'non-https releaseBaseUrl': ({'version': 1, 'golive': {'home': '/h', 'targetVersion': '1.0.0',
                                                                   'stageDir': '/s', 'backupDir': '/b',
                                                                   'stateDir': '/st',
                                                                   'releaseBaseUrl': 'http://example.test/dl'}},
                                         'https://'),
            'credentials in releaseBaseUrl': ({'version': 1, 'golive': {'home': '/h', 'targetVersion': '1.0.0',
                                                                        'stageDir': '/s', 'backupDir': '/b',
                                                                        'stateDir': '/st',
                                                                        'releaseBaseUrl': 'https://u:p@example.test'}},
                                              'https://'),
        }
        for label, (data, words) in cases.items():
            with self.subTest(label):
                self.m.write('etc/machine.json', json.dumps(data))
                code, _, err = self.check()
                self.assertEqual(code, 2)
                self.assertIn(words, err)
                self.assertIn(self.m.path('etc/machine.json'), err)

    def test_machine_file_must_be_root_owned_and_not_writable_by_others(self):
        self.m.standard()
        os.chmod(self.m.path('etc/machine.json'), 0o664)
        code, _, err = self.check()
        self.assertEqual((code, 'writable by group' in err), (2, True))
        os.chmod(self.m.path('etc/machine.json'), 0o644)
        fx.config.MACHINE_OWNER = os.getuid() + 1
        code, _, err = self.check()
        self.assertEqual((code, 'owned by uid' in err), (2, True))

    def test_the_shipped_command_loads(self):
        p = subprocess.run([os.path.join(fx.KIT, 'bin', 't3-golive'), 'check', '--help'], capture_output=True,
                           text=True, timeout=60, stdin=subprocess.DEVNULL, env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('Read only: may the live T3 move to the target build now?', p.stdout)

    def test_stable_update_command_prefers_current_link(self):
        root = self.m.path('libexec/t3-golive')
        ver = os.path.join(root, 'versions', 'abc123')
        real_cmd = os.path.join(ver, 'bin', 't3-golive-update')
        os.makedirs(os.path.dirname(real_cmd), exist_ok=True)
        with open(real_cmd, 'w', encoding='utf-8') as f:
            f.write('#!/bin/sh\n')
        os.symlink(ver, os.path.join(root, 'current'))
        self.assertEqual(check.stable_update_command(real_cmd),
                         os.path.join(root, 'current', 'bin', 't3-golive-update'))
        # Falls back to the given path when not under a `versions/<sha>` tree or `current` points elsewhere.
        self.assertEqual(check.stable_update_command(self.m.path('other/bin/t3-golive-update')),
                         self.m.path('other/bin/t3-golive-update'))

    def test_no_service_manager(self):
        self.m.standard()
        fx.osadapter.SYSTEMCTL = self.m.path('bin/none')
        code, _, err = self.check()
        self.assertEqual(code, 2)
        self.assertIn('needs systemd', err)
        self.assertEqual(self.m.calls('stub-t3-calls.jsonl'), [])


KILLED = '''import os, sys
sys.path[:0] = {paths!r}
from golive import journal
with journal.run({state!r}, {command!r}) as r:
    with r.step({step!r}):
        os.kill(os.getpid(), 9)
'''

HOLD = '''import os, sys, time
sys.path[:0] = {paths!r}
from golive import journal
with journal.run({state!r}, 'copy') as r:
    with r.step('stop-service'):
        pass
    with r.step('cold-copy', database='statev2.sqlite'):
        print('ready', flush=True)
        if {kill}:
            os.kill(os.getpid(), 9)
        time.sleep(60)
'''


class WithJournal(CheckBase):
    def hold(self, kill):
        code = HOLD.format(paths=[os.path.join(fx.KIT, 'lib'), fx.COMMON], state=self.m.state, kill=kill)
        p = subprocess.Popen([sys.executable, '-I', '-B', '-c', code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(fx.kill, p)
        self.assertEqual(p.stdout.readline().strip(), 'ready')
        return p

    def test_check_is_refused_while_a_run_is_active(self):
        self.m.standard()
        p = self.hold(kill=False)
        code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        self.assertIn(f'copy (pid {p.pid}', self.failed(result)['one run at a time'])

    def test_a_run_killed_half_way_is_reported(self):
        self.m.standard()
        p = self.hold(kill=True)
        p.wait()
        code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        detail = self.failed(result)['journal']
        self.assertIn('(copy, pid', detail)
        self.assertIn('step "cold-copy" started', detail)

    def test_a_run_that_failed_before_its_first_step_is_a_note(self):
        self.m.standard()
        with self.assertRaises(RuntimeError):
            with journal.run(self.m.state, 'copy'):
                raise RuntimeError('disk full')
        code, result, _ = self.check_json()
        self.assertEqual(code, 0)
        self.assertIn('ended failed before its first step: RuntimeError: disk full', ' '.join(result['info']))

    def test_a_run_that_failed_after_a_step_is_refused_until_settled(self):
        self.m.standard()
        with self.assertRaises(OSError):
            with journal.run(self.m.state, 'copy') as r:
                with r.step('stop-service'):
                    raise OSError('no bus')
        code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        detail = self.failed(result)['journal']
        self.assertIn('ended failed after step "stop-service" started', detail)
        self.assertIn('t3-golive settle --reason', detail)
        code, out, err = self.check_settle('started the service again by hand')
        self.assertEqual(code, 0, err)
        self.assertIn('settled: the last run (copy', out)
        self.assertEqual(self.check()[0], 0)
        self.assertIn('nothing to settle', self.check_settle('again')[1])

    def check_settle(self, reason):
        out, err = io.StringIO(), io.StringIO()
        code = check.main(['settle', '--reason', reason], out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_a_damaged_journal_names_the_file_and_how_to_settle(self):
        self.m.standard()
        for _ in range(2):
            with journal.run(self.m.state, 'copy'):
                pass
        path = os.path.join(self.m.state, 'journal.jsonl')
        lines = open(path, 'rb').read().split(b'\n')
        with open(path, 'wb') as f:
            f.write(b'\n'.join([lines[0].replace(b'copy', b'kopy')] + lines[1:]))
        code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        detail = self.failed(result)['journal']
        self.assertIn(path, detail)
        self.assertIn('t3-golive settle', detail)
        code, out, err = self.check_settle('read it; the home is on the old build')
        self.assertEqual(code, 0, err)
        self.assertIn('moved the damaged journal aside to ' + path + '.damaged-', out)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.check()[0], 0)

    def test_a_journal_from_a_newer_kit_says_update_the_kit(self):
        self.m.standard()
        path = os.path.join(self.m.state, 'journal.jsonl')
        os.makedirs(self.m.state)
        self.m.write(path, json.dumps({'v': 2, 'whatever': 'new'}) + '\n')
        code, result, _ = self.check_json()
        self.assertEqual(code, 1)
        detail = self.failed(result)['journal']
        self.assertIn('newer go-live kit', detail)
        self.assertIn('update the kit', detail)
        self.assertNotIn('cannot be trusted', detail)
        code, _, err = self.check_settle('x')
        self.assertEqual(code, 1)
        self.assertIn('update the kit', err)
        self.assertTrue(os.path.exists(path), 'settle moved a newer kit\'s journal')

    def test_switch_can_run_check_under_its_own_run(self):
        # The later switch holds its own exclusive run and must pass check inside it: no gap between the two.
        self.m.standard()
        cfg = config.load()
        adapter = fx.osadapter.SystemdUser()
        with journal.run(self.m.state, 'switch') as r:
            code, result = check.run_check(cfg, adapter, own_run=r)  # a pre-check: before the first step
            self.assertEqual(code, 0, self.failed(result))
            # Without its run it is Busy like anyone else, and a run that does not hold the lock is refused.
            code, result = check.run_check(cfg, adapter)
            self.assertIn('one run at a time', self.failed(result))
            with self.assertRaises(ValueError):
                check.run_check(cfg, adapter, own_run=journal.Run(self.m.state, 'switch'))
        with self.assertRaises(ValueError):
            check.run_check(cfg, adapter, own_run=r)  # the run has ended: it holds no lock now
        os.makedirs(self.m.path('other-state'))
        with journal.run(self.m.path('other-state'), 'switch') as other:
            with self.assertRaises(ValueError):
                check.run_check(cfg, adapter, own_run=other)

    def test_the_check_is_a_pre_check_never_a_step(self):
        # fork #186: a check inside a step made every refused pre-check a run to settle. It runs before the first
        # step; inside one it is refused, and a run refused by it ends "refused" with nothing to settle.
        self.m.standard()
        cfg, adapter = config.load(), fx.osadapter.SystemdUser()
        with journal.run(self.m.state, 'switch') as r:
            with self.assertRaises(ValueError) as e:
                with r.step('check'):
                    check.run_check(cfg, adapter, own_run=r)
            self.assertIn('before the first step', str(e.exception))
        journal.settle(self.m.state, 'test')
        self.m.write('home/runtime/.restart-pending', '')
        with self.assertRaises(journal.Refused):
            with journal.run(self.m.state, 'switch') as r:
                code, result = check.run_check(cfg, adapter, own_run=r)
                self.assertEqual(code, 1)
                raise journal.Refused('; '.join(self.failed(result)))
        self.assertEqual(journal.read(self.m.state)[0][-1]['end']['result'], 'refused')
        self.assertIsNone(journal.unfinished(self.m.state))
        os.remove(self.m.path('home/runtime/.restart-pending'))
        self.assertEqual(self.check()[0], 0)

    def test_own_run_still_sees_an_earlier_run_to_settle(self):
        self.m.standard()
        with self.assertRaises(OSError):
            with journal.run(self.m.state, 'copy') as r:
                with r.step('stop-service'):
                    raise OSError('x')
        # journal.run refuses first; check under a run is never a way past an unsettled run.
        with self.assertRaises(journal.Unfinished):
            with journal.run(self.m.state, 'switch'):
                pass

    def test_two_checks_may_run_together(self):
        self.m.standard()
        with journal.lock(self.m.state, 'check', exclusive=False):
            self.assertEqual(self.check()[0], 0)


# The live build's `__fork-report --activity` as the quiet command runs it: records its argv, prints a reading.
ACTIVITY_STUB = '''#!{python} -I
import json, sys
with open({calls!r}, 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
with open({reading!r}) as f:
    text = f.read()
sys.stdout.write(text)
sys.exit(0 if '"quiet": true' in text else 1)
'''


class Quiet(CheckBase):
    """t3-golive quiet: the live build's own activity reading decides (it counts turns, not processes, so T3's
    launcher never holds the window); the always-on threads go to it; anything it cannot ask is not quiet."""

    def run_quiet(self, reading, then=None, **golive):
        self.m.standard()
        self.m.config(**golive)
        if then is not None:
            then()
        self.m.write('reading.txt', reading if isinstance(reading, str) else json.dumps(reading))
        stub = self.m.write('bin/t3-activity-stub', ACTIVITY_STUB.format(
            python=sys.executable, calls=self.m.path('activity-calls.jsonl'), reading=self.m.path('reading.txt')),
            mode=0o755)
        asked, real = [], quiet.ask
        def ask(binary, home, always_on):
            asked.append(binary)
            return real(stub, home, always_on)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(quiet, 'ask', ask):
            code = check.main(['quiet'], out=out, err=err)
        return code, out.getvalue() + err.getvalue(), asked

    def test_the_live_builds_reading_decides_and_anything_unread_is_not_quiet(self):
        rows = [
            # (row, reading, machine-file fields, exit code, first words)
            ('quiet, the always-on threads passed on', {'quiet': True, 'reason': 'only always-on threads are working'},
             {'alwaysOnThreads': ['overseer', 'orch']}, 0, 'quiet: only always-on'),
            ('a child thread working', {'quiet': False, 'reason': '1 running turn', 'state': 'busy'}, {}, 1,
             'busy (busy): 1 running turn'),
            # The threads that hold it are named; the line stays short enough that copy and follow keep its start.
            ('a long list of holders',
             {'quiet': False, 'state': 'busy', 'reason': '1 background task; held by "Switch helper" (thread-w): '
              + 'command "until t3-golive status; do sleep 30; done" ' * 20}, {}, 1,
             'busy (busy): 1 background task; held by "Switch helper" (thread-w): command'),
            ('a live build that refuses the flag', 'error: unknown flag --always-on-threads\n',
             {'alwaysOnThreads': ['overseer']}, 2, 'cannot tell: the live build gave no activity reading'),
        ]
        for row, reading, golive, code, said in rows:
            with self.subTest(row):
                self.setUp()
                got, text, asked = self.run_quiet(reading, **golive)
                self.assertEqual((got, text.splitlines()[0][:len(said)]), (code, said), text)
                self.assertLessEqual(len(text.splitlines()[0]), quiet.LINE_MAX, text)
                self.assertEqual(asked, [self.m.path(f'home/runtime/versions/{fx.LIVE}/t3')])
                argv = self.m.calls('activity-calls.jsonl')[-1]
                self.assertEqual(argv[:4], ['__fork-report', '--base-dir', self.m.home, '--activity'])
                ids = golive.get('alwaysOnThreads')
                self.assertEqual(argv[4:], ['--always-on-threads', ','.join(ids)] if ids else [])
        with self.subTest('no live server: nothing is asked'):
            self.setUp()
            got, text, asked = self.run_quiet(
                {'quiet': True}, then=lambda: os.remove(self.m.path('home/userdata/server-runtime.json')))
            self.assertEqual((got, asked), (2, []), text)
            self.assertTrue(text.startswith('cannot tell: '), text)
        with self.subTest('no temp folder to run it in: cannot tell, not a traceback'):
            self.setUp()
            with mock.patch.object(quiet.tempfile, 'TemporaryDirectory', side_effect=OSError('disk full')):
                got, text, asked = self.run_quiet({'quiet': True})
            self.assertEqual(got, 2, text)
            self.assertTrue(text.startswith('cannot tell: '), text)
        with self.subTest('the service lookup and the reading together fit in the quiet wait of the kit'):
            self.assertLess(quiet.SERVICE_TIMEOUT + quiet.TIMEOUT, coldcopy.QUIET_TIMEOUT)
        with self.subTest('an always-on entry that is no thread id is refused'):
            self.setUp()
            got, text, asked = self.run_quiet({'quiet': True}, alwaysOnThreads=['a,b'])
            self.assertEqual((got, asked), (2, []), text)
            self.assertIn('alwaysOnThreads', text)


if __name__ == '__main__':
    unittest.main()
