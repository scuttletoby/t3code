"""schedule-kick's keep-on part (lib/schedulekick/keepon.py): turn the named workflows back on. A fake GitHub in the
process (the workflow list and the enable call), a fixed clock, a fake alert channel and a temporary state folder.
No root, no systemd, no network.

  python3 -I -B fork-kit/schedule-kick/tests/keepon.test.py

The rules: only the named workflows, only from the off states it knows, never a switch-off (the client has no such
call); one list call per entry a pass, with the last answer's ETag (a 304 reuses its rows), fewer while the list stays
unchanged (30 s, 60 s, ... maxBackoffSeconds) and every pass again after any change, enable, error, config change or
`--accept`. The state question: runs again (on: no call; two passes at once: the second does nothing), stops half-way
(turned on, state not written: the next pass finds it on), old, broken or empty state (read as empty; a broken or
missing `lists` record is a full call without an ETag), a target that is gone or in a state it does not know (error,
alert at most once an hour), and API errors (error and alert; a rate limit pauses: exit 0, one budget message). `every` entries (class Every):
each workflow but the ones `off` names (without case; a stale name is a warning), a first pass that only reports,
`--accept`, at most maxPerPass a pass (the rest wait 10 minutes, one cap alert an hour, a failed one goes last), the
owner told of a first re-enable (a failed send or a stop half-way tells
next pass; broken state is a first pass again), a full page refused, and the config's reasons.
A block of Actions on GitHub's side (every workflow on, every dispatch refused) is found by a probe dispatch every 15
minutes: an error each pass while it lasts, one message, cleared only by GitHub's usual answer ("No ref found"; any
other answer keeps the last result), its status kept on a pass whose list call fails; state without `probes` probes at
once. A probe branch that exists (GitHub takes the probe: a real run) is an error with one message and no more probes
until a read finds it gone.
RedCheck breaks each rule in a copy of lib/schedulekick/ and shows
its test then fails.
"""
import datetime, fcntl, io, json, os, re, shutil, subprocess, sys, tempfile, unittest, urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kick_fixture import LIB, FakeApi, at, github, keepon, kick, red_check  # noqa: E402

THIS = os.path.abspath(__file__)
NOW = at('2026-11-28T03:11:05')
REPO = 'example-owner/app'


def rows(**states):
    return [{'id': n + 1, 'path': f'.github/workflows/{name}.yml', 'state': state}
            for n, (name, state) in enumerate(states.items())]


