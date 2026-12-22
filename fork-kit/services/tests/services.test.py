"""fork-services on a fake host in a temporary folder: every fixed path under PREFIX, the current user as root, a
fake systemctl, journalctl and unit-watch (scripts that log how they were called). No root, no systemd, no network.

  python3 -I -B fork-kit/services/tests/services.test.py
"""
import contextlib, io, json, os, pwd, shutil, sys, tempfile, unittest

sys.dont_write_bytecode = True
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(KIT, 'lib'), os.path.join(os.path.dirname(KIT), 'common')]
from services import cli, decl, units  # noqa: E402

ME = pwd.getpwuid(os.geteuid()).pw_name
UNIT = '/etc/systemd/system/fork-svc.demo.web.service'
USER_UNIT = '/etc/systemd/user/fork-svc.demo.mail.service'

# systemctl: answers `show` from state.json ({unit: {property: value}}), moves units on enable/disable/restart, fails
# the verbs named in state.json's "fail"; every call is a line of calls.jsonl
FAKE_SYSTEMCTL = r'''
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
state_path = os.path.join(here, 'state.json')
args = sys.argv[1:]
with open(os.path.join(here, 'calls.jsonl'), 'a') as f:
    f.write(json.dumps(args) + '\n')
state = json.load(open(state_path)) if os.path.exists(state_path) else {}
words = [a for a in args if not a.startswith('--') or a == '--now']
verb = words[0]
if verb in state.get('fail', []):
    sys.exit('Failed to connect to bus')
names = args[args.index('--') + 1:] if '--' in args else []
units = state.setdefault('units', {})
if verb == 'show':
    for n in names:
        p = dict({'LoadState': 'loaded', 'ActiveState': 'inactive', 'SubState': 'dead', 'UnitFileState': 'disabled',
                  'NRestarts': '0', 'ActiveEnterTimestamp': '', 'NeedDaemonReload': 'no'}, **units.get(n, {}))
        print('\n'.join(f'{k}={v}' for k, v in p.items()) + '\n')
for n in names:
    if verb in ('enable', 'restart'):
        units.setdefault(n, {}).update(ActiveState='active', SubState='running', ActiveEnterTimestamp='Mon 10:00')
        if verb == 'enable':
            units[n]['UnitFileState'] = 'enabled'
    elif verb == 'disable':
        units.setdefault(n, {}).update(ActiveState='inactive', SubState='dead', UnitFileState='disabled')
if verb == 'daemon-reload':
    for p in units.values():
        p['NeedDaemonReload'] = 'no'
json.dump(state, open(state_path, 'w'))
'''
FAKE_LOGGER = r'''
import json, os, sys
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'calls.jsonl'), 'a') as f:
    f.write(json.dumps([os.path.basename(__file__)] + sys.argv[1:] + ['HOME=' + os.environ.get('HOME', '')]) + '\n')
'''