class KeepOn(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='schedule-kick-keepon-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = kick.state_folder(os.path.join(self.tmp, 'state'))
        self.api = FakeApi(NOW)
        self.alerts, self.events = [], []
        self.cfg = kick.Config('cfg.json', ('tokenFile', '/x'), [], [],
                               [kick.KeepOnEntry(REPO, ['fork-tests.yml', 'fork-follow.yml'])])

    def send(self, text, event='workflow-off'):
        self.alerts.append(text)
        self.events.append(event)
        return True, ''

    def keep_on(self, now=NOW, cfg=None):
        out, err = io.StringIO(), io.StringIO()
        code = keepon.run(cfg or self.cfg, self.folder, self.api, now, out, err, kick.write_json, kick.waiting_until,
                          kick.pause, kick.epoch, kick.MIN_REMAINING, send=self.send)
        return code, out.getvalue() + err.getvalue()

    def status(self):
        with open(os.path.join(self.folder, 'keep-on-status.json')) as f:
            return json.load(f)

    def enables(self):
        return [c[2] for c in self.api.calls if c[0] == 'enable']

    def list_calls(self):
        """The calls but the Actions probe (a dispatch every 15 minutes)."""
        return [c for c in self.api.calls if c[0] != 'dispatch']

    def test_a_switched_off_target_is_turned_back_on_with_an_alert_line(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        code, out = self.keep_on()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.enables(), [1])
        self.assertIn(f'schedule-kick keep-on: ALERT {REPO} fork-tests.yml: was disabled_manually: turned back on', out)
        self.assertEqual(self.status()['targets'][f'{REPO} fork-tests.yml']['result'], 're-enabled')
        self.assertEqual((len(self.alerts), self.events), (1, ['workflow-off']))     # every re-enable is told
        self.assertIn(f'{REPO} fork-tests.yml: keep-on turned it back on. It was disabled_manually', self.alerts[0])
        self.assertIn('take it out of the keepOn entry', self.alerts[0])

    def test_re_enables_within_the_hour_are_told_together_after_it(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        for minutes in (0, 20, 40):                             # something switches it off every 20 minutes
            self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'
            self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=minutes))[0], 0)
        self.assertEqual((self.enables(), len(self.alerts)), ([1, 1, 1], 1))
        self.api.fail['enable'] = github.ApiError('HTTP 403', status=403)       # a refused one is no re-enable
        self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=50))[0], 1)
        self.api.workflow_rows[REPO][0]['state'] = 'active'
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=61))[0], 0)
        self.assertIn('fork-tests.yml: keep-on turned it back on 2 times since the last message', self.alerts[-1])
        told = len(self.alerts)
        self.keep_on(NOW + datetime.timedelta(minutes=125))
        self.assertEqual(len(self.alerts), told)                # nothing is left to tell

    def test_a_re_enable_says_what_github_tells_about_who_switched_it_off(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually',
                                                'fork-follow': 'disabled_inactivity'})}
        code, out = self.keep_on()
        self.assertEqual(code, 0, out)
        self.assertIn('fork-tests.yml: was disabled_manually: turned back on (re-enable number 1 since the state '
                      'began); GitHub says a person or a token switched it off (the repository API does not say who; '
                      "the owner's security log does: action:workflows.disable_workflow)", out)
        self.assertIn('fork-follow.yml: was disabled_inactivity: turned back on (re-enable number 1 since the state '
                      'began); GitHub switched it off itself, after 60 days without activity', out)
        self.assertIn('GitHub says a person or a token',
                      self.status()['targets'][f'{REPO} fork-tests.yml']['message'])

    def test_only_the_named_workflows_are_touched(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active',
                                                'nightly': 'disabled_manually', 'old': 'disabled_inactivity'})}
        self.assertEqual(self.keep_on()[0], 0)
        self.assertEqual(self.enables(), [])

    def test_inactivity_is_turned_back_on_too_but_no_other_state(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_inactivity', 'fork-follow': 'disabled_fork'})}
        code, out = self.keep_on()
        self.assertEqual(code, 1)
        self.assertEqual(self.enables(), [1])
        self.assertIn('state disabled_fork: keep-on turns on only', out)
        self.assertEqual(len(self.alerts), 2)                   # the re-enable, and the one it cannot turn on

    def test_it_never_switches_a_workflow_off(self):
        # neither GitHub client has a call that could: no method, no path, no gh subcommand for it
        for cls in (github.TokenApi, github.GhAsApi):
            self.assertFalse([m for m in dir(cls) if 'disable' in m.lower()], cls)
        for name in ('github.py', 'keepon.py', 'heads.py', 'kick.py'):
            with open(os.path.join(LIB, 'schedulekick', name)) as f:
                code = f.read()
            self.assertIsNone(re.search(r"/disable\b|'disable'|workflow\s+disable", code), name)

    def test_a_github_block_reads_as_actions_off_and_alerts_once(self):
        # 12-12: every workflow active, the setting on, yet each dispatch refused. A probe every 15 minutes (a dispatch
        # on a branch that does not exist: no run) tells it; one message; GitHub's usual answer ends it
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        probes = lambda: [c for c in self.api.dispatches() if c[3] == keepon.PROBE_REF]      # noqa: E731
        code, out = self.keep_on()
        self.assertEqual(code, 0)
        self.assertEqual(len(probes()), 1)
        self.assertEqual(self.api.probed, [(REPO, 'fork-follow.yml', keepon.PROBE_REF)])
        self.assertIn(f'{REPO} fork-follow.yml', out)
        self.assertIn(f'No ref found for: {keepon.PROBE_REF}', out)
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.status()['targets'][f'{REPO}#actions']['result'], 'on')
        self.api.blocked = True
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=15))[0], 0)    # no probe due yet
        for seconds in range(15 * 60, 31 * 60, 15):
            code, out = self.keep_on(NOW + datetime.timedelta(seconds=seconds))
            self.assertEqual(code, 1, out)
        self.assertEqual(len(probes()), 3)                                  # at 0, 15 and 30 minutes
        self.assertIn('Actions off (blocked by GitHub)', self.status()['targets'][f'{REPO}#actions']['message'])
        self.assertEqual(len(self.alerts), 1)
        self.assertIn('Actions off (blocked by GitHub)', self.alerts[0])
        self.assertEqual(self.enables(), [])
        self.api.blocked = False
        code, out = self.keep_on(NOW + datetime.timedelta(minutes=45))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.status()['targets'][f'{REPO}#actions']['result'], 'on')
        self.assertEqual(len(self.alerts), 1)

    def test_only_githubs_no_ref_answer_ends_a_block_and_a_failed_list_keeps_its_status(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        actions = lambda: self.status()['targets'][f'{REPO}#actions']     # noqa: E731
        self.api.blocked = True
        self.assertEqual(self.keep_on()[0], 1)
        self.api.blocked = False
        unknown = [github.ApiError('POST ...: HTTP 404 Not Found', status=404),
                   github.ApiError('POST ...: HTTP 422 Something else', status=422),
                   github.ApiError('POST ...: HTTP 502 Bad Gateway', status=502)]
        for n, e in enumerate(unknown, 1):
            self.api.probe_answer = e
            code, out = self.keep_on(NOW + datetime.timedelta(minutes=15 * n))
            self.assertEqual((code, actions()['result']), (1, 'error'), out)  # the last result (the block) holds
            self.assertIn('got no answer it knows', ' '.join(self.status()['warnings']))
        self.api.fail['workflows'] = github.ApiError('GET ...: HTTP 404 Not Found', status=404)
        probes = len(self.api.dispatches())
        self.keep_on(NOW + datetime.timedelta(minutes=60))
        self.assertEqual(len(self.api.dispatches()), probes)               # no list, no probe
        self.assertIn('Actions off (blocked by GitHub)', actions()['message'])
        del self.api.fail['workflows']
        self.api.probe_answer = None                                        # GitHub's "No ref found for: ..."
        code, out = self.keep_on(NOW + datetime.timedelta(minutes=75))
        self.assertEqual((code, actions()['result']), (0, 'on'), out)
        self.assertEqual(len([a for a in self.alerts if 'blocked by GitHub' in a]), 1)     # the list fault has its own

    def test_a_probe_branch_that_exists_stops_the_probe_with_one_alert(self):
        # GitHub took the probe: a branch of that name exists and got a real run. No dispatch on it again (no run every
        # 15 minutes); a read every 15 minutes asks whether it is gone, then the probe starts again
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        self.api.branches.add((REPO, keepon.PROBE_REF))
        probes = lambda: [c for c in self.api.dispatches() if c[3] == keepon.PROBE_REF]      # noqa: E731
        for minutes in (0, 15, 30, 45):
            code, out = self.keep_on(NOW + datetime.timedelta(minutes=minutes))
            self.assertEqual(code, 1, out)
        self.assertEqual(len(probes()), 1)
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'branch']), 3)
        self.assertEqual(len(self.alerts), 1)
        self.assertIn(f'Delete the branch {keepon.PROBE_REF}', self.alerts[0])
        self.api.branches.clear()
        self.keep_on(NOW + datetime.timedelta(minutes=60))                  # the read finds it gone
        code, out = self.keep_on(NOW + datetime.timedelta(minutes=75))      # the probe again: GitHub's usual answer
        self.assertEqual(code, 0, out)
        self.assertEqual(len(probes()), 2)
        self.assertEqual(self.status()['targets'][f'{REPO}#actions']['result'], 'on')
        self.assertEqual(len(self.alerts), 1)

    def test_one_list_call_per_entry_a_pass_and_nothing_when_all_are_on(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        for n in range(2):
            self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=15 * n))[0], 0)
        self.assertEqual([c[0] for c in self.list_calls()], ['workflows'] * 2)
        self.assertEqual([c[2] is None for c in self.list_calls()], [True, False])    # the second asks with the ETag
        self.assertEqual(self.status()['targets'][f'{REPO} fork-tests.yml']['result'], 'on')    # the 304's rows

    def test_an_unchanged_list_waits_longer_and_any_change_calls_every_pass_again(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}

        def passes(start, end):
            """A pass every 15 s; the seconds (from NOW) of the ones that made a list call."""
            called = []
            for t in range(start, end, 15):
                before = len(self.api.calls)
                code, out = self.keep_on(NOW + datetime.timedelta(seconds=t))
                self.assertEqual(code, 0, out)
                self.assertEqual(self.status()['targets'][f'{REPO} fork-follow.yml']['result'], 'on')
                if any(c[0] == 'workflows' for c in self.api.calls[before:]):
                    called.append(t)
            return called
        # first call, then 304s: waits of 30 s, then 60 s (maxBackoffSeconds' default) at most
        self.assertEqual(passes(0, 180), [0, 15, 45, 105, 165])
        self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'
        # seen at the next due call (225), turned on; the changed list (240) and the first 304 (255) call each pass
        self.assertEqual(passes(180, 300), [225, 240, 255, 285])
        self.assertEqual(self.enables(), [1])
        self.api.fail['workflows'] = github.ApiError('HTTP 502')     # an error: a call every pass until it is gone
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=345))[0], 1)
        del self.api.fail['workflows']
        self.assertEqual(passes(360, 420), [360, 390])
        self.cfg.keep_on[0].workflows = ['fork-follow.yml']          # a config change: called at once, waits anew
        self.assertEqual(passes(420, 435), [420])
        self.cfg.auth = ('tokenFile', '/y')                          # another login: called at once too
        self.assertEqual(passes(435, 450), [435])
        self.cfg.keep_on[0].max_backoff = 0                          # 0: a call every pass
        self.assertEqual(passes(450, 495), [450, 465, 480])

    def test_a_call_without_the_etag_at_least_every_ten_minutes(self):
        # should GitHub's ETag ever not change with a workflow's state, a 304 must not hide a switch-off for good
        self.api.etag_ignores_state = True
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        self.assertEqual(self.keep_on()[0], 0)
        self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'
        for t in range(15, 675, 15):     # 304s (the same ETag) until the last full answer is 10 minutes old
            self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=t))[0], 0)
            if t < 600:
                self.assertEqual(self.enables(), [], t)
        self.assertEqual(self.enables(), [1])       # once: the call after an enable is a full one too
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'workflows' and c[2] is None]), 3)

    def test_runs_again_after_a_stop_half_way_finds_it_on(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        real = kick.write_json

        def stop(path, data):
            raise KeyboardInterrupt('stopped before the state was written')
        with self.assertRaises(KeyboardInterrupt):
            keepon.run(self.cfg, self.folder, self.api, NOW, io.StringIO(), io.StringIO(), stop, kick.waiting_until,
                       kick.pause, kick.epoch, kick.MIN_REMAINING, send=self.send)
        self.assertEqual(real.__name__, 'write_json')
        code, out = self.keep_on(NOW + datetime.timedelta(seconds=15))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.enables(), [1])                   # on already: not called again

    def test_two_passes_at_once_the_second_does_nothing(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        with open(os.path.join(self.folder, 'keep-on.lock'), 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, out = self.keep_on()
        self.assertEqual((code, self.api.calls), (0, []))
        self.assertIn('another pass is running', out)

    def test_a_broken_state_file_reads_as_empty(self):
        with open(os.path.join(self.folder, 'keep-on.json'), 'w') as f:
            f.write('{not json')
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        code, out = self.keep_on()
        self.assertEqual(code, 0, out)
        self.assertIn('starting from empty state', out)
        self.assertEqual(self.enables(), [1])
        # a broken or older `lists` record (or none, as before ETags) is no record: a full call without an ETag
        for record in ({'etag': 'W/"1"\r\nX-Injected: 1', 'rows': [], 'shape': '', 'wait': 60, 'next': None,
                        'status': {}, 'warnings': []}, {'etag': 'W/"1"', 'rows': [{'id': 1}]}, 'old'):
            with open(os.path.join(self.folder, 'keep-on.json'), 'w') as f:
                json.dump({'version': 1, 'targets': {}, 'lists': {REPO: record}}, f)
            self.assertEqual(self.keep_on()[0], 0)
            self.assertEqual(self.list_calls()[-1], ('workflows', REPO, None))
        # a record whose cached status names another repository's target is no record: no stray status row
        stray = {'other-owner/x fork-tests.yml': {'result': 'on', 'message': 'on'}}
        record = {'etag': 'W/"1"', 'rows': [], 'wait': 60, 'next': github.iso(NOW + datetime.timedelta(seconds=30)),
                  'fullAt': github.iso(NOW), 'status': stray, 'warnings': [],
                  'shape': keepon._shape(self.cfg.keep_on[0], self.cfg.auth_for(REPO)[:2])}
        with open(os.path.join(self.folder, 'keep-on.json'), 'w') as f:
            json.dump({'version': 1, 'targets': {}, 'lists': {REPO: record}}, f)
        self.assertEqual(self.keep_on()[0], 0)
        self.assertEqual(self.list_calls()[-1], ('workflows', REPO, None))
        self.assertNotIn('other-owner/x fork-tests.yml', self.status()['targets'])

    def test_a_missing_target_is_an_error_with_one_alert_an_hour(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active'})}
        self.assertEqual(self.keep_on()[0], 1)
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=30))[0], 1)
        self.assertEqual(len(self.alerts), 1)
        self.assertIn('fork-follow.yml: keep-on cannot keep it on: no such workflow', self.alerts[0])
        self.keep_on(NOW + datetime.timedelta(minutes=61))
        self.assertEqual(len(self.alerts), 2)

    def test_a_failed_turn_on_is_an_error_and_an_alert(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        self.api.fail['enable'] = github.ApiError('PUT ...: HTTP 403 Resource not accessible', status=403)
        code, out = self.keep_on()
        self.assertEqual(code, 1)
        self.assertIn('turning it back on failed', self.alerts[0])
        self.assertFalse(self.status()['ok'])

    def test_a_list_error_is_an_error_and_a_rate_limit_pauses(self):
        self.api.fail['workflows'] = github.ApiError('rate limited', rate_limited=True, retry_after=120)
        self.assertEqual(self.keep_on()[0], 0)                  # a pause, not an error
        self.assertEqual(self.events, ['api-budget'])
        del self.api.fail['workflows']
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        self.keep_on(NOW + datetime.timedelta(seconds=15))
        self.assertEqual(self.status()['targets'][f'{REPO} fork-tests.yml']['result'], 'paused')
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'workflows']), 1)
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=3))[0], 0)    # the pause is over

    def test_a_passing_list_fault_fails_at_the_third_pass_with_one_within_ten_minutes(self):
        # no answer (a name not resolved while updates restart the resolver) or GitHub's 5xx: printed every pass, an
        # error (exit 1, alert) at SHAKY_PASSES passes with one within SHAKY_WINDOW. A good pass between them does not
        # set the count back: a list that fails on every other pass is an error at its third fault
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        dns = github.ApiError('GET ...: URLError: [Errno -3] Temporary failure in name resolution', transient=True)
        when = [NOW + datetime.timedelta(seconds=30 * n) for n in range(5)]    # a good list waits 30 s for the next
        codes = []
        for n, t in enumerate(when):
            if n % 2:
                self.api.fail.pop('workflows', None)
            else:
                self.api.fail['workflows'] = dns if n < 4 else github.ApiError('HTTP 503', status=503)
            code, out = self.keep_on(t)
            codes.append(code)
            if n == 0:
                self.assertIn('passing fault, pass 1 of 3 with one within 10 min', out)
                self.assertTrue(self.status()['ok'])
        self.assertEqual(codes, [0, 0, 0, 0, 1])
        self.assertEqual(len(self.alerts), 2)                   # one a workflow, as for any error
        self.assertTrue(all('(3 passes with one within 10 min)' in a for a in self.alerts))
        self.assertFalse(self.status()['ok'])
        # faults further apart than the window never add up; old or broken state counts from none
        del self.api.fail['workflows']
        later = when[-1] + keepon.SHAKY_WINDOW + datetime.timedelta(minutes=1)
        self.assertEqual(self.keep_on(later)[0], 0)
        with open(os.path.join(self.folder, 'keep-on.json')) as f:
            state = json.load(f)
        self.assertNotIn('shakyAt', state)
        state.update(shakyAt='x', shakyPasses=7)
        kick.write_json(os.path.join(self.folder, 'keep-on.json'), state)
        self.api.fail['workflows'] = dns
        code, out = self.keep_on(later + datetime.timedelta(seconds=30))
        self.assertEqual(code, 0)
        self.assertIn('pass 1 of 3', out)
        self.api.fail['workflows'] = github.ApiError('HTTP 401 Bad credentials', status=401)
        self.assertEqual(self.keep_on(later + datetime.timedelta(seconds=45))[0], 1)     # a refusal: at once

    def test_a_pass_sets_one_deadline_for_all_its_github_calls(self):
        seen = []
        self.api.deadline = seen.append
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        self.assertEqual(self.keep_on()[0], 0)
        self.assertEqual(seen, [keepon.PASS_SECONDS])
        self.assertLessEqual(keepon.PASS_SECONDS, 60)           # the unit's TimeoutStartSec is 2 min

    def test_a_rate_limit_on_turning_on_pauses_and_stops_the_pass(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'disabled_manually'})}
        self.api.fail['enable'] = github.ApiError('HTTP 403 rate limit', rate_limited=True, retry_after=300, status=403)
        self.assertEqual(self.keep_on()[0], 0)                  # a pause, not an error: exit 0
        self.assertEqual(len(self.enables()), 1)                # no second call after the limit
        path = os.path.join(self.folder, 'keep-on.json')
        with open(path) as f:
            self.assertIn('pauseUntil', json.load(f))
        self.assertEqual([t['result'] for k, t in self.status()['targets'].items() if k.endswith('.yml')],
                         ['paused', 'paused'])
        self.assertEqual(self.events, ['api-budget'])           # one budget message, no target alert
        self.assertIn('used up until 2026-', self.alerts[0])
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=15))[0], 0)
        self.assertEqual([c[0] for c in self.api.calls], ['workflows', 'enable'])   # paused: no call, no message
        self.assertEqual(self.events, ['api-budget'])
        del self.api.fail['enable']
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=301))[0], 0)  # over: both turned back on
        self.assertEqual(len(self.enables()), 3)
        # state an older version wrote at its refusal: a hard pause and a target error. Paused: no call, no alert;
        # the next good pass clears the error without a message about it
        with open(path) as f:
            state = json.load(f)
        until = NOW + datetime.timedelta(minutes=10)
        state.update(pauseUntil=github.iso(until), pauseHard=True)
        state['targets'][f'{REPO} fork-tests.yml'].update(
            error='was disabled_manually, and turning it back on failed: HTTP 403 rate limit',
            alertedAt=github.iso(NOW), alertedAtWhat='was disabled_manually, and turning it back on failed')
        kick.write_json(path, state)
        self.api.calls.clear()
        self.alerts.clear()
        self.assertEqual(self.keep_on(until - datetime.timedelta(minutes=1))[0], 0)
        self.assertEqual((self.api.calls, self.alerts), ([], []))
        self.assertEqual(self.keep_on(until + datetime.timedelta(seconds=1))[0], 0)
        with open(path) as f:
            self.assertNotIn('error', json.load(f)['targets'][f'{REPO} fork-tests.yml'])
        self.assertEqual(self.alerts, [])
        self.assertTrue(self.status()['ok'])

    def test_a_low_budget_never_shortens_a_rate_limit_pause(self):
        # retry-after 600 s, then the same answer's low budget with a reset in 60 s: the pause stays 600 s
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        self.api.fail['enable'] = github.ApiError('HTTP 403 rate limit', rate_limited=True, retry_after=600, status=403)
        self.api.remaining, self.api.reset = 50, (NOW + datetime.timedelta(seconds=60)).timestamp()
        self.keep_on()
        with open(os.path.join(self.folder, 'keep-on.json')) as f:
            self.assertEqual(json.load(f)['pauseUntil'], github.iso(NOW + datetime.timedelta(seconds=600)))
        state = {'pauseUntil': github.iso(NOW + datetime.timedelta(seconds=600))}
        kick.pause(state, NOW, NOW + datetime.timedelta(seconds=60))    # nor does the pause itself, whoever asks
        self.assertEqual(state['pauseUntil'], github.iso(NOW + datetime.timedelta(seconds=600)))

    def test_a_hard_pause_that_ends_on_a_low_budget_is_not_hard_again(self):
        # retry-after 60 s with a reset in 30 min: the pause is 60 s; the low-budget one after it goes on calling
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        self.api.fail['enable'] = github.ApiError('HTTP 403 rate limit', rate_limited=True, retry_after=60, status=403)
        self.api.remaining, self.api.reset = 50, (NOW + datetime.timedelta(minutes=30)).timestamp()
        self.keep_on()
        with open(os.path.join(self.folder, 'keep-on.json')) as f:
            self.assertEqual(json.load(f)['pauseUntil'], github.iso(NOW + datetime.timedelta(seconds=60)))
        del self.api.fail['enable']
        self.keep_on(NOW + datetime.timedelta(seconds=90))      # over: turned on, and a low-budget pause begins
        self.assertEqual(len(self.enables()), 2)
        self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'
        self.keep_on(NOW + datetime.timedelta(seconds=180))     # in that pause: still calls and turns it on
        self.assertEqual(len(self.enables()), 3)

    def test_a_refused_config_leaves_no_old_ok_status(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active', 'fork-follow': 'active'})}
        self.assertEqual(self.keep_on()[0], 0)
        path = os.path.join(self.tmp, 'config.json')
        with open(path, 'w') as f:
            f.write('{broken')
        self.assertEqual(kick.main(['keep-on', '--config', path, '--state-dir', self.folder], out=io.StringIO(),
                                   err=io.StringIO()), 2)
        self.assertEqual(kick.main(['status', '--keep-on', '--state-dir', self.folder], out=io.StringIO(),
                                   err=io.StringIO()), 1)

    def test_the_alert_channel_without_a_section_is_journal_only_and_never_raises(self):
        self.assertEqual(keepon.channel_alert('x', read_channel=lambda: (None, {})),
                         (False, 'no alert channel in the machine file (journal only)'))
        got = []

        def run(argv, **kw):
            got.append((argv, kw['input'], kw['env']))
            return type('R', (), {'returncode': 0})()
        section = {'command': ['/usr/bin/notify', '--topic', 'm'], 'timeoutSeconds': 30}
        self.assertEqual(keepon.channel_alert('text', read_channel=lambda: (section, {'K': 'v'}), run=run),
                         (True, ''))
        self.assertEqual(got, [(['/usr/bin/notify', '--topic', 'm'], 'text', {'K': 'v'})])

        def boom():
            raise OSError('machine file unreadable')
        self.assertFalse(keepon.channel_alert('x', read_channel=boom)[0])

    def test_the_command_line_runs_keep_on_from_the_config(self):
        token = os.path.join(self.tmp, 'token')
        with open(token, 'w') as f:
            f.write('t0ken\n')
        os.chmod(token, 0o600)
        path = os.path.join(self.tmp, 'config.json')
        with open(path, 'w') as f:
            json.dump({'version': 1, 'auth': {'tokenFile': token},
                       'keepOn': [{'repo': REPO, 'workflows': ['fork-tests.yml']}]}, f)
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually'})}
        out, err = io.StringIO(), io.StringIO()
        code = kick.main(['keep-on', '--config', path, '--state-dir', self.folder], api_factory=lambda c: self.api,
                         out=out, err=err)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(self.enables(), [1])
        self.assertEqual(kick.main(['status', '--keep-on', '--state-dir', self.folder], out=io.StringIO(),
                                   err=io.StringIO()), 0)
        with open(path, 'w') as f:
            json.dump({'version': 1, 'auth': {'tokenFile': token},
                       'heads': [{'repo': REPO, 'workflow': 'fork-tests.yml'}]}, f)
        out = io.StringIO()
        self.assertEqual(kick.main(['keep-on', '--config', path, '--state-dir', self.folder],
                                   api_factory=lambda c: self.api, out=out, err=io.StringIO()), 0)
        self.assertIn('no keepOn', out.getvalue())


class Every(unittest.TestCase):
    """`"every": true`: every workflow of the repository is kept on except the ones `off` names with a reason. The
    first pass only reports (`held`), a pass turns on at most maxPerPass, and the owner is told of each first
    re-enable even when a send fails or the pass stops half-way."""

    OFF = {'ci.yml': "upstream's CI; the fork runs fork-tests", 'release.yml': "upstream's release"}

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='schedule-kick-every-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = kick.state_folder(os.path.join(self.tmp, 'state'))
        self.api = FakeApi(NOW)
        self.alerts, self.events = [], []
        self.sent = True
        self.cfg = kick.Config('cfg.json', ('tokenFile', '/x'), [], [],
                               [kick.KeepOnEntry(REPO, [], True, self.OFF)])

    def send(self, text, event='workflow-off'):
        self.alerts.append(text)
        self.events.append(event)
        return (True, '') if self.sent else (False, 'alert command exit 1')

    def keep_on(self, now=NOW):
        out, err = io.StringIO(), io.StringIO()
        code = keepon.run(self.cfg, self.folder, self.api, now, out, err, kick.write_json, kick.waiting_until,
                          kick.pause, kick.epoch, kick.MIN_REMAINING, send=self.send)
        return code, out.getvalue() + err.getvalue()

    def started(self, **states):
        """The entry's first pass, with these workflows (all on: nothing held), then they keep their states."""
        self.api.workflow_rows = {REPO: rows(**{n: 'active' for n in states})}
        self.assertEqual(self.keep_on(NOW - datetime.timedelta(minutes=5))[0], 0)
        self.assertEqual((self.enables(), self.alerts), ([], []))
        for row, state in zip(self.api.workflow_rows[REPO], states.values()):
            row['state'] = state

    def accept(self, repo=REPO):
        out = io.StringIO()
        code = keepon.accept(self.cfg, self.folder, repo, NOW, out, out, kick.write_json)
        return code, out.getvalue()

    def status(self):
        with open(os.path.join(self.folder, 'keep-on-status.json')) as f:
            return json.load(f)['targets']

    def warnings(self):
        with open(os.path.join(self.folder, 'keep-on-status.json')) as f:
            return json.load(f)['warnings']

    def enables(self):
        return [c[2] for c in self.api.calls if c[0] == 'enable']

    def test_every_workflow_is_kept_on_but_the_ones_meant_to_be_off(self):
        self.started(**{'fork-tests': 'disabled_manually', 'nightly': 'disabled_inactivity', 'ci': 'disabled_manually',
                        'release': 'active', 'old': 'deleted', 'fork-follow': 'active'})
        code, out = self.keep_on()
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(self.enables()), [1, 2])        # ci stays off, release is never switched off
        st = self.status()
        self.assertEqual(st[f'{REPO} ci.yml'], {'result': 'off', 'message': 'disabled_manually, as meant: '
                                                 "upstream's CI; the fork runs fork-tests"})
        self.assertIn('listed as off but active', st[f'{REPO} release.yml']['message'])
        self.assertEqual(st[f'{REPO} fork-follow.yml']['result'], 'on')
        self.assertNotIn(f'{REPO} old.yml', st)                 # a deleted workflow is not kept on
        self.assertIn(f'ALERT {REPO} nightly.yml: was disabled_inactivity: turned back on', out)

    def test_the_first_pass_only_reports_what_it_would_turn_on(self):
        # this fork today: 29 workflows off by hand and an `off` list that misses them. Nothing may come on.
        names = {f'up{n:02}': 'disabled_manually' for n in range(29)}
        self.api.workflow_rows = {REPO: rows(**names, ci='disabled_manually', **{'fork-tests': 'active'})}
        code, out = self.keep_on()
        self.assertEqual((code, self.enables()), (0, []), out)
        self.assertEqual(len(self.alerts), 1)
        self.assertIn('found 29 workflows off at its first "every" pass and turned none on: up00.yml, up01.yml',
                      self.alerts[0])
        self.assertIn(f'schedule-kick keep-on --accept {REPO}', self.alerts[0])
        st = self.status()
        self.assertEqual(st[f'{REPO} up07.yml']['result'], 'held')
        self.assertEqual(st[f'{REPO} ci.yml']['result'], 'off')
        self.assertIn(f'{REPO}: 29 held since the first pass', ' '.join(self.warnings()))
        # later passes: still held, no second message; one that goes off since the first pass is turned on
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=15))[0], 0)
        self.api.workflow_rows[REPO][-1]['state'] = 'disabled_manually'
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=45))[0], 0)  # held is quiet: 30 s wait
        self.assertEqual(self.enables(), [31])
        self.assertEqual(self.status()[f'{REPO} up07.yml']['result'], 'held')
        self.assertEqual(len(self.alerts), 2)                   # the held list once, the new re-enable once

    def test_a_failed_held_list_message_is_tried_again_once_an_hour(self):
        self.api.workflow_rows = {REPO: rows(a='disabled_manually')}
        self.sent = False
        outs = [self.keep_on(NOW + datetime.timedelta(seconds=15 * n))[1] for n in range(4)]
        self.assertEqual(len(self.alerts), 1)                   # not every 15 s: once an hour at most
        self.assertIn('alert command exit 1 (tried again in an hour)', outs[0])
        self.assertNotIn('alert command exit 1', ''.join(outs[1:]))
        self.sent = True
        self.keep_on(NOW + datetime.timedelta(minutes=61))
        self.keep_on(NOW + datetime.timedelta(minutes=62))
        self.assertEqual(len(self.alerts), 2)                   # failed, then sent an hour on, then nothing more
        self.assertEqual(self.alerts[0], self.alerts[1])
        self.assertEqual(self.enables(), [])

    def test_a_held_workflow_goes_by_off_or_by_the_owners_accept(self):
        self.api.workflow_rows = {REPO: rows(a='disabled_manually', b='disabled_manually', c='disabled_inactivity')}
        self.assertEqual(self.accept()[0], 1)                   # no first pass yet: nothing to accept
        self.keep_on()
        self.cfg.keep_on[0].off['a.yml'] = 'meant to be off'    # the owner lists one in `off`
        self.keep_on(NOW + datetime.timedelta(seconds=15))
        self.assertEqual(self.status()[f'{REPO} a.yml']['result'], 'off')
        self.assertEqual(self.enables(), [])
        code, out = self.accept()
        self.assertEqual(code, 0, out)
        self.assertIn('held until now: b.yml, c.yml', out)
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=30))[0], 0)
        self.assertEqual(sorted(self.enables()), [2, 3])
        self.assertEqual(self.accept('example-owner/other'), (1, f'schedule-kick keep-on: example-owner/other has no '
                                                                 '"every" entry in cfg.json: nothing to accept\n'))

    def test_accepting_more_than_max_per_pass_says_what_works(self):
        # maxPerPass is at most 20: "raise maxPerPass" cannot release 29 held workflows
        self.api.workflow_rows = {REPO: rows(**{f'up{n:02}': 'disabled_manually' for n in range(29)})}
        self.cfg.keep_on[0].per_pass = 20
        self.keep_on()
        code, out = self.accept()
        self.assertEqual(code, 0, out)
        self.assertIn('that is 29, more than maxPerPass 20: it turns on the first 20 in name order and alerts; the '
                      'rest wait 10 minutes', out)
        self.assertNotIn('raise maxPerPass', out)

    def off_again(self, *names):
        for row in self.api.workflow_rows[REPO]:
            if not names or row['path'].rpartition('/')[2] in names:
                row['state'] = 'disabled_manually'

    def cap_alerts(self):
        return [a for a in self.alerts if 'maxPerPass' in a]

    def refuse(self, *ids):
        """GitHub refuses to turn these on (422), for good."""
        enable = self.api.enable

        def refusing(repo, workflow_id):
            if workflow_id in ids:
                self.api.calls.append(('enable', repo, workflow_id))
                raise github.ApiError('HTTP 422: the workflow file is broken', status=422)
            enable(repo, workflow_id)
        self.api.enable = refusing

    def test_more_than_max_per_pass_turns_on_the_first_ones_and_alerts_the_rest(self):
        # in name order, so a real mass switch-off recovers step by step without a person
        self.started(e='disabled_manually', d='disabled_inactivity', c='disabled_manually', b='disabled_manually',
                     a='disabled_manually')
        code, out = self.keep_on()
        self.assertEqual((code, sorted(self.enables())), (1, [3, 4, 5]), out)
        self.assertEqual(len(self.cap_alerts()), 1, self.alerts)
        self.assertIn('more workflows to turn back on than maxPerPass 3 allows in a pass: turned on a.yml, b.yml, '
                      'c.yml; d.yml, e.yml wait', self.alerts[0])
        self.assertEqual((self.status()[f'{REPO} a.yml']['result'], self.status()[f'{REPO} e.yml']['result']),
                         ('re-enabled', 'held'))
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=10))[0], 0)
        self.assertEqual(sorted(self.enables()), [1, 2, 3, 4, 5])

    def test_the_rest_wait_ten_minutes_so_the_owner_can_put_one_in_off(self):
        self.started(**{n: 'disabled_manually' for n in 'abcdefgh'})
        self.keep_on()
        self.assertIn('wait 10 minutes', self.cap_alerts()[0])
        for seconds in (15, 300, 585):
            code, out = self.keep_on(NOW + datetime.timedelta(seconds=seconds))
            self.assertEqual((code, self.enables()), (1, [1, 2, 3]), out)
            self.assertEqual(self.status()[f'{REPO} d.yml']['result'], 'held')
        self.off_again('a.yml')                                 # not one of the waiting: on at once, as ever
        self.keep_on(NOW + datetime.timedelta(seconds=590))
        self.assertEqual(self.enables(), [1, 2, 3, 1])
        self.cfg.keep_on[0].off['d.yml'] = 'meant to be off'
        # the window is over: the rest go on, maxPerPass a pass, with no further wait
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=600))[0], 1)
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=615))[0], 0)
        self.assertEqual(self.enables(), [1, 2, 3, 1, 5, 6, 7, 8])
        self.assertEqual(self.status()[f'{REPO} d.yml']['result'], 'off')

    def test_the_cap_alert_goes_out_at_most_once_an_hour(self):
        self.started(**{f'w{n:02}': 'disabled_manually' for n in range(12)})
        for sent in (True, False):                              # also when the alert channel fails
            with self.subTest(sent=sent):
                self.sent, before = sent, len(self.cap_alerts())
                start = NOW + datetime.timedelta(hours=0 if sent else 3)
                for minutes in (0, 20, 40):                     # everything switched off again every 20 minutes
                    self.off_again()
                    for seconds in (0, 15, 30, 600, 615, 630, 645):
                        self.keep_on(start + datetime.timedelta(minutes=minutes, seconds=seconds))
                    self.assertEqual({r['state'] for r in self.api.workflow_rows[REPO]}, {'active'})
                    self.assertEqual(len(self.cap_alerts()) - before, 1, f'{minutes} min')
                self.off_again()
                self.keep_on(start + datetime.timedelta(minutes=61))
                self.assertEqual(len(self.cap_alerts()) - before, 2)
                for seconds in (600, 615, 630, 645):
                    self.keep_on(start + datetime.timedelta(minutes=61, seconds=seconds))

    def test_workflows_that_refuse_to_turn_on_never_keep_the_others_off(self):
        self.started(**{n: 'disabled_manually' for n in 'abcdef'})
        self.refuse(1, 2, 3, 4)
        self.assertEqual(self.keep_on()[0], 1)
        self.assertEqual(self.enables(), [1, 2, 3])
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=10))[0], 1)
        self.assertEqual(self.enables(), [1, 2, 3, 4, 5, 6])    # the ones not tried yet come first
        code, out = self.keep_on(NOW + datetime.timedelta(minutes=10, seconds=15))
        self.assertEqual((code, self.enables()[6:]), (1, [1, 2, 3]), out)
        self.keep_on(NOW + datetime.timedelta(minutes=10, seconds=30))
        self.assertEqual(self.enables()[9:], [1, 2, 4])         # 4 too: its last try is the oldest
        st = self.status()
        self.assertEqual({n: st[f'{REPO} {n}.yml']['result'] for n in 'abcdef'},
                         {'a': 'error', 'b': 'error', 'c': 'error', 'd': 'error', 'e': 'on', 'f': 'on'})

    def test_the_cap_alert_says_what_really_happened(self):
        self.started(**{n: 'disabled_manually' for n in 'abcde'})
        self.refuse(2)
        self.keep_on()
        self.assertIn('turned on a.yml, c.yml; could not turn on b.yml; d.yml, e.yml wait', self.cap_alerts()[0])

    def test_the_cap_alert_names_no_workflow_as_turned_on_after_a_rate_limit(self):
        self.started(**{n: 'disabled_manually' for n in 'abcde'})
        self.api.fail['enable'] = github.ApiError('HTTP 429', retry_after=600, rate_limited=True)
        self.assertEqual(self.keep_on()[0], 1)
        self.assertEqual(self.enables(), [1])
        self.assertIn('allows in a pass: not turned on yet a.yml, b.yml, c.yml (GitHub API budget used up); '
                      'd.yml, e.yml wait', self.cap_alerts()[0])

    def test_a_mass_switch_off_goes_on_after_a_stop_or_from_older_or_broken_state(self):
        path, enable = os.path.join(self.folder, 'keep-on.json'), self.api.enable
        self.started(**{n: 'disabled_manually' for n in 'abcde'})
        with open(path) as f:
            state = json.load(f)
        # what an earlier version left: its own alert just now, no waiting list; and a broken waiting list
        for wait in (None, 'x', {'d.yml': 5, 'e.yml': None}):
            with self.subTest(wait=wait):
                self.off_again()
                self.api.calls.clear()
                self.alerts.clear()
                state['targets'][f'{REPO} *'].update(capAlertedAt=github.iso(NOW), capWait=wait, capAlertedAtWhat=(
                    '5 workflows to turn back on in one pass, more than maxPerPass 3'))
                kick.write_json(path, state)

                def enable_then_stop(repo, workflow_id):
                    enable(repo, workflow_id)
                    raise KeyboardInterrupt('stopped after the first enable')
                self.api.enable = enable_then_stop
                with self.assertRaises(KeyboardInterrupt):
                    self.keep_on()
                self.api.enable = enable
                self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=15))[0], 1)
                self.assertEqual(self.enables(), [1, 2, 3])     # the rest still wait
                self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=10))[0], 0)
                self.assertEqual(self.enables(), [1, 2, 3, 4, 5])
                self.assertEqual(self.cap_alerts(), [])         # the hour of the earlier alert still counts

    def test_the_owner_hears_of_every_re_enable_at_most_once_an_hour(self):
        self.started(**{'fork-tests': 'disabled_manually', 'ci': 'disabled_manually'})
        self.assertEqual(self.keep_on()[0], 0)
        self.assertEqual(len(self.alerts), 1)
        self.assertIn(f'{REPO} fork-tests.yml: keep-on turned it back on', self.alerts[0])
        self.assertIn('add it to "off" with the reason', self.alerts[0])
        self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'      # switched off again
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=15))[0], 0)
        self.assertEqual((len(self.enables()), len(self.alerts)), (2, 1))
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=61))[0], 0)
        self.assertEqual((len(self.enables()), len(self.alerts)), (2, 2))

    def test_a_failed_send_is_tried_again_once_an_hour(self):
        self.started(**{'fork-tests': 'disabled_manually', 'nightly': 'disabled_manually'})
        self.sent = False
        outs = [self.keep_on()[1]]
        self.assertEqual((sorted(self.enables()), len(self.alerts)), ([1, 2], 1), outs)
        outs += [self.keep_on(NOW + datetime.timedelta(seconds=15 * n))[1] for n in range(1, 4)]
        self.assertEqual(self.status()[f'{REPO} nightly.yml']['result'], 'on')
        # one failed send a pass (the rest wait for the next pass), and each one at most once an hour
        self.assertEqual(len(self.alerts), 2, outs)
        self.assertIn('alert command exit 1 (tried again in an hour)', outs[0])
        self.assertNotIn('alert command exit 1', ''.join(outs[2:]))
        self.sent = True
        self.keep_on(NOW + datetime.timedelta(minutes=61))      # on now, but the owner has not heard yet
        self.assertEqual(len(self.alerts), 4)
        self.assertIn('fork-tests.yml: keep-on turned it back on. It was disabled_manually', self.alerts[2])
        self.assertIn('nightly.yml: keep-on turned it back on. It was disabled_manually', self.alerts[3])
        self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'      # told again only after its hour
        self.keep_on(NOW + datetime.timedelta(minutes=62))
        self.assertEqual((len(self.enables()), len(self.alerts)), (3, 4))

    def test_a_hanging_alert_command_never_holds_up_the_enables(self):
        # systemd stops a pass whose alert command hangs: every enable is done and on disk before the first send
        self.started(**{'fork-tests': 'disabled_manually', 'nightly': 'disabled_manually', 'gone': 'active'})
        self.cfg.keep_on.append(kick.KeepOnEntry('example-owner/other', ['x.yml']))
        self.api.workflow_rows['example-owner/other'] = rows(**{'x': 'disabled_manually'})

        def hang(text, event):
            self.alerts.append(text)
            raise KeyboardInterrupt('the alert command hangs; systemd stops the pass')
        self.send = hang
        with self.assertRaises(KeyboardInterrupt):
            self.keep_on()
        self.assertEqual(sorted(self.enables()), [1, 1, 2])
        with open(os.path.join(self.folder, 'keep-on.json')) as f:
            targets = json.load(f)['targets']
        self.assertEqual([targets[f'{REPO} {n}.yml']['reenabled'] for n in ('fork-tests', 'nightly')], [1, 1])
        self.assertEqual(self.status()[f'{REPO} nightly.yml']['result'], 're-enabled')
        self.assertEqual(len(self.alerts), 1)
        del self.send                                           # the channel works again
        self.keep_on(NOW + datetime.timedelta(seconds=15))      # the one that hung waits an hour; the next is sent
        self.assertEqual((sorted(self.enables()), len(self.alerts)), ([1, 1, 2], 3))
        self.assertNotIn(self.alerts[0], self.alerts[1:])

    def test_a_pass_that_stops_after_the_enable_still_tells_next_pass(self):
        self.started(**{'fork-tests': 'disabled_manually'})
        enable = self.api.enable

        def enable_then_stop(repo, workflow_id):
            enable(repo, workflow_id)
            raise KeyboardInterrupt('stopped after the enable, before the state was written')
        self.api.enable = enable_then_stop
        with self.assertRaises(KeyboardInterrupt):
            self.keep_on()
        self.api.enable = enable
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(seconds=15))[0], 0)
        self.assertEqual(len(self.enables()), 1)                # on already: not called again
        self.assertEqual(len(self.alerts), 1)
        self.assertIn('fork-tests.yml: keep-on turned it back on', self.alerts[0])

    def test_state_of_an_earlier_version_is_read(self):
        # `told`, and a `pending` without a count
        self.started(**{'fork-tests': 'disabled_manually'})
        with open(os.path.join(self.folder, 'keep-on.json')) as f:
            state = json.load(f)
        state['targets'][f'{REPO} fork-tests.yml'] = {
            'reenabled': 4, 'lastState': 'disabled_manually', 'told': False, 'pending': {'was': 'disabled_manually'}}
        kick.write_json(os.path.join(self.folder, 'keep-on.json'), state)
        self.assertEqual(self.keep_on()[0], 0)
        self.assertEqual((self.enables(), len(self.alerts)), ([1], 1))
        self.assertIn('2 times since the last message', self.alerts[0])     # the one not told yet, and this one

    def test_moving_from_named_entries_to_every_turns_the_named_ones_on_at_the_first_pass(self):
        # no `every` pass yet; fork-tests was kept on by a named entry (its counter) and is off right now
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'nightly': 'disabled_manually'})}
        kick.write_json(os.path.join(self.folder, 'keep-on.json'), {'version': 1, 'targets': {
            f'{REPO} fork-tests.yml': {'reenabled': 4, 'lastState': 'disabled_manually'}}})
        code, out = self.keep_on()
        self.assertEqual((code, self.enables()), (0, [1]), out)
        self.assertEqual(self.status()[f'{REPO} fork-tests.yml']['result'], 're-enabled')
        self.assertEqual(self.status()[f'{REPO} nightly.yml']['result'], 'held')
        self.assertEqual(len(self.alerts), 2)                   # the held list (nightly alone) and the re-enable
        self.assertIn('found 1 workflows off at its first "every" pass and turned none on: nightly.yml', self.alerts[0])

    def test_broken_state_is_a_first_pass_again_which_only_reports(self):
        self.started(a='active', b='active')
        with open(os.path.join(self.folder, 'keep-on.json'), 'w') as f:
            f.write('{not json')
        self.api.workflow_rows = {REPO: rows(a='disabled_manually', b='disabled_manually')}
        code, out = self.keep_on()
        self.assertEqual((code, self.enables()), (0, []), out)
        self.assertIn('starting from empty state', out)
        self.assertEqual(self.status()[f'{REPO} a.yml']['result'], 'held')

    def test_off_names_match_without_case_and_a_stale_one_is_a_warning(self):
        self.cfg.keep_on[0].off = {'ci.yml': 'upstream CI', 'gone.yml': 'renamed long ago'}
        self.started(CI='disabled_manually', **{'fork-tests': 'active'})
        code, out = self.keep_on()
        self.assertEqual((code, self.enables()), (0, []), out)  # CI.yml is meant to be off
        self.assertEqual(self.status()[f'{REPO} ci.yml']['result'], 'off')
        warnings = self.warnings()
        self.assertIn(f'{REPO}: "off" names ci.yml; the repository has CI.yml (matched without case', warnings[0])
        self.assertIn(f'{REPO}: "off" names gone.yml, which is not in the repository', warnings[1])
        with open(os.path.join(self.folder, 'keep-on-status.json')) as f:
            self.assertIs(json.load(f)['ok'], True)
        path, token = os.path.join(self.tmp, 'config.json'), os.path.join(self.tmp, 'token')
        with open(token, 'w') as f:
            f.write('t0ken\n')
        os.chmod(token, 0o600)
        with open(path, 'w') as f:
            json.dump({'version': 1, 'auth': {'tokenFile': token},
                       'keepOn': [{'repo': REPO, 'every': True, 'off': self.cfg.keep_on[0].off}]}, f)
        out = io.StringIO()
        self.assertEqual(kick.main(['check', '--config', path, '--state-dir', self.folder], out=out,
                                   err=io.StringIO()), 0)
        self.assertIn(f'warning (keep-on pass at {github.iso(NOW)}): {REPO}: "off" names gone.yml', out.getvalue())

    def test_a_full_page_is_an_error_since_it_cannot_tell_it_saw_every_workflow(self):
        self.api.workflow_rows = {REPO: [{'id': n, 'path': f'.github/workflows/w{n}.yml', 'state': 'disabled_manually'}
                                         for n in range(1, github.LIST_LIMIT + 1)]}
        code, out = self.keep_on()
        self.assertEqual((code, self.enables()), (1, []))
        self.assertIn('a full page', self.alerts[0])
        self.assertIn(f'{REPO} (every workflow)', self.alerts[0])

    def test_a_list_error_names_the_whole_entry_and_alerts_once_an_hour(self):
        self.started(a='active')
        self.api.fail['workflows'] = github.ApiError('HTTP 404', status=404)
        self.assertEqual(self.keep_on()[0], 1)
        self.assertEqual(self.status()[f'{REPO} *']['result'], 'error')
        self.assertIn(f'{REPO} (every workflow): keep-on cannot keep it on: cannot list', self.alerts[0])
        del self.api.fail['workflows']                          # it works between two errors: still one alert
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=10))[0], 0)
        self.api.fail['workflows'] = github.ApiError('HTTP 404', status=404)
        self.assertEqual(self.keep_on(NOW + datetime.timedelta(minutes=30))[0], 1)
        self.assertEqual(len(self.alerts), 1)

    def test_the_config_needs_the_off_list_and_a_reason_for_each(self):
        path, token = os.path.join(self.tmp, 'config.json'), os.path.join(self.tmp, 'token')
        with open(token, 'w') as f:
            f.write('t0ken\n')
        os.chmod(token, 0o600)

        def load(entry):
            with open(path, 'w') as f:
                json.dump({'version': 1, 'auth': {'tokenFile': token}, 'keepOn': [entry]}, f)
            return kick.load_config(path)
        got = load({'repo': REPO, 'every': True, 'off': {'ci.yml': 'upstream CI'}}).keep_on[0]
        self.assertEqual((got.every, got.off, got.workflows, got.per_pass, got.max_backoff),
                         (True, {'ci.yml': 'upstream CI'}, [], 3, 60))
        self.assertEqual(load({'repo': REPO, 'workflows': ['a.yml'], 'maxBackoffSeconds': 0}).keep_on[0].max_backoff, 0)
        self.assertEqual(load({'repo': REPO, 'every': True, 'off': {}, 'maxPerPass': 8}).keep_on[0].per_pass, 8)
        self.assertFalse(load({'repo': REPO, 'workflows': ['a.yml']}).keep_on[0].every)
        for bad, why in (({'repo': REPO, 'every': True}, '.off must be an object'),
                         ({'repo': REPO, 'every': True, 'off': {'ci.yml': ' '}}, 'the reason it is meant to be off'),
                         ({'repo': REPO, 'every': True, 'off': {'ci.yml': 3}}, 'the reason it is meant to be off'),
                         ({'repo': REPO, 'every': True, 'off': {'../x.yml': 'r'}}, 'is not a workflow file name'),
                         ({'repo': REPO, 'every': True, 'off': {}, 'workflows': ['a.yml']}, 'not both'),
                         ({'repo': REPO, 'workflows': ['a.yml'], 'off': {'b.yml': 'r'}}, 'goes with "every"'),
                         ({'repo': REPO, 'workflows': ['a.yml'], 'maxPerPass': 2}, 'maxPerPass goes with "every"'),
                         ({'repo': REPO, 'every': True, 'off': {}, 'maxPerPass': 0}, 'maxPerPass must be'),
                         ({'repo': REPO, 'every': True, 'off': {}, 'maxPerPass': True}, 'maxPerPass must be'),
                         ({'repo': REPO, 'workflows': ['a.yml'], 'maxBackoffSeconds': 3601}, 'maxBackoffSeconds must'),
                         ({'repo': REPO, 'every': 'yes', 'off': {}}, 'every must be true or false')):
            with self.assertRaises(kick.ConfigError, msg=bad) as e:
                load(bad)
            self.assertIn(why, str(e.exception))
        load({'repo': REPO, 'every': True, 'off': {'ci.yml': 'upstream CI'}})
        out = io.StringIO()
        self.assertEqual(kick.main(['check', '--config', path, '--state-dir', self.folder], out=out,
                                   err=io.StringIO()), 0)
        self.assertIn(f'{REPO}: keep-on turns back on every workflow (1 meant to be off: ci.yml; at most 3 a pass)',
                      out.getvalue())
        # the owner's accept from the command line, and refusals: no first pass yet, --accept without keep-on
        self.api.workflow_rows = {REPO: rows(a='disabled_manually')}
        args = ['--config', path, '--state-dir', self.folder]
        self.assertEqual(kick.main(['keep-on', '--accept', REPO] + args, out=io.StringIO(), err=io.StringIO()), 1)
        self.assertEqual(kick.main(['keep-on'] + args, api_factory=lambda c: self.api, out=io.StringIO(),
                                   err=io.StringIO()), 0)
        out = io.StringIO()
        self.assertEqual(kick.main(['keep-on', '--accept', REPO] + args, out=out, err=out), 0, out.getvalue())
        self.assertIn('held until now: a.yml', out.getvalue())
        self.assertEqual(kick.main(['tick', '--accept', REPO] + args, out=io.StringIO(), err=io.StringIO()), 2)


class ActionsSwitch(unittest.TestCase):
    """`"actionsSwitch": true`: Actions itself is kept on for the repository, with a token that may (Administration:
    read and write). Off at the first pass, a token without the permission, a stop half-way, broken state, a passing
    fault, a rate limit; and the calls it costs."""

    setUp, send, keep_on = Every.setUp, Every.send, Every.keep_on
    OFF, KEY = {}, f'{REPO} (Actions setting)'

    def entry(self):
        self.cfg.keep_on = [kick.KeepOnEntry(REPO, ['a.yml'], max_backoff=15, actions_switch=True)]
        self.api.workflow_rows = {REPO: rows(a='active')}
        self.api.actions_on = {REPO: True}

    def target(self, key=None):
        with open(os.path.join(self.folder, 'keep-on-status.json')) as f:
            return json.load(f)['targets'].get(key or self.KEY)

    def kinds(self):
        return [c[0] for c in self.api.calls]

    def later(self, **kw):
        return self.keep_on(NOW + datetime.timedelta(**kw))

    def test_the_setting_off_is_not_read_as_a_block_by_github(self):
        # GitHub's 422 to the probe is the same for both: no probe while the setting is off or was turned on just now
        self.entry()
        self.api.actions_on[REPO], self.api.blocked = False, True
        self.api.fail['turn_actions_on'] = github.ApiError('HTTP 403 Resource not accessible', status=403)
        self.assertEqual(self.keep_on()[0], 1)
        self.assertEqual((self.api.dispatches(), self.events), ([], ['actions-off']))
        self.assertIsNone(self.target(f'{REPO}#actions'))       # never probed: no word on GitHub's block
        del self.api.fail['turn_actions_on']
        code, out = self.later(minutes=6)
        self.assertEqual((code, self.api.dispatches(), self.target()['result']), (0, [], 're-enabled'), out)
        self.api.blocked = False
        code, out = self.later(minutes=6, seconds=15)
        self.assertEqual((code, [c[3] for c in self.api.dispatches()]), (0, [keepon.PROBE_REF]), out)

    def test_actions_off_at_the_first_pass_is_turned_on_and_told(self):
        self.entry()
        self.api.actions_on[REPO] = False
        code, out = self.keep_on()
        self.assertEqual((code, self.kinds()), (0, ['actions_enabled', 'turn_actions_on', 'actions_enabled',
                                                    'workflows']), out)
        self.assertEqual(self.api.calls[1:3], [('turn_actions_on', REPO, None),     # no policy seen while on
                                               ('actions_enabled', REPO, None)])    # read back in full
        self.assertIn(f'ALERT {REPO} (Actions setting): was off: turned back on', out)
        self.assertEqual((self.target()['result'], self.events), ('re-enabled', ['actions-off']))
        self.assertIn('keep-on turned it back on. It was off', self.alerts[0])
        self.assertIn('Keep-on never saw the allowed actions while Actions was on', self.alerts[0])
        self.assertEqual(self.later(seconds=15)[0], 0)
        self.assertIsNotNone(self.api.calls[4][2])                              # the read back's ETag: a 304
        self.assertEqual((self.target()['result'], len(self.alerts)), ('on', 1))

    def test_it_is_asked_every_pass_with_the_etag_and_only_when_the_entry_says_so(self):
        self.entry()
        for n in range(8):
            self.assertEqual(self.later(seconds=15 * n)[0], 0)
        asked = [c[2] for c in self.api.calls if c[0] == 'actions_enabled']
        self.assertEqual((len(asked), asked.count(None)), (8, 1))               # 15 s apart; a 304 costs nothing
        self.assertEqual(self.later(minutes=11)[0], 0)
        self.assertEqual(self.api.calls[-2], ('actions_enabled', REPO, None))   # 10 minutes old: a full read
        self.cfg.keep_on[0].actions_switch = False
        self.api.calls.clear()
        self.assertEqual(self.later(minutes=12)[0], 0)
        self.assertEqual(self.kinds(), ['workflows'])

    def test_a_token_without_administration_is_told_once_an_hour_and_asked_every_five_minutes(self):
        self.entry()
        self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'
        self.api.fail['actions_enabled'] = github.ApiError('HTTP 403 Resource not accessible', status=403)
        self.assertEqual(self.keep_on()[0], 1)
        self.assertEqual(self.kinds(), ['actions_enabled', 'workflows', 'enable'])      # the workflows as before
        self.assertIn('the token needs Administration: read and write', self.alerts[0])
        self.assertEqual(self.events, ['actions-off', 'workflow-off'])
        for n in range(1, 20):                                  # up to 4 min 45 s: each refusal would cost a call
            self.assertEqual(self.later(seconds=15 * n)[0], 1)
            self.assertEqual(self.target()['result'], 'error')
        self.assertEqual(self.kinds().count('actions_enabled'), 1)
        del self.api.fail['actions_enabled']                    # the owner gave it the permission
        self.assertEqual(self.later(seconds=300)[0], 0)
        self.assertEqual((self.target()['result'], len(self.alerts)), ('on', 2))

    def test_actions_off_with_a_token_that_may_only_read_is_an_alert(self):
        self.entry()
        self.api.actions_on[REPO] = False
        self.api.fail['turn_actions_on'] = github.ApiError('HTTP 403 Resource not accessible', status=403)
        self.assertEqual(self.keep_on()[0], 1)
        self.assertIn('Actions is off for the whole repository, and turning it on failed: HTTP 403', self.alerts[0])
        del self.api.fail['turn_actions_on']
        self.assertEqual(self.later(minutes=5)[0], 0)           # the same answer (a 304) still says off
        self.assertEqual((self.kinds()[-3:], self.api.actions_on[REPO]),
                         (['turn_actions_on', 'actions_enabled', 'workflows'], True))
        self.assertIn('keep-on turned it back on. It was off', self.alerts[-1])     # the refused try does not count

    def test_a_stop_after_turning_it_on_is_told_next_pass(self):
        self.entry()
        self.api.actions_on[REPO] = False
        turn = self.api.turn_actions_on

        def turn_then_stop(repo, policy=None):
            turn(repo, policy)
            raise KeyboardInterrupt('stopped before the state was written')
        self.api.turn_actions_on = turn_then_stop
        with self.assertRaises(KeyboardInterrupt):
            self.keep_on()
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.later(seconds=15)[0], 0)
        self.assertEqual((self.kinds().count('turn_actions_on'), len(self.alerts)), (1, 1))
        self.assertIn('Keep-on never saw the allowed actions', self.alerts[0])     # compared when it reads it next

    def test_broken_state_asks_in_full(self):
        self.entry()
        self.assertEqual(self.keep_on()[0], 0)
        path = os.path.join(self.folder, 'keep-on.json')
        for change in ({'enabled': None}, {'fullAt': 5}, {'etag': 'x\r\ny'}, {'holdUntil': 'soon', 'pending': 'x'}):
            with open(path) as f:
                state = json.load(f)
            state['targets'][self.KEY].update(change)
            state['lists'] = {}
            kick.write_json(path, state)
            self.assertEqual(self.keep_on()[0], 0, change)
            self.assertEqual(self.target()['result'], 'on')
            asked = [c for c in self.api.calls if c[0] == 'actions_enabled'][-1]
            self.assertEqual(asked[2] is None, 'holdUntil' not in change, change)

    def test_a_passing_fault_waits_for_three_passes_and_a_rate_limit_stops_the_pass(self):
        self.entry()
        self.api.fail['actions_enabled'] = github.ApiError('URLError', transient=True)
        self.assertEqual([self.later(seconds=15 * n)[0] for n in range(3)], [0, 0, 1])
        self.api.fail['actions_enabled'] = github.ApiError('HTTP 403', rate_limited=True, retry_after=120, status=403)
        self.api.calls.clear()
        self.assertEqual(self.later(seconds=45)[0], 0)                  # a pause, not an error
        self.assertEqual(self.later(seconds=60)[0], 0)
        self.assertEqual((self.kinds(), self.target()['result']), (['actions_enabled'], 'paused'))

    def test_an_every_entry_keeps_its_record_of_the_setting(self):
        self.entry()
        self.cfg.keep_on = [kick.KeepOnEntry(REPO, [], True, {}, max_backoff=15, actions_switch=True)]
        for n in range(3):
            self.assertEqual(self.later(seconds=15 * n)[0], 0)
        self.assertEqual([c[2] is None for c in self.api.calls if c[0] == 'actions_enabled'], [True, False, False])

    def test_turning_it_on_sends_the_allowed_actions_back_and_reads_them_again(self):
        # GitHub's PUT may set what it is not sent to its default ("all"): switching Actions off and on must not
        # widen which actions may run. Sent back, read back; a policy that differs is an error and in the message
        self.entry()
        mine = {'allowed_actions': 'local_only', 'sha_pinning_required': True}
        self.api.policies = {REPO: dict(mine)}
        self.assertEqual(self.keep_on()[0], 0)
        self.api.actions_on[REPO] = False
        code, out = self.later(seconds=15)
        self.assertEqual(code, 0, out)
        self.assertIn(('turn_actions_on', REPO, mine), self.api.calls)
        self.assertEqual(self.api.policies[REPO], mine)
        self.assertIn('The allowed actions are as before (allowed_actions "local_only", sha_pinning_required true)',
                      self.alerts[0])
        turn = self.api.turn_actions_on

        def widened(repo, policy=None):         # a GitHub that drops what it is sent
            turn(repo, policy)
            self.api.policies[repo] = {'allowed_actions': 'all', 'sha_pinning_required': False}
        self.api.turn_actions_on = widened
        self.api.actions_on[REPO] = False
        code, out = self.later(minutes=61)
        self.assertEqual((code, len(self.alerts), self.target()['result']), (1, 2, 'error'), out)
        self.assertIn('GitHub now has allowed_actions "all", sha_pinning_required false where it had '
                      'allowed_actions "local_only", sha_pinning_required true', self.alerts[1])
        self.assertIn('allowed actions changed', self.target()['message'])

    def test_the_policy_github_answers_is_only_what_it_knows(self):
        self.assertEqual(github.actions_policy({'enabled': True, 'allowed_actions': 'selected',
                                                'sha_pinning_required': False, 'x': 1}),
                         {'allowed_actions': 'selected', 'sha_pinning_required': False})
        for got in ({'enabled': True}, {'allowed_actions': 'every', 'sha_pinning_required': 'yes'}, None, []):
            self.assertIsNone(github.actions_policy(got))