class Host(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix='fork-services-test-'))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.bin = os.path.join(self.root, 'fake')
        os.makedirs(self.bin)
        for name, body in (('systemctl', FAKE_SYSTEMCTL), ('unit-watch', FAKE_LOGGER), ('journalctl', FAKE_LOGGER)):
            self.program(os.path.join(self.bin, name), f'#!{sys.executable}\n{body}')
        self.app = self.program(self.path('/opt/demo/run'), '#!/bin/sh\n')
        self.machine = os.path.join(self.root, 'machine.json')
        self.machine_file({'notifyUser': ME, 'machineName': 'box-a'})
        saved = (decl.PREFIX, decl.OWNER_UID, cli.MACHINE_FILE, cli.MACHINE_OWNER, cli.ROOT_UID)
        self.addCleanup(lambda: (setattr(decl, 'PREFIX', saved[0]), setattr(decl, 'OWNER_UID', saved[1]),
                                 setattr(cli, 'MACHINE_FILE', saved[2]), setattr(cli, 'MACHINE_OWNER', saved[3]),
                                 setattr(cli, 'ROOT_UID', saved[4])))
        decl.PREFIX, decl.OWNER_UID = self.root, os.geteuid()
        cli.MACHINE_FILE, cli.MACHINE_OWNER, cli.ROOT_UID = self.machine, os.geteuid(), os.geteuid()

    def path(self, p):
        return self.root + p

    def program(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)
        os.chmod(path, 0o755)
        return path

    def machine_file(self, section):
        with open(self.machine, 'w') as f:
            json.dump({'version': 1, 'services': dict(section, systemctl=os.path.join(self.bin, 'systemctl'),
                                                      journalctl=os.path.join(self.bin, 'journalctl'),
                                                      unitWatch=os.path.join(self.bin, 'unit-watch'))}, f)
        os.chmod(self.machine, 0o644)

    def declare(self, services, project='demo', mode=0o644):
        path = self.path(f'/etc/fork-kit/services/{project}.json')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            json.dump({'version': 1, 'services': services}, f)
        os.chmod(path, mode)

    def web(self, **kw):
        return dict({'scope': 'system', 'user': ME, 'command': ['/opt/demo/run', '--port', '8080', '50%', '$HOME'],
                     'health': {'command': ['/opt/demo/run', 'ping']}}, **kw)

    def main(self, *argv, env=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(argv), env=env)
        return code, out.getvalue()

    def calls(self):
        try:
            with open(os.path.join(self.bin, 'calls.jsonl')) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def acting(self):
        """The calls that change something (every one but `show`)."""
        return [c for c in self.calls() if 'show' not in c]

    def set_units(self, units_):
        with open(os.path.join(self.bin, 'state.json'), 'w') as f:
            json.dump({'units': units_}, f)

    def read(self, p):
        with open(self.path(p)) as f:
            return f.read()