class Heard(unittest.TestCase):
    """The owner hears of what stops keep-on doing its job: a low API budget, messages that cannot be sent, a state
    it cannot write (a full disk) and a pass that breaks; and of each new problem at once."""

    setUp, send, enables, status = Every.setUp, Every.send, KeepOn.enables, KeepOn.status
    OFF = {}

    def keep_on(self, now=NOW, write=kick.write_json):
        self.cfg.keep_on = [kick.KeepOnEntry(REPO, ['fork-tests.yml', 'fork-follow.yml'])]
        out, err = io.StringIO(), io.StringIO()
        code = keepon.run(self.cfg, self.folder, self.api, now, out, err, write, kick.waiting_until, kick.pause,
                          kick.epoch, kick.MIN_REMAINING, send=self.send)
        return code, out.getvalue() + err.getvalue()

    def later(self, write=kick.write_json, **kw):
        return self.keep_on(NOW + datetime.timedelta(**kw), write)

    def test_a_low_budget_is_told_once_and_keep_on_goes_on(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        self.api.remaining, self.api.reset = 50, (NOW + datetime.timedelta(minutes=30)).timestamp()
        self.assertEqual(self.keep_on()[0], 0)
        self.assertEqual(self.events, ['workflow-off', 'api-budget'])
        self.assertIn('the GitHub API budget of its token is low (50 calls left', self.alerts[1])
        self.assertTrue(any('GitHub API budget paused until' in w for w in self.status()['warnings']))
        self.api.workflow_rows[REPO][1]['state'] = 'disabled_manually'      # switched off during the pause
        self.assertEqual(self.later(seconds=15)[0], 0)
        self.assertEqual(self.enables(), [1, 2])                            # still turned on
        self.assertEqual(self.events, ['workflow-off', 'api-budget', 'workflow-off'])
        self.assertIn('Its GitHub API budget was low then', self.alerts[2])
        self.api.remaining = 4000
        self.assertEqual(self.later(minutes=31)[0], 0)
        with open(os.path.join(self.folder, 'keep-on.json')) as f:
            self.assertNotIn('pauseUntil', json.load(f))

    def test_a_message_that_cannot_be_sent_shows_in_the_status_until_one_goes_out(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        self.sent = False
        self.assertEqual(self.keep_on()[0], 0)
        self.assertTrue(any('a message to the owner could not be sent' in w and 'alert command exit 1' in w
                            for w in self.status()['warnings']), self.status()['warnings'])
        self.sent = True
        self.assertEqual(self.later(minutes=61)[0], 0)
        self.assertEqual(len(self.alerts), 2)
        self.assertFalse(any('could not be sent' in w for w in self.status()['warnings']))

    def test_another_problem_is_told_at_once_and_the_same_one_once_an_hour(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'active'})}
        self.assertEqual(self.keep_on()[0], 1)                              # fork-follow.yml: no such workflow
        self.api.workflow_rows[REPO].append({'id': 2, 'path': '.github/workflows/fork-follow.yml', 'state': 'odd'})
        self.assertEqual(self.later(seconds=15)[0], 1)
        self.assertEqual(self.later(seconds=30)[0], 1)
        self.assertEqual(len(self.alerts), 2)
        self.assertIn('no such workflow', self.alerts[0])
        self.assertIn('state odd', self.alerts[1])

    def test_a_full_disk_still_turns_things_on_and_says_so_once_an_hour(self):
        self.api.workflow_rows = {REPO: rows(**{'fork-tests': 'disabled_manually', 'fork-follow': 'active'})}
        self.assertEqual(self.keep_on()[0], 0)                              # a first pass with room makes the stamp

        def full(path, data):
            raise OSError(28, 'No space left on device')
        self.api.workflow_rows[REPO][0]['state'] = 'disabled_manually'
        code, out = self.later(write=full, minutes=61)
        self.assertEqual((code, self.enables()), (1, [1, 1]), out)
        self.assertEqual(self.events[-1], 'keep-on-broken')
        self.assertIn('keep-on cannot write its state', self.alerts[-1])
        self.assertIn('fork-tests.yml: keep-on turned it back on', self.alerts[-1])
        told = len(self.alerts)
        self.assertEqual(self.later(write=full, minutes=62)[0], 1)
        self.assertEqual(len(self.alerts), told)                            # once an hour
        self.assertEqual(self.later(write=full, minutes=122)[0], 1)
        self.assertEqual(len(self.alerts), told + 1)
        self.assertEqual(self.later(minutes=123)[0], 0)                     # room again: as before

    def test_a_pass_that_breaks_is_told_once_an_hour(self):
        path, token = os.path.join(self.tmp, 'config.json'), os.path.join(self.tmp, 'token')
        with open(token, 'w') as f:
            f.write('t0ken\n')
        os.chmod(token, 0o600)
        with open(path, 'w') as f:
            json.dump({'version': 1, 'auth': {'tokenFile': token}, 'keepOn': [{'repo': REPO, 'workflows': ['a.yml']}]},
                      f)

        def boom(*a, **kw):
            raise RuntimeError('a bug')
        self.api.workflows = boom
        sent = []
        with mock.patch.object(keepon, 'channel_alert', lambda text, event: sent.append((text, event)) or (True, '')):
            for _ in range(2):
                self.assertEqual(kick.main(['keep-on', '--config', path, '--state-dir', self.folder],
                                           api_factory=lambda c: self.api, out=io.StringIO(), err=io.StringIO()), 1)
        self.assertEqual(len(sent), 1)
        self.assertIn('a pass broke', sent[0][0])
        self.assertEqual(sent[0][1], 'keep-on-broken')


class RunAs(unittest.TestCase):
    """`--run-as USER`: the config and the token files are read first (as root), then the program becomes USER, and
    only then is a file written or a call made. This test's user stands in for root."""

    real_become = staticmethod(kick.become)

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='schedule-kick-run-as-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder, self.token = os.path.join(self.tmp, 'state'), os.path.join(self.tmp, 'token')
        self.path = os.path.join(self.tmp, 'config.json')
        self.api, self.seen = FakeApi(NOW), []
        self.api.workflow_rows = {REPO: rows(a='active')}
        with open(self.token, 'w') as f:
            f.write('t0ken\n')
        os.chmod(self.token, 0o600)
        with open(self.path, 'w') as f:
            json.dump({'version': 1, 'auth': {'tokenFile': self.token},
                       'keepOn': [{'repo': REPO, 'workflows': ['a.yml'], 'actionsSwitch': True}]}, f)
        os.chmod(self.path, 0o644)
        for name, fake in (('become', self.become), ('state_folder', self.state_folder)):
            patch = mock.patch.object(kick, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def become(self, name):
        self.seen.append(f'become {name}')

    def state_folder(self, path, real=kick.state_folder):
        self.seen.append('state')
        return real(path)

    def login(self, cfg):
        self.seen.append('login')
        return self.api

    def main(self, *argv):
        out = io.StringIO()
        code = kick.main([*argv, '--config', self.path, '--state-dir', self.folder], api_factory=self.login, out=out,
                         err=out)
        return code, out.getvalue()

    def test_tokens_are_read_before_and_files_written_after(self):
        code, out = self.main('keep-on', '--run-as', 'keeper')
        self.assertEqual((code, self.seen), (0, ['login', 'become keeper', 'state']), out)
        modes = [os.stat(os.path.join(self.folder, n)).st_mode & 0o777 for n in ('keep-on.json', 'keep-on-status.json')]
        self.assertEqual(modes, [0o600, 0o644])                 # the daily report of another user reads the status
        self.assertEqual(self.main('tick', '--run-as', 'keeper')[0], 2)

    def test_a_missing_token_is_told_once_an_hour_as_that_user(self):
        os.unlink(self.token)
        sent = []

        def send(text):
            sent.append(text)
            return True, ''
        with mock.patch.object(keepon.refused, '__defaults__', (send,)):
            for _ in range(2):
                code, out = self.main('keep-on', '--run-as', 'keeper')
                self.assertEqual(code, 2, out)
        self.assertEqual(self.seen, ['become keeper', 'state'] * 2)
        self.assertEqual(len(sent), 1)
        self.assertIn(f'keep-on keeps nothing on: {self.path}: tokenFile {self.token}: cannot open it', sent[0])
        with open(os.path.join(self.folder, 'keep-on-status.json')) as f:
            self.assertIs(json.load(f)['ok'], False)

    def test_nothing_is_done_when_it_cannot_become_the_user(self):
        with mock.patch.object(kick, 'become', side_effect=kick.ConfigError('no such user')):
            self.assertEqual(self.main('keep-on', '--run-as', 'keeper')[0], 2)
        self.assertEqual((self.api.calls, os.path.exists(self.folder)), ([], False))

    def test_a_config_others_can_write_is_refused(self):
        os.chmod(self.path, 0o666)
        self.assertEqual(self.main('keep-on')[0], 0)
        code, out = self.main('keep-on', '--run-as', 'keeper')
        self.assertEqual(code, 2)
        self.assertIn("it must be root's and not writable by group or others", out)

    def test_become_takes_the_users_groups_then_gid_then_uid_and_never_root(self):
        calls, become = [], self.real_become

        def user(uid, gid):
            return lambda name: mock.Mock(pw_uid=uid, pw_gid=gid, pw_dir='/nonexistent')
        with mock.patch.multiple(kick.os, geteuid=lambda: 0, initgroups=lambda *a: calls.append(('groups', *a)),
                                 setresgid=lambda *a: calls.append(('gid', *a)),
                                 setresuid=lambda *a: calls.append(('uid', *a))), mock.patch.dict(os.environ):
            with mock.patch.object(kick.pwd, 'getpwnam', user(991, 990)):
                become('keeper')
            self.assertEqual(calls, [('groups', 'keeper', 990), ('gid', 990, 990, 990), ('uid', 991, 991, 991)])
            for ids in ((0, 990), (991, 0)):
                with mock.patch.object(kick.pwd, 'getpwnam', user(*ids)), self.assertRaises(kick.ConfigError):
                    become('keeper')
            with mock.patch.object(kick.pwd, 'getpwnam', side_effect=KeyError), self.assertRaises(kick.ConfigError):
                become('keeper')
        self.assertEqual(len(calls), 3)
        with mock.patch.object(kick.os, 'geteuid', lambda: 1000), self.assertRaises(kick.ConfigError):
            become('keeper')

    def test_the_config_of_the_actions_switch(self):
        def load(entry, **keys):
            with open(self.path, 'w') as f:
                json.dump({'version': 1, 'auth': {'tokenFile': self.token}, **keys, 'keepOn': [entry]}, f)
            return kick.load_config(self.path).keep_on[0]
        got = load({'repo': REPO, 'workflows': ['a.yml'], 'actionsSwitch': True})
        self.assertEqual((got.actions_switch, got.max_backoff), (True, 15))     # a call every pass
        got = load({'repo': REPO, 'every': True, 'off': {}, 'actionsSwitch': True, 'maxBackoffSeconds': 30})
        self.assertEqual((got.actions_switch, got.max_backoff), (True, 30))
        self.assertFalse(load({'repo': REPO, 'workflows': ['a.yml']}).actions_switch)       # an older config
        with self.assertRaisesRegex(kick.ConfigError, 'actionsSwitch must be true or false'):
            load({'repo': REPO, 'workflows': ['a.yml'], 'actionsSwitch': 1})
        with mock.patch.object(kick, 'gh_as_path', lambda path, where: path), \
                self.assertRaisesRegex(kick.ConfigError, 'actionsSwitch needs a tokenFile login'):
            load({'repo': REPO, 'workflows': ['a.yml'], 'actionsSwitch': True}, auth={'ghAs': '/usr/local/bin/gh-as'})


class Clients(unittest.TestCase):
    """The REST calls of TokenApi, read off a fake opener (no socket), and gh-as's arguments."""

    class Opener:
        def __init__(self, body):
            self.body, self.requests = body, []

        def open(self, req, timeout):
            self.requests.append((req.get_method(), req.full_url, req.data))
            body = self.body

            class R:
                headers = {'etag': 'W/"e1"'}

                def read(self, n):
                    return json.dumps(body).encode()

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            return R()

    def test_token_api_lists_enables_and_asks_graphql(self):
        api = github.TokenApi('t')
        api.opener = self.Opener({'workflows': [{'id': 5, 'path': '.github/workflows/a.yml', 'state': 'active',
                                                 'name': 'A'}]})
        self.assertEqual(api.workflows(REPO), ([{'id': 5, 'path': '.github/workflows/a.yml', 'state': 'active'}],
                                               'W/"e1"'))

        class NotModified:      # GitHub's 304 to If-None-Match: urllib raises it, the client answers (None, etag)
            def open(self, req, timeout):
                self.sent = req.get_header('If-none-match')
                raise urllib.error.HTTPError(req.full_url, 304, 'Not Modified',
                                             {'x-ratelimit-remaining': '4999'}, io.BytesIO(b''))
        api.opener = NotModified()
        self.assertEqual(api.workflows(REPO, etag='W/"e1"'), (None, 'W/"e1"'))
        self.assertEqual((api.opener.sent, api.remaining), ('W/"e1"', 4999))
        with self.assertRaises(github.ApiError):        # a 304 not asked for is an error
            api.workflows(REPO)
        api.opener = self.Opener(None)
        api.enable(REPO, 5)
        self.assertEqual(api.opener.requests[0][:2], ('PUT', f'https://api.github.com/repos/{REPO}/actions/workflows/5/enable'))
        api.opener = self.Opener({'data': {'repository': None}})
        self.assertEqual(api.graphql(REPO, 'query', {'owner': 'o'}), {'repository': None})
        method, url, data = api.opener.requests[0]
        self.assertEqual((method, url, json.loads(data)), ('POST', 'https://api.github.com/graphql',
                                                           {'query': 'query', 'variables': {'owner': 'o'}}))

    def test_token_api_reads_the_actions_setting_and_only_ever_turns_it_on(self):
        api = github.TokenApi('t')
        api.opener = self.Opener({'enabled': False})
        self.assertEqual(api.actions_enabled(REPO), (False, 'W/"e1"', None))
        api.turn_actions_on(REPO)
        url = f'https://api.github.com/repos/{REPO}/actions/permissions'
        self.assertEqual(api.opener.requests, [('GET', url, None), ('PUT', url, b'{"enabled": true}')])
        api.opener = self.Opener({'enabled': True, 'allowed_actions': 'local_only', 'sha_pinning_required': True})
        on, _, policy = api.actions_enabled(REPO)
        self.assertEqual((on, policy), (True, {'allowed_actions': 'local_only', 'sha_pinning_required': True}))
        api.turn_actions_on(REPO, policy)
        self.assertEqual(json.loads(api.opener.requests[-1][2]),
                         {'enabled': True, 'allowed_actions': 'local_only', 'sha_pinning_required': True})
        for body in ({}, {'enabled': 'yes'}, []):
            api.opener = self.Opener(body)
            with self.assertRaises(github.ApiError):
                api.actions_enabled(REPO)

    def test_gh_as_arguments(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            out = '[{"id": 5, "path": ".github/workflows/a.yml", "state": "active"}]' if 'list' in argv \
                else '{"data": {"x": 1}}'
            return type('R', (), {'returncode': 0, 'stdout': out, 'stderr': ''})()
        api = github.GhAsApi('/usr/local/bin/gh-as', '/home/x', run=run)
        api.workflows(REPO)
        api.enable(REPO, 5)
        self.assertEqual(api.graphql(REPO, 'q', {'name': '123'}), {'x': 1})
        self.assertEqual(calls[0][3:], ['gh', 'workflow', 'list', '--all', '--limit', '100', '--json', 'id,path,state'])
        self.assertEqual(calls[1][3:], ['gh', 'workflow', 'enable', '5'])
        self.assertEqual(calls[2][3:], ['gh', 'api', 'graphql', '-f', 'query=q', '-f', 'name=123'])

    def test_gh_as_refusal_keeps_its_http_status(self):
        def run(argv, **kw):
            return type('R', (), {'returncode': 1, 'stdout': '',
                                  'stderr': 'could not create workflow dispatch event: HTTP 422: Unexpected inputs'})()
        with self.assertRaises(github.ApiError) as e:
            github.GhAsApi('/usr/local/bin/gh-as', '/home/x', run=run).dispatch(REPO, 'a.yml', 'b', {'head': 'true'})
        self.assertEqual(e.exception.status, 422)


    def test_a_passing_fault_is_tried_again_for_twenty_seconds_but_a_dispatch_never(self):
        tried, slept, clock = [], [], [0.0]

        class Opener:
            def __init__(self, faults):
                self.faults = faults

            def open(self, req, timeout):
                tried.append(req.get_method())
                if self.faults:
                    raise self.faults.pop(0)
                return type('R', (), {'status': 200, 'headers': {}, 'read': lambda s, n: b'{"workflows": []}',
                                      '__enter__': lambda s: s, '__exit__': lambda s, *a: None})()

        def sleep(s):
            slept.append(s)
            clock[0] += s
        dns = urllib.error.URLError(OSError(-3, 'Temporary failure in name resolution'))
        api = github.TokenApi('t', sleep=sleep, clock=lambda: clock[0])
        api.opener = Opener([dns, urllib.error.HTTPError('u', 502, 'Bad Gateway', {}, io.BytesIO(b'{}'))])
        self.assertEqual(api.workflows(REPO), ([], None))      # two faults, then the answer
        self.assertEqual(slept, [2, 4])
        api.opener = Opener([dns] * 9)
        with self.assertRaises(github.ApiError) as e:
            api.workflows(REPO)
        self.assertTrue(e.exception.transient)
        self.assertEqual(slept[2:], [2, 4, 8])                  # 14 s waited; a 16 s wait would pass 20 s
        tried.clear()
        api.opener = Opener([urllib.error.HTTPError('u', 500, 'Server Error', {}, io.BytesIO(b'{}'))])
        with self.assertRaises(github.ApiError) as e:
            api.dispatch(REPO, 'a.yml', 'main', {})
        self.assertEqual((tried, e.exception.transient), (['POST'], True))     # GitHub may have taken it
        api.opener = Opener([urllib.error.HTTPError('u', 404, 'Not Found', {}, io.BytesIO(b'{}'))] * 3)
        tried.clear()
        with self.assertRaises(github.ApiError) as e:
            api.workflows(REPO)
        self.assertEqual((tried, e.exception.transient), (['GET'], False))      # a refusal: the same next time

        def gh(argv, **kw):
            tried.append(argv[4])
            return type('R', (), {'returncode': 1, 'stdout': '',      # gh's own words, all it says
                                  'stderr': 'error connecting to api.github.com\n'
                                            'check your internet connection or https://githubstatus.com\n'})()
        tried.clear()
        with self.assertRaises(github.ApiError) as e:
            github.GhAsApi('/usr/local/bin/gh-as', '/home/x', run=gh, sleep=sleep,
                           clock=lambda: clock[0]).workflows(REPO)
        self.assertEqual((len(tried), e.exception.transient), (4, True))

    def test_one_deadline_bounds_every_call_of_a_pass_and_a_hanging_gh(self):
        clock, timeouts = [0.0], []

        def sleep(s):
            clock[0] += s

        def hang(argv, timeout, **kw):                          # gh-as that never answers: killed at its timeout
            timeouts.append(timeout)
            clock[0] += timeout
            raise subprocess.TimeoutExpired(argv, timeout)
        api = github.GhAsApi('/usr/local/bin/gh-as', '/home/x', run=hang, sleep=sleep, clock=lambda: clock[0])
        api.deadline(60)
        for repo in (REPO, 'example-owner/other', 'example-owner/third'):
            with self.assertRaises(github.ApiError) as e:
                api.workflows(repo)
            self.assertTrue(e.exception.transient)
        self.assertEqual(timeouts, [60])                        # cut from 120 to the time left; the rest not tried
        self.assertIn('the time for this pass ran out', str(e.exception))
        self.assertEqual(clock[0], 60)

        class Slow:                                             # a name that does not resolve, 5 s a try at most
            def open(self, req, timeout):
                timeouts.append(timeout)
                clock[0] += min(5, timeout)
                raise urllib.error.URLError(OSError(-3, 'Temporary failure in name resolution'))
        clock[0], timeouts[:] = 0.0, []
        api = github.TokenApi('t', sleep=sleep, clock=lambda: clock[0])
        api.opener = Slow()
        api.deadline(20)
        for repo in (REPO, 'example-owner/other'):
            with self.assertRaises(github.ApiError):
                api.workflows(repo)
        self.assertEqual(timeouts, [20, 13, 4])                 # each try cut to the time left; the second repository
        self.assertEqual(clock[0], 20)                          # is not tried: the pass is over at its deadline

    def test_token_api_keeps_the_status_of_a_refusal(self):
        class Opener:
            def open(self, req, timeout):
                raise urllib.error.HTTPError(req.full_url, 422, 'Unprocessable', {}, io.BytesIO(b'{"message": "no"}'))
        api = github.TokenApi('t')
        api.opener = Opener()
        with self.assertRaises(github.ApiError) as e:
            api.dispatch(REPO, 'a.yml', 'main', {})
        self.assertEqual(e.exception.status, 422)


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        red_check(self, THIS, {
            'the probe sees the block': ('keepon', 'if actions_blocked(e):\n                    p.setdefault',
                                         'if False:\n                    p.setdefault',
                                         'KeepOn.test_a_github_block_reads_as_actions_off_and_alerts_once'),
            'only No ref found ends a block': (
                'keepon', 'elif e.status == 422 and not e.rate_limited and NO_REF.search(str(e)):',
                'elif e.status in (404, 422):',
                'KeepOn.test_only_githubs_no_ref_answer_ends_a_block_and_a_failed_list_keeps_its_status'),
            'a failed list keeps the probe status': (
                'keepon', '            probe(entry, None, call=False)\n            continue', '            continue',
                'KeepOn.test_only_githubs_no_ref_answer_ends_a_block_and_a_failed_list_keeps_its_status'),
            'no probe on a branch that exists': ('keepon', "if due and isinstance(p.get('refTaken'), str):", 'if False:',
                                                 'KeepOn.test_a_probe_branch_that_exists_stops_the_probe_with_one_alert'),
            'no probe while the setting is off': (
                'keepon', "call = call and setting.get('enabled') is not False and", 'call = call and',
                'ActionsSwitch.test_the_setting_off_is_not_read_as_a_block_by_github'),
            'no probe in the pass that turned Actions on': (
                'keepon', " and setting.get('lastReenabled') != iso(now)", '',
                'ActionsSwitch.test_the_setting_off_is_not_read_as_a_block_by_github'),
            'the block told once': ('keepon', "if p.get('told') is not True:", 'if True:',
                                    'KeepOn.test_a_github_block_reads_as_actions_off_and_alerts_once'),
            'named only': ('keepon', '            r = by_file.get(workflow)\n',
                           "            r = by_file.get(workflow) or next(iter(by_file.values()))\n",
                           'KeepOn.test_a_missing_target_is_an_error_with_one_alert_an_hour'),
            'known off states only': ('keepon', "if r['state'] not in TURNED_ON:", 'if False:',
                                      'KeepOn.test_inactivity_is_turned_back_on_too_but_no_other_state'),
            'on means no call': ('keepon', "if r['state'] == 'active':", 'if False:',
                                 'KeepOn.test_one_list_call_per_entry_a_pass_and_nothing_when_all_are_on'),
            'alert an hour': ('keepon', 'if isinstance(last, str) and iso(now - ALERT_EVERY) < last <= iso(now):\n            continue',
                              'if False:\n            continue',
                              'KeepOn.test_a_missing_target_is_an_error_with_one_alert_an_hour'),
            'the lock': ('keepon', 'fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n        except BlockingIOError:\n            print',
                         'None\n        except BlockingIOError:\n            print',
                         'KeepOn.test_two_passes_at_once_the_second_does_nothing'),
            'the pause': ('keepon', '        if hard:                                # by an', '        if False:  #',
                          'KeepOn.test_a_list_error_is_an_error_and_a_rate_limit_pauses'),
            'pause stops the pass': ('keepon', '                    limited(e, [key])\n                    continue\n',
                                     '                    continue\n',
                                     'KeepOn.test_a_rate_limit_on_turning_on_pauses_and_stops_the_pass'),
            'a passing fault waits for three passes': (
                'keepon', 'if count >= SHAKY_PASSES:', 'if True:',
                'KeepOn.test_a_passing_list_fault_fails_at_the_third_pass_with_one_within_ten_minutes'),
            'a good pass does not set the fault count back': (
                'keepon', "        recent = (recent + [iso(now)])[-SHAKY_PASSES:]\n",
                "        recent = (recent + [iso(now)])[-SHAKY_PASSES:]\n    else:\n        recent = []\n",
                'KeepOn.test_a_passing_list_fault_fails_at_the_third_pass_with_one_within_ten_minutes'),
            'a refusal fails at once': (
                'keepon', 'if e.transient and not e.rate_limited:', 'if not e.rate_limited:',
                'KeepOn.test_a_passing_list_fault_fails_at_the_third_pass_with_one_within_ten_minutes'),
            'one deadline a pass': (
                'github', '        left = self.until - self.clock()\n', '        left = self.timeout\n',
                'Clients.test_one_deadline_bounds_every_call_of_a_pass_and_a_hanging_gh'),
            'a passing fault is tried again': (
                'github', 'if not e.transient or clock() - start + wait > seconds or', 'if True or',
                'Clients.test_a_passing_fault_is_tried_again_for_twenty_seconds_but_a_dispatch_never'),
            'a dispatch is never tried again': (
                'github', "{'ref': ref, 'inputs': dict(inputs)}, again=False, route='POST probe' if probe else None)",
                "{'ref': ref, 'inputs': dict(inputs)}, route='POST probe' if probe else None)",
                'Clients.test_a_passing_fault_is_tried_again_for_twenty_seconds_but_a_dispatch_never'),
            'the alert line': ('keepon', 'ALERT {label}', '{label}',
                               'KeepOn.test_a_switched_off_target_is_turned_back_on_with_an_alert_line'),
            'a pause is never shortened': ('kick', '    if current is not None and current > until:\n        return current\n',
                                           '',
                                           'KeepOn.test_a_low_budget_never_shortens_a_rate_limit_pause'),
            'every: the off list': ('keepon', 'if name.lower() not in off and', 'if',
                                    'Every.test_every_workflow_is_kept_on_but_the_ones_meant_to_be_off'),
            'every: a deleted file': ('keepon', "and by_file[name]['state'] != GONE]", ']',
                                      'Every.test_every_workflow_is_kept_on_but_the_ones_meant_to_be_off'),
            'every: a full page': ('keepon', 'if len(rows) >= LIST_LIMIT:', 'if False:',
                                   'Every.test_a_full_page_is_an_error_since_it_cannot_tell_it_saw_every_workflow'),
            'every: the first pass only reports': ('keepon', '                held = [name for name in would\n',
                                                   '                held = [name for name in []\n',
                                                   'Every.test_the_first_pass_only_reports_what_it_would_turn_on'),
            'every: accept clears the held list': ('keepon', 't.update(held=[], heldTold=True',
                                                   't.update(heldTold=True',
                                                   'Every.test_a_held_workflow_goes_by_off_or_by_the_owners_accept'),
            'every: a named one is not held': ('keepon', "if not _count(state['targets'].get(f'{prefix}{name}', {}).get("
                                               "'reenabled'))]", ']', 'Every.test_moving_from_named_entries_to_every_turns_the_named_'
                                               'ones_on_at_the_first_pass'),
            'every: one failed send a pass': ('keepon', 'break                                   # one failed send',
                                              'pass  #', 'Every.test_a_failed_send_is_tried_again_once_an_hour'),
            'every: a hung send waits its hour': ('keepon', 'save()                                      # a send that',
                                                  'pass  #', 'Every.test_a_hanging_alert_command_never_holds_up_the_enables'),
            'every: the held list told when sent': ('keepon', 'if sent and done is not None:', 'if done is not None:',
                                                     'Every.test_a_failed_held_list_message_is_tried_again_once_an_hour'),
            'every: maxPerPass': ('keepon', 'failed_at.get(n, \'\'), n))[:entry.per_pass]', 'failed_at.get(n, \'\'), n))',
                                  'Every.test_more_than_max_per_pass_turns_on_the_first_ones_and_alerts_the_rest'),
            'every: the rest wait': ('keepon', "if not iso(now - CAP_WAIT) < waits.get(n, '') <= iso(now)]", ']',
                                     'Every.test_the_rest_wait_ten_minutes_so_the_owner_can_put_one_in_off'),
            'every: a failed one goes last': (
                'keepon', "key=lambda n: (failed_at.get(n, ''), n)", 'key=lambda n: n',
                'Every.test_workflows_that_refuse_to_turn_on_never_keep_the_others_off'),
            'every: one cap alert an hour': (
                'keepon', "what=None if field == 'capAlertedAt' else _kind(message)", 'what=_kind(message)',
                'Every.test_a_mass_switch_off_goes_on_after_a_stop_or_from_older_or_broken_state'),
            'every: told only when sent': ('keepon', 'if sent and done is not None:', 'if done is not None:',
                                           'Every.test_a_failed_send_is_tried_again_once_an_hour'),
            'every: pending before the enable': ('keepon', "'times': times + 1}, **note)\n        save()",
                                                 "'times': times + 1}, **note)",
                                                 'Every.test_a_pass_that_stops_after_the_enable_still_tells_next_pass'),
            'every: off without case': ('keepon', 'name.lower() not in off and by_file', 'name not in off and by_file',
                                        'Every.test_off_names_match_without_case_and_a_stale_one_is_a_warning'),
            'every: a stale off name warns': ('keepon', 'warnings.append(f\'{entry.repo}: "off" names {name}, which',
                                              'str(f\'{entry.repo}: "off" names {name}, which',
                                              'Every.test_off_names_match_without_case_and_a_stale_one_is_a_warning'),
            'every: the whole key is kept': ('keepon', 'kept = {key for key, _, _ in targets + switch} | {whole[0]}',
                                             'kept = {key for key, _, _ in targets + switch}',
                                             'Every.test_a_list_error_names_the_whole_entry_and_alerts_once_an_hour'),
            're-enables add up': ('keepon', "'times': times + 1}", "'times': 1}",
                                  'KeepOn.test_re_enables_within_the_hour_are_told_together_after_it'),
            'a refused turn-on is not told': (
                'keepon', "            t.pop('pending')\n            if before is not None:\n"
                "                t['pending'] = before\n", '',
                'ActionsSwitch.test_actions_off_with_a_token_that_may_only_read_is_an_alert'),
            'switch: turned on': ('keepon', '            if not on:\n', '            if False:\n',
                                  'ActionsSwitch.test_actions_off_at_the_first_pass_is_turned_on_and_told'),
            'switch: read back after turning it on': (
                'keepon', 'back, etag, got = api.actions_enabled(entry.repo)',
                "back, etag, got = True, t.get('etag'), kept",
                'ActionsSwitch.test_actions_off_at_the_first_pass_is_turned_on_and_told'),
            'switch: compared after a stop half-way': (
                'keepon', "if on and isinstance(pending, dict) and not isinstance(pending.get('policy'), str):",
                'if False:', 'ActionsSwitch.test_a_stop_after_turning_it_on_is_told_next_pass'),
            'switch: the policy is sent back': (
                'keepon', 'api.turn_actions_on(entry.repo, kept)', 'api.turn_actions_on(entry.repo)',
                'ActionsSwitch.test_turning_it_on_sends_the_allowed_actions_back_and_reads_them_again'),
            'switch: another policy is an error': (
                'keepon', "if said.startswith('GitHub now has'):", 'if False:',
                'ActionsSwitch.test_turning_it_on_sends_the_allowed_actions_back_and_reads_them_again'),
            'a hard pause ends': (
                'keepon', "        state.pop('pauseHard', None)    # that pause is over", '        pass  #',
                'KeepOn.test_a_hard_pause_that_ends_on_a_low_budget_is_not_hard_again'),
            'a low budget never stretches a hard pause': (
                'keepon', 'remaining < min_remaining and not hard:', 'remaining < min_remaining:',
                'KeepOn.test_a_hard_pause_that_ends_on_a_low_budget_is_not_hard_again'),
            'a low budget is told': ('keepon', 'if paused_before is None and not hard:', 'if False:',
                                     'Heard.test_a_low_budget_is_told_once_and_keep_on_goes_on'),
            'a low budget goes on': ('keepon', "hard = paused is not None and state.get('pauseHard') is True",
                                     'hard = paused is not None',
                                     'Heard.test_a_low_budget_is_told_once_and_keep_on_goes_on'),
            'a failed send is in the status': (
                'keepon', "state['alertFailed'] = {'at': iso(now), 'why': why, 'label': label}", 'pass',
                'Heard.test_a_message_that_cannot_be_sent_shows_in_the_status_until_one_goes_out'),
            'another problem is told at once': (
                'keepon', 'last = None                             # another problem', 'pass  #',
                'Heard.test_another_problem_is_told_at_once_and_the_same_one_once_an_hour'),
            'a full disk is told': ('keepon', '    if unsaved is not None:\n        # a full disk',
                                    '    if False:\n        # a full disk',
                                    'Heard.test_a_full_disk_still_turns_things_on_and_says_so_once_an_hour'),
            'a full disk is told once an hour': (
                'keepon', 'if at - ALERT_EVERY.total_seconds() < last <= at:', 'if False:',
                'Heard.test_a_full_disk_still_turns_things_on_and_says_so_once_an_hour'),
            'a broken pass is told': ('kick', 'keepon.broken(state_folder(state_dir)', 'str(state_folder(state_dir)',
                                      'Heard.test_a_pass_that_breaks_is_told_once_an_hour'),
            'switch: its own event': ('keepon', 'SWITCH_EVENT if label.endswith(SWITCH) else EVENT', 'EVENT',
                                      'ActionsSwitch.test_actions_off_at_the_first_pass_is_turned_on_and_told'),
            'switch: a refusal is held': (
                'keepon', "                t['holdUntil'] = iso(now + HOLD)\n", '                pass\n',
                'ActionsSwitch.test_a_token_without_administration_is_told_once_an_hour_and_asked_every_five_minutes'),
            'switch: a rate limit stops the pass': (
                'keepon', '            if e.rate_limited:\n                limited(e, [key])\n'
                '                return True\n            need',
                '            need',
                'ActionsSwitch.test_a_passing_fault_waits_for_three_passes_and_a_rate_limit_stops_the_pass'),
            'switch: broken state is asked in full': (
                'keepon', "if type(t.get('enabled')) is not bool or not", 'if not',
                'ActionsSwitch.test_broken_state_asks_in_full'),
            'switch: kept with every': ('keepon', 'for key, _, _ in targets + switch}', 'for key, _, _ in targets}',
                                        'ActionsSwitch.test_an_every_entry_keeps_its_record_of_the_setting'),
            'switch: needs a token': ('kick', "if k.actions_switch and cfg.auth_for(k.repo)[0] != 'tokenFile':",
                                      'if False:', 'RunAs.test_the_config_of_the_actions_switch'),
            'run-as: no file as root': ('kick', 'return refuse(str(e), None, err)    #',
                                        "return refuse(str(e), state_dir, err, 'keep-on-status.json')    #",
                                        'RunAs.test_nothing_is_done_when_it_cannot_become_the_user'),
            "run-as: root's config only": ('kick', 'if root_only and (', 'if False and (',
                                           'RunAs.test_a_config_others_can_write_is_refused'),
            'run-as: never root': ('kick', 'if user.pw_uid == 0 or user.pw_gid == 0:', 'if False:',
                                   'RunAs.test_become_takes_the_users_groups_then_gid_then_uid_and_never_root'),
            'a refusal is told once an hour': (
                'keepon', "and state.get('refusedWhat', kind) == kind:\n            return\n",
                'and False:\n            return\n', 'RunAs.test_a_missing_token_is_told_once_an_hour_as_that_user'),
            'every: reasons': ('kick', 'if not isinstance(why, str) or not why.strip() or', 'if',
                               'Every.test_the_config_needs_the_off_list_and_a_reason_for_each'),
            'a 304 is the answer asked for': ('github', 'if e.code == 304 and etag is not None:', 'if False:',
                                              'Clients.test_token_api_lists_enables_and_asks_graphql'),
            'the ETag is sent': ('keepon', "    return r['etag']", '    return None',
                                 'KeepOn.test_one_list_call_per_entry_a_pass_and_nothing_when_all_are_on'),
            'unchanged waits longer': ('keepon', 'if not hard and not _due(old, shape, entry, now):', 'if False:',
                                       'KeepOn.test_an_unchanged_list_waits_longer_and_any_change_calls_every_'
                                       'pass_again'),
            'a change calls every pass': ('keepon', "wait * 2 if wait else 2 * STEP) if quiet else 0",
                                          "wait * 2 if wait else 2 * STEP)",
                                          'KeepOn.test_an_unchanged_list_waits_longer_and_any_change_calls_every_'
                                          'pass_again'),
            'an error calls every pass': ('keepon', "                old['wait'] = 0\n", '                pass\n',
                                          'KeepOn.test_an_unchanged_list_waits_longer_and_any_change_calls_every_'
                                          'pass_again'),
            'a config change calls at once': ('keepon', "r['shape'] != shape or r['wait'] == 0",
                                              "r['wait'] == 0",
                                              'KeepOn.test_an_unchanged_list_waits_longer_and_any_change_calls_every_'
                                              'pass_again'),
            'accept calls at once': ('keepon', "state['lists'].pop(entry.repo.lower(), None)", 'None',
                                     'Every.test_a_held_workflow_goes_by_off_or_by_the_owners_accept'),
            'a bad record is no record': ('keepon', 'if _record(k, v) is not None}', '}',
                                          'KeepOn.test_a_broken_state_file_reads_as_empty'),
            'a cached status is its own': ('keepon', "or not all(k.startswith(f'{repo} ') for k in r['status'])", '',
                                           'KeepOn.test_a_broken_state_file_reads_as_empty'),
            'a login change calls at once': ('keepon', 'entry.actions_switch, list(login)]', 'entry.actions_switch]',
                                             'KeepOn.test_an_unchanged_list_waits_longer_and_any_change_calls_every_'
                                             'pass_again'),
            'a full call after an enable': ('keepon', "        etag = None     # the rows predate", '        pass  #',
                                            'KeepOn.test_a_call_without_the_etag_at_least_every_ten_minutes'),
            'a full call every 10 minutes': ('keepon', "if r is None or r['fullAt'] is None or not", 'if False and not',
                                             'KeepOn.test_a_call_without_the_etag_at_least_every_ten_minutes'),
            'status code kept': ('github', 'retry_after, e.code) from None', 'retry_after) from None',
                                 'Clients.test_token_api_keeps_the_status_of_a_refusal'),
            'probe marks dispatch as probe': (
                'keepon', 'api.dispatch(entry.repo, workflow, PROBE_REF, {}, probe=True)',
                'api.dispatch(entry.repo, workflow, PROBE_REF, {})',
                'KeepOn.test_a_github_block_reads_as_actions_off_and_alerts_once'),
            'probe ok logs workflow and answer': (
                'keepon', "print(f'schedule-kick keep-on: {entry.repo} {workflow}: Actions probe ok ({e})', file=out)",
                'pass', 'KeepOn.test_a_github_block_reads_as_actions_off_and_alerts_once'),
        })


if __name__ == '__main__':
    unittest.main(verbosity=2)