class Install(Host):
    def test_install_writes_a_unit_that_restarts_on_failure_reports_each_stop_and_checks_health_at_start(self):
        self.declare({'web': self.web(workingDirectory='/opt/demo', envFile='/etc/fork-kit/services/demo.env')})
        with open(self.path('/etc/fork-kit/services/demo.env'), 'w') as f:
            f.write('PORT=8080\n')
        code, out = self.main('install', 'demo')
        self.assertEqual(code, 0, out)
        text = self.read(UNIT)
        self.assertTrue(text.startswith(units.HEADER))
        for line in (f'User={ME}', 'ExecStart="/opt/demo/run" "--port" "8080" "50%%" "$$HOME"',
                     'ExecStartPost="/opt/demo/run" "ping"', 'Restart=on-failure', 'RestartSec=5',
                     f'ExecStopPost=-+{units.HOOK} system demo web', 'WorkingDirectory=/opt/demo',
                     'EnvironmentFile=/etc/fork-kit/services/demo.env', 'WantedBy=multi-user.target'):
            self.assertIn(line + '\n', text)
        self.assertEqual(self.acting(), [['--no-pager', 'daemon-reload']])     # written and loaded, not started

    def test_install_twice_writes_identical_files_and_reloads_or_restarts_nothing(self):
        self.declare({'web': self.web()})
        self.assertEqual(self.main('install')[0], 0)
        before, calls = self.read(UNIT), len(self.acting())
        mtime = os.stat(self.path(UNIT)).st_mtime_ns
        code, out = self.main('install')
        self.assertEqual(code, 0, out)
        self.assertEqual((self.read(UNIT), os.stat(self.path(UNIT)).st_mtime_ns), (before, mtime))
        self.assertEqual(len(self.acting()), calls)
        self.assertNotIn('wrote', out)

    def test_a_run_stopped_before_its_reload_is_reloaded_by_the_next_one(self):
        self.declare({'web': self.web()})
        units.write(UNIT, units.render(decl.load('demo')[0]))      # written, then the run stopped
        self.set_units({'fork-svc.demo.web.service': {'NeedDaemonReload': 'yes'}})
        self.assertEqual(self.main('install')[0], 0)
        self.assertEqual(self.acting(), [['--no-pager', 'daemon-reload']])

    def test_a_unit_the_kit_did_not_write_is_never_overwritten_or_removed(self):
        self.declare({'web': self.web()})
        os.makedirs(self.path('/etc/systemd/system'))
        with open(self.path(UNIT), 'w') as f:
            f.write('[Service]\nExecStart=/bin/true\n')
        os.symlink('/dev/null', self.path(USER_UNIT.replace('/user/', '/system/').replace('mail', 'mail2')))
        code, out = self.main('install', 'demo')
        self.assertEqual(code, 1)
        self.assertIn('was not written by this kit: never overwritten', out)
        self.assertEqual(self.read(UNIT), '[Service]\nExecStart=/bin/true\n')
        self.assertEqual(self.main('uninstall', 'demo')[0], 0)
        self.assertEqual(self.read(UNIT), '[Service]\nExecStart=/bin/true\n')
        self.assertTrue(os.path.islink(self.path('/etc/systemd/system/fork-svc.demo.mail2.service')))
        self.assertEqual(self.acting(), [])

    def test_a_declaration_others_could_write_or_a_program_others_could_change_is_refused(self):
        self.declare({'web': self.web()}, mode=0o666)
        code, out = self.main('install', 'demo')
        self.assertEqual(code, 1)
        self.assertIn('writable by group or others', out)
        self.declare({'web': self.web(command=['run'])})
        self.assertIn('must start with the program\'s full path', self.main('install', 'demo')[1])
        self.declare({'web': self.web()})
        os.chmod(self.app, 0o777)
        self.assertIn('the program /opt/demo/run', self.main('install', 'demo')[1])
        self.assertFalse(os.path.exists(self.path(UNIT)))

    def test_a_system_unit_needs_someone_to_send_its_crash_reports_as(self):
        self.machine_file({})
        self.declare({'web': self.web()})
        code, out = self.main('install', 'demo')
        self.assertEqual(code, 1)
        self.assertIn('notifyUser', out)
        self.assertFalse(os.path.exists(self.path(UNIT)))

    def test_a_service_no_longer_declared_is_left_over_until_uninstall_stops_and_removes_it(self):
        self.declare({'web': self.web(), 'mail': {'scope': 'user', 'user': ME, 'command': ['/opt/demo/run']}})
        self.assertEqual(self.main('install')[0], 0)
        self.declare({'web': self.web()})
        code, out = self.main('install')
        self.assertEqual(code, 0, out)
        self.assertIn(f'left over: {USER_UNIT}', out)
        self.assertTrue(os.path.exists(self.path(USER_UNIT)))
        e = {x['name']: x for x in json.loads(self.main('list', '--json')[1])['services']}['mail']
        self.assertEqual((e['declared'], e['installed'], e['problem'][:9]), (False, True, 'left over'))
        before = len(self.acting())
        self.assertEqual(self.main('uninstall', 'demo', 'mail')[0], 0)
        self.assertFalse(os.path.exists(self.path(USER_UNIT)))
        self.assertTrue(os.path.exists(self.path(UNIT)))
        self.assertEqual(self.acting()[before:], [['--user', '--no-pager', 'disable', '--now', '--',
                                                   'fork-svc.demo.mail.service'], ['--user', '--no-pager',
                                                                                   'daemon-reload']])

    def test_uninstall_keeps_a_unit_it_could_not_stop(self):
        self.declare({'web': self.web()})
        self.main('install')
        with open(os.path.join(self.bin, 'state.json'), 'w') as f:
            json.dump({'fail': ['disable']}, f)
        code, out = self.main('uninstall', 'demo')
        self.assertEqual(code, 1)
        self.assertIn('kept: it could not be stopped', out)
        self.assertTrue(os.path.exists(self.path(UNIT)))


class Run(Host):
    def setUp(self):
        super().setUp()
        self.declare({'web': self.web(), 'mail': {'scope': 'user', 'user': 'root', 'command': ['/opt/demo/run']}})
        self.assertEqual(self.main('install')[0], 0)

    def test_start_stays_on_after_a_reboot_stop_stays_off_and_root_reaches_another_users_manager(self):
        self.main('start', 'demo', 'web')
        self.main('stop', 'demo', 'web')
        self.main('restart', 'demo', 'mail')
        self.assertEqual(self.acting()[-3:], [
            ['--no-pager', 'enable', '--now', '--', 'fork-svc.demo.web.service'],
            ['--no-pager', 'disable', '--now', '--', 'fork-svc.demo.web.service'],
            ['--user', '--machine=root@', '--no-pager', 'restart', '--', 'fork-svc.demo.mail.service']])

    def test_a_crash_sends_exactly_one_report_and_a_clean_stop_none(self):
        env = {'SERVICE_RESULT': 'exit-code', 'EXIT_CODE': 'exited', 'EXIT_STATUS': '1'}
        self.assertEqual(self.main('hook', 'system', 'demo', 'web', env=env)[0], 0)
        self.assertEqual(self.main('hook', 'system', 'demo', 'web',
                                   env={'SERVICE_RESULT': 'success', 'EXIT_CODE': 'killed', 'EXIT_STATUS': 'TERM'})[0], 0)
        notes = [c for c in self.calls() if c[0] == 'unit-watch']
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0][1], 'note')
        self.assertIn('[services] box-a: demo/web (system unit fork-svc.demo.web.service) stopped: exit-code '
                      '(exited 1). systemd starts it again', notes[0][2])
        self.assertEqual(notes[0][3], 'HOME=' + pwd.getpwnam(ME).pw_dir)       # sent as notifyUser

    def test_a_report_that_cannot_go_out_never_fails_the_stop(self):
        self.program(os.path.join(self.bin, 'unit-watch'), '#!/bin/sh\nexit 1\n')
        code, out = self.main('hook', 'user', 'demo', 'mail', env={'SERVICE_RESULT': 'signal', 'EXIT_CODE': 'killed',
                                                                   'EXIT_STATUS': 'SEGV'})
        self.assertEqual(code, 0)
        self.assertIn('stopped: signal (killed SEGV)', out)          # the journal has it
        self.assertIn('unit-watch note exited 1', out)

    def test_list_json_keeps_its_shape_and_checks_health_of_running_services_only(self):
        self.main('start', 'demo', 'web')
        doc = json.loads(self.main('list', '--json')[1])
        self.assertEqual((doc['schema'], doc['machine'], doc['problems']), ('fork-services/1', 'box-a', []))
        web, mail = doc['services']                     # by scope, project, name: always the same order
        self.assertEqual(sorted(web), sorted(['project', 'name', 'unit', 'scope', 'user', 'declared', 'installed',
                                              'upToDate', 'state', 'activeState', 'subState', 'enabled', 'restarts',
                                              'since', 'health', 'healthDetail', 'problem']))
        self.assertEqual((web['state'], web['enabled'], web['health'], web['restarts'], web['upToDate']),
                         ('running', True, 'ok', 0, True))
        self.assertEqual((mail['state'], mail['health']), ('stopped', 'none'))
        self.program(self.app, '#!/bin/sh\necho down >&2\nexit 3\n')
        web = {e['name']: e for e in json.loads(self.main('list', '--json')[1])['services']}['web']
        self.assertEqual((web['health'], web['healthDetail']), ('failing', 'exit 3: down'))

    def test_a_declaration_that_cannot_be_read_is_a_problem_never_a_silent_drop_and_no_kit_is_an_empty_list(self):
        self.declare({'web': {'scope': 'system'}})
        doc = json.loads(self.main('list', '--json')[1])
        self.assertIn('"user" is missing', doc['problems'][0])
        self.assertEqual({(e['name'], e['declared']) for e in doc['services']}, {('web', None), ('mail', None)})
        shutil.rmtree(self.path('/etc'))
        self.assertEqual(json.loads(self.main('list', '--json')[1])['services'], [])

    def test_logs_read_the_units_journal(self):
        self.assertEqual(self.main('logs', 'demo', 'mail', '-n', '5')[0], 0)
        self.assertEqual(self.calls()[-1][:6], ['journalctl', '--user-unit=fork-svc.demo.mail.service', '-n', '5',
                                                '--no-pager', '-o'])


class Text(unittest.TestCase):
    def test_a_word_is_taken_as_it_is(self):
        self.assertEqual(units.quote('a "b" \\ %h $X'), '"a \\"b\\" \\\\ %%h $$X"')

    def test_the_example_declaration_and_machine_file_section_parse(self):
        with open(os.path.join(KIT, 'project.example.json')) as f:
            data = json.load(f)
        self.assertEqual(data['version'], decl.VERSION)
        for name, d in data['services'].items():
            decl.machine_file.fields(d, decl.SERVICE, name)
        with open(os.path.join(os.path.dirname(KIT), 'common', 'machine.example.json')) as f:
            decl.machine_file.fields(json.load(f)['services'], cli.SPEC, 'example')


if __name__ == '__main__':
    unittest.main(verbosity=2)
