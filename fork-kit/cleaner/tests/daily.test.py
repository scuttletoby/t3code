"""`fork-cleaner daily` (lib/cleaner/daily.py), what the kit's timer runs, and `fork-cleaner compare`
(lib/cleaner/compare.py). Mode "compare" plans, reports and compares and never deletes; mode "run" refuses while an
old tool's timer is on. The state questions of #491 each have a test: both tools installed, the old tool's log and
state left behind, an empty config. systemd and the old tools are stub commands. RedCheck breaks each rule in a copy
of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/daily.test.py
"""
import json, os, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402

# `systemctl --user|--system is-enabled|is-active UNIT` and `show -p Unit --value TIMER`: the state file is
# {unit: [is-enabled, is-active]} for the user scope and {"system": {...}} for the system scope; a unit not in it is
# not-found/inactive, as systemd answers. A timer starts <name>.service unless {"starts": {timer: service}} says
# otherwise. {"fail": true}: systemd cannot be asked.
STUB_SYSTEMCTL = '''#!{python} -I
import json, sys
with open({state!r}) as f:
    state = json.load(f)
with open({state!r} + '.calls', 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
if state.get('fail'):
    sys.stderr.write('Failed to connect to bus\\n')
    sys.exit(1)
scope = sys.argv[1]
assert scope in ('--user', '--system'), sys.argv
units = state.get('system', {{}}) if scope == '--system' else state
if sys.argv[2] == 'show':
    assert sys.argv[3:6] == ['-p', 'Unit', '--value'], sys.argv
    unit = sys.argv[6]
    print(state.get('starts', {{}}).get(unit, unit[:-len('.timer')] + '.service') if unit in units else '')
    sys.exit(0)
enabled, active = units.get(sys.argv[3], ['not-found', 'inactive'])
answer = enabled if sys.argv[2] == 'is-enabled' else active
print(answer)
sys.exit(0 if answer in ('enabled', 'active', 'static') else 4 if answer == 'not-found' else 1)
'''

# Both old timers there and off, in the user scope.
OFF = {'old-retention.timer': ['disabled', 'inactive'], 'old-prune.timer': ['disabled', 'inactive']}

# An old tool's dry run: prints the lines of its state file, ends with its exit code.
STUB_OLD = '''#!{python} -I
import json, sys
with open({state!r}) as f:
    state = json.load(f)
with open({state!r} + '.calls', 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
for line in state['lines']:
    print(line)
sys.exit(state.get('code', 0))
'''
OLD_PATTERN = r'^\S+ would delete (/.+?) \(\d'


def read(path):
    with open(path) as f:
        return f.read()


class Case(fx.Case):
    c = fx.load()

    def setUp(self):
        super().setUp()
        self.systemctl, self.units = self.stub('systemctl', STUB_SYSTEMCTL, {})
        self.old, self.old_state = self.stub('old', STUB_OLD, {'lines': []})

    def set_units(self, units):
        with open(self.units, 'w') as f:
            json.dump(units, f)

    def set_old(self, lines, code=0):
        with open(self.old_state, 'w') as f:
            json.dump({'lines': lines, 'code': code}, f)

    def daily_cfg(self, mode=None, timers=None, sources=None, window=None, **section):
        daily = {'outDir': self.path('state', 'daily')}
        if mode:
            daily['mode'] = mode
        if timers is not None:
            daily['oldTimers'] = timers
        if sources is not None:
            daily['compare'] = sources
        if window is not None:
            daily['wholeRunWindow'] = window
        return self.tmp_cfg(daily=daily, **section)

    def source(self, name='old-retention', pattern=OLD_PATTERN):
        return {'name': name, 'command': [self.old, 'plan'], 'pattern': pattern}

    def daily(self, cfg, at=None, free=1000, hourly=False, memory=None, budget=None, report=None, queue=None):
        """(exit code, lines) of one start of the timer; `free`: GB free on the disk it reads; `budget`: the run's
        time budget (an engine.Budget; the real one when not given). No alert: that is `alerting`, around it (class
        Alert)."""
        lines = []
        report = report or (lambda cfg, say, out=None: self.c.report.report(
            cfg, say, docker=lambda: {}, host='host-1', mounts=lambda: {'/'}, out=out,
            disk_of=lambda cfg: (1 << 30, 1 << 31, os.stat(cfg.home).st_dev, 1 << 30)))
        code = self.c.daily.daily(cfg, lines.append, facts=self.facts, systemctl=self.systemctl, report=report,
                                  now=lambda: at or self.now, free=lambda path: free, hourly=hourly, memory=memory,
                                  budget=budget, queue=queue)
        return code, lines

    def budget(self, deletes):
        """A time budget that runs out after `deletes` deletes have started."""
        ticks = iter([0] + [1] * deletes)
        return self.c.engine.Budget(10, clock=lambda: next(ticks, 10))

    def status(self):
        return json.loads(self.out('last.json'))

    def out(self, name):
        return read(self.path('state', 'daily', name))

    def today(self):
        return time.strftime('%Y-%m-%d', time.gmtime(self.now))

    def at_hour(self, hour):
        """Half past `hour` of today (UTC). Starts that must fall on one day use this, not `self.now` + some hours:
        that is tomorrow when the tests run late in the day."""
        return self.now // fx.DAY * fx.DAY + (hour + 0.5) * fx.HOUR


class Daily(Case):
    def test_compare_mode_plans_reports_and_compares_and_deletes_nothing(self):
        job = self.old_dir('job-1')
        self.set_old([f'2026-01-01T00:00:00Z would delete {job} (1.0 MB, tmp: old)'])
        cfg = self.daily_cfg(sources=[self.source()])
        code, lines = self.daily(cfg)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(job))                                 # compare mode deletes nothing
        self.assertIn(f'would delete {job}', self.out(f'plan-{self.today()}.txt'))
        self.assertTrue(self.out('report.log').startswith('disk on host-1: '))
        self.assertIn('new only (a bug until explained): 0', self.out(f'compare-{self.today()}.txt'))
        self.assertIn('both: 1', self.out(f'compare-{self.today()}.txt'))
        self.assertTrue(lines[-1].startswith('fork-cleaner daily (compare): plan exit 0'), lines)
        self.assertFalse(os.path.lexists(cfg.log_file))                     # a plan writes no log
        self.assertEqual(self.calls(self.units), [])                        # no old timer named: systemd not asked

    def test_both_installed_compare_mode_runs_beside_the_old_timer(self):
        """#491, state: the old tool's timer is still on. Compare mode runs anyway (it deletes nothing) and says so."""
        job = self.old_dir('job-1')
        self.set_units({'old-retention.timer': ['enabled', 'active']})
        code, lines = self.daily(self.daily_cfg(timers=['old-retention.timer']))
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(job))
        self.assertIn('old timers on: old-retention.timer (user: enabled, active)', lines[0])

    def test_run_mode_refuses_while_an_old_timer_is_on(self):
        job = self.old_dir('job-1')
        cfg = self.daily_cfg('run', ['old-retention.timer', 'old-prune.timer'])
        prune_gone = {'old-retention.timer': OFF['old-retention.timer']}
        for units, why in (({**OFF, 'old-retention.timer': ['enabled', 'active']}, 'user: enabled, active'),
                           ({**OFF, 'old-prune.timer': ['disabled', 'active']}, 'user: disabled, active'),
                           ({**OFF, 'old-prune.timer': ['enabled', 'inactive']}, 'user: enabled, inactive'),
                           ({**OFF, 'old-prune.timer': ['static', 'inactive']}, 'user: static, inactive'),
                           # the system scope is asked too
                           ({**OFF, 'system': {'old-prune.timer': ['enabled', 'active']}}, 'system: enabled, active'),
                           ({**prune_gone, 'system': {'old-prune.timer': ['enabled', 'inactive']}},
                            'system: enabled, inactive'),
                           # the timer is off, but the run it started is still deleting
                           ({**OFF, 'old-prune.service': ['static', 'active']}, 'its old-prune.service is active'),
                           ({**OFF, 'system': {'old-prune.timer': ['disabled', 'inactive'],
                                               'prune-job.service': ['static', 'activating']},
                             'starts': {'old-prune.timer': 'prune-job.service'}},
                            'its prune-job.service is activating'),
                           # a timer no scope knows: off cannot be proven (a misspelled name, or another user's)
                           (prune_gone, 'old-prune.timer (not found in the user or the system scope'),
                           ({'fail': True}, 'cannot tell whether')):
            with self.subTest(units=units):
                self.set_units(units)
                code, lines = self.daily(cfg)
                self.assertEqual(code, 2, lines)
                self.assertIn('cannot tell whether' if 'fail' in units else 'while an old timer is on', lines[0])
                self.assertIn(why, lines[0])
                self.assertTrue(os.path.isdir(job))
                # nothing written either, but the status the gardener reads (and the alert)
                self.assertEqual(os.listdir(self.path('state', 'daily')), ['last.json'])
                self.assertEqual(self.status()['exit'], 2)
                self.assertFalse(os.path.lexists(cfg.log_file))

    def test_run_mode_deletes_once_the_old_timers_are_off(self):
        job = self.old_dir('job-1')
        self.set_units({'old-retention.timer': ['disabled', 'inactive'], 'old-prune.timer': ['masked', 'failed'],
                        'old-prune.service': ['static', 'failed'],
                        'system': {'old-sweep.timer': ['disabled', 'inactive']}})
        cfg = self.daily_cfg('run', ['old-retention.timer', 'old-prune.timer', 'old-sweep.timer'])
        code, lines = self.daily(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(job))
        self.assertIn(f'deleted {job}', self.out(f'run-{self.today()}.txt'))
        self.assertIn('freed since', self.out('report.log'))
        self.assertFalse(os.path.lexists(self.path('state', 'daily', f'compare-{self.today()}.txt')))

    def test_an_empty_config_does_nothing(self):
        """#491, state: no rule turned on (an empty section). daily plans nothing, deletes nothing, still reports."""
        keep = self.old_dir('job-1')
        for section in ({}, {'daily': {'mode': 'run'}}):
            with self.subTest(section=section):
                cfg = self.c.config.Config({**section, 'logFile': self.path('state', 'cleaner.log')}, home=self.home)
                lines = []
                code = self.c.daily.daily(cfg, lines.append, facts=self.facts, systemctl=self.systemctl,
                                          report=lambda cfg, say, out=None: 0)
                self.assertEqual(code, 0, lines)
                self.assertTrue(os.path.isdir(keep))
                self.assertIn('total: would delete 0', ''.join(read(os.path.join(cfg.daily_dir, n))
                                                               for n in os.listdir(cfg.daily_dir) if n.endswith('.txt')))
        self.assertTrue(os.path.isdir(os.path.join(self.home, '.local', 'state', 'fork-cleaner', 'daily')))

    def test_the_old_tools_log_and_state_left_behind_are_not_touched(self):
        """#491, state: the old tool's log, its plan file and its lock stay as they are, in compare and in run mode,
        and its deletes are not counted as the cleaner's."""
        state = self.mkdir('home', '.local', 'state')
        old = {name: self.file(os.path.join(state, name), '2026-01-01T00:00:00Z deleted /tmp/x (9.0 GB, tmp: old)\n', days=3)
               for name in ('old-retention.log', 'old-retention.plan', 'old-retention.lock')}
        before = {path: (read(path), os.stat(path).st_mtime) for path in old.values()}
        self.set_units(OFF)
        for mode in ('compare', 'run'):
            code, lines = self.daily(self.daily_cfg(mode, ['old-retention.timer'], logFile='~/.local/state/fork-cleaner/cleaner.log'))
            self.assertEqual(code, 0, lines)
        self.assertEqual({path: (read(path), os.stat(path).st_mtime) for path in old.values()}, before)
        self.assertNotIn('9.0 GB', self.out('report.log'))

    def test_old_dated_files_are_trimmed_and_nothing_else(self):
        out = self.mkdir('state', 'daily')
        names = ['plan-2020-01-01.txt', 'compare-2020-01-01.txt', 'run-2020-01-01.txt', 'notes-2020-01-01.txt',
                 'plan-2020-01-01.txt.bak', 'report.log']
        for name in names:
            self.file(os.path.join(out, name), 'x')
        os.symlink(self.path('home'), os.path.join(out, 'plan-2020-01-02.txt'))
        code, lines = self.daily(self.daily_cfg())
        self.assertEqual(code, 0, lines)
        left = sorted(os.listdir(out))
        self.assertEqual([n for n in names if n not in left], names[:3])
        self.assertNotIn('plan-2020-01-02.txt', left)                       # the link went, never what it names
        self.assertTrue(os.path.isdir(self.path('home')))
        self.assertIn(f'plan-{self.today()}.txt', left)
        code, lines = self.daily(self.daily_cfg())                          # again the same day: a second file
        self.assertEqual(code, 0, lines)
        self.assertIn(f'plan-{self.today()}.2.txt', os.listdir(out))

    def test_a_second_run_the_same_day_never_writes_over_the_first(self):
        first = self.old_dir('job-1')
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        self.assertEqual(self.daily(cfg)[0], 0)
        run = self.path('state', 'daily', f'run-{self.today()}.txt')
        before = read(run)
        self.assertIn(f'deleted {first}', before)
        second = self.old_dir('job-2')
        code, lines = self.daily(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual(read(run), before)                                 # what the first run deleted stays on record
        self.assertIn(f'deleted {second}', self.out(f'run-{self.today()}.2.txt'))
        self.assertIn(f'run-{self.today()}.2.txt', lines[-1])
        self.assertFalse(any(n.startswith('.') for n in os.listdir(self.path('state', 'daily'))))   # no temp file left
        code, lines = self.daily(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual(read(run), before)
        self.assertTrue(os.path.isfile(self.path('state', 'daily', f'run-{self.today()}.3.txt')))

    def test_roomy_disk_checks_temp_entry_count_without_scratch(self):
        cfg = self.daily_cfg('run')
        self.assertEqual(self.daily(cfg, hourly=True)[0], 0)
        jobs = [self.old_dir(f'job-{n}') for n in range(64)]
        code, lines = self.daily(cfg, hourly=True, budget=self.budget(1))
        self.assertEqual(code, 0, lines)
        self.assertEqual(sum(os.path.exists(path) for path in jobs), 63)
        code, lines = self.daily(cfg, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertFalse(any(os.path.exists(path) for path in jobs))
        self.assertEqual(self.c.daily.read_status(cfg), {})
        os.rmdir(self.tmp)
        self.assertEqual(self.daily(cfg, hourly=True)[0], 0)

    def test_an_hourly_start_runs_only_on_a_low_disk(self):
        """The timer starts it every hour as the low-disk safety net: no whole run once a day (finished checkouts go
        on their events, fork-kit/checkout-cleanup). It deletes only while the disk has less than lowFreeGB free,
        and never in compare mode; by hand it always runs whole."""
        first = self.old_dir('job-1')
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        self.assertEqual(cfg.low_free_gb, 50)                               # twice t3-capacity's floor of 25 GB
        for at in (self.now, self.now + 86400):                             # the first start of a day too
            code, lines = self.daily(cfg, at=at, free=50, hourly=True)
            self.assertEqual(code, 0, lines)
            self.assertTrue(os.path.isdir(first))
            self.assertIn('is not under 50 GB (lowFreeGB): nothing to do', lines[-1])
        self.assertFalse(os.path.exists(self.path('state', 'daily', 'last.json')))
        code, lines = self.daily(cfg, free=49, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(first))                             # low: it runs
        self.assertIn('49 GB free', lines[0])
        # Compare mode deletes nothing, so an hourly start does nothing, low disk or not.
        compare = self.daily_cfg(timers=['old-retention.timer'])
        code, lines = self.daily(compare, at=self.now + 86400, free=1, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertIn('compare mode deletes nothing', lines[-1])
        self.assertFalse(os.path.exists(self.path('state', 'daily', f'plan-{self.today()}.txt')))
        # By hand (no --hourly) it always runs whole.
        fourth = self.old_dir('job-4')
        self.assertEqual(self.daily(cfg, at=self.now + 86400, free=1000)[0], 0)
        self.assertFalse(os.path.exists(fourth))

    def test_a_run_that_runs_out_of_time_stops_cleanly_and_the_next_start_goes_on(self):
        """#1784: near the unit's time limit a run starts no new delete, writes its run file, report and status
        (what it left), and ends 0. It is not the day's whole run: the next hourly start goes on."""
        first, second = self.old_dir('job-1'), self.old_dir('job-2')
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        code, lines = self.daily(cfg, at=self.at_hour(0), free=1, hourly=True, budget=self.budget(1))
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(first))
        self.assertTrue(os.path.isdir(second))                              # never started: whole
        run = self.out(f'run-{self.today()}.txt')
        self.assertIn('stopped early: the time budget (0 min) ran out; 1 delete not started', run)
        self.assertIn('total: deleted 1 (', run)
        self.assertIn(', left 1', run)
        self.assertIn('freed since', self.out('report.log'))
        self.assertEqual(self.status()['stoppedEarly'], {'left': 1, 'deleted': 1})
        self.assertIn('stopped early (1 left for the next start, 1 deleted)', self.status()['summary'])
        # The next hourly start goes on, though the disk is not low, and finishes the day.
        code, lines = self.daily(cfg, at=self.at_hour(1), hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertIn('the last run stopped early (1 left): goes on', lines[0])
        self.assertFalse(os.path.lexists(second))
        self.assertNotIn('stoppedEarly', self.status())
        code, lines = self.daily(cfg, at=self.at_hour(2), hourly=True)
        self.assertIn('nothing to do', lines[-1])

    def test_an_early_stop_killed_in_its_report_still_goes_on_at_the_next_start(self):
        """After an early stop the status is written before the report: the unit's time limit may kill it there."""
        first, second = self.old_dir('job-1'), self.old_dir('job-2')
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'])

        def killed(cfg, say, out=None):
            raise KeyboardInterrupt         # no Exception: nothing after the report runs, as when systemd kills it

        with self.assertRaises(KeyboardInterrupt):
            self.daily(cfg, at=self.at_hour(0), free=1, hourly=True, budget=self.budget(1), report=killed)
        self.assertFalse(os.path.lexists(first))
        status = self.status()
        self.assertEqual((status['exit'], status['stoppedEarly']), (0, {'left': 1, 'deleted': 1}))
        self.assertIn('the report has not ended', status['summary'])
        code, lines = self.daily(cfg, at=self.at_hour(1), hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(second))

    def test_a_run_out_of_time_with_nothing_deleted_fails(self):
        """Stopping early with nothing deleted is a failure (exit 1, so it alerts): a run that only ever runs out of
        time stays visible. It still goes on at the next start."""
        job = self.old_dir('job-1')
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        code, lines = self.daily(cfg, at=self.at_hour(0), free=1, hourly=True, budget=self.budget(0))
        self.assertEqual(code, 1, lines)
        self.assertTrue(os.path.isdir(job))
        self.assertIn('nothing deleted before the time ran out', lines[-1])
        self.assertEqual(self.status()['stoppedEarly'], {'left': 1, 'deleted': 0})
        self.assertEqual(self.daily(cfg, at=self.at_hour(1), hourly=True)[0], 0)
        self.assertFalse(os.path.lexists(job))

    def test_a_start_that_deletes_nothing_keeps_what_the_early_stop_left(self):
        """A start after an early stop that is refused (an old timer on) or fails before deleting writes its status,
        but keeps `stoppedEarly`: the start after it still goes on and deletes the rest today."""
        first, second = self.old_dir('job-1'), self.old_dir('job-2')
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        self.assertEqual(self.daily(cfg, at=self.at_hour(0), free=1, hourly=True, budget=self.budget(1))[0], 0)
        self.assertFalse(os.path.lexists(first))
        self.set_units({'old-retention.timer': ['enabled', 'active']})
        code, lines = self.daily(cfg, at=self.at_hour(1), hourly=True)
        self.assertEqual(code, 2, lines)
        self.assertEqual((self.status()['exit'], self.status()['stoppedEarly']), (2, {'left': 1, 'deleted': 1}))
        self.set_units(OFF)
        with mock.patch.object(self.c.engine, 'execute', lambda *a, **k: 1):     # fails before any delete
            self.assertEqual(self.daily(cfg, at=self.at_hour(2), hourly=True)[0], 1)
        self.assertEqual(self.status()['stoppedEarly'], {'left': 1, 'deleted': 1})
        code, lines = self.daily(cfg, at=self.at_hour(3), hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(second))
        self.assertNotIn('stoppedEarly', self.status())

        # A refused manual start cannot turn a pending legacy run into a manual one.
        cfg = self.daily_cfg('run', ['old-retention.timer'], window='01:00-05:00')
        self.old_dir('job-3')
        fourth = self.old_dir('job-4')
        self.assertEqual(self.daily(cfg, at=self.at_hour(1) + fx.DAY, hourly=True, budget=self.budget(1))[0], 0)
        prior = self.status()
        prior.pop('scheduled')
        self.c.daily.write_status(cfg, prior)
        self.set_units({'old-retention.timer': ['enabled', 'active']})
        self.assertEqual(self.daily(cfg, at=self.at_hour(2) + fx.DAY)[0], 2)
        self.set_units(OFF)
        busy = mock.Mock(return_value=0)
        self.assertEqual(self.daily(cfg, at=self.at_hour(3) + fx.DAY, hourly=True, queue=busy)[0], 0)
        busy.assert_called_once()
        self.assertTrue(os.path.isdir(fourth))

    def test_a_slow_plan_still_deletes_something(self):
        """Planning counts in the budget (the unit's limit counts from its start). A run that has deleted nothing
        when the budget runs out may still start deletes until FIRST_DELETE_SECONDS, so a slow plan deletes
        something; after that, or once one is deleted, it starts no new one."""
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        for now, gone, code in ((15, 1, 0), (25, 0, 1)):
            with self.subTest(now=now):
                jobs = [self.old_dir('job-1'), self.old_dir('job-2')]
                ticks = iter([0])
                budget = self.c.engine.Budget(10, clock=lambda: next(ticks, now), first=20)
                self.assertEqual(self.daily(cfg, budget=budget)[0], code)
                self.assertEqual(len([j for j in jobs if not os.path.lexists(j)]), gone)
                self.assertEqual(self.status()['stoppedEarly'], {'left': 2 - gone, 'deleted': gone})

    def test_a_temp_entry_the_budget_left_comes_first_next_time(self):
        """With more old temp entries than tmp.maxEntries, a run that stops early does not move the queue past the
        entries it judged but did not delete: the next run starts with them."""
        self.set_units(OFF)
        jobs = [self.old_dir(f'job-{n}', 40 - n) for n in range(1, 5)]             # job-1 the oldest
        cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7}, 'maxEntries': 2},
                       daily={'outDir': self.path('state', 'daily'), 'mode': 'run', 'oldTimers': ['old-retention.timer']})
        self.assertEqual(self.daily(cfg, budget=self.budget(1))[0], 0)
        self.assertEqual([os.path.lexists(j) for j in jobs], [False, True, True, True])
        self.assertEqual(self.daily(cfg)[0], 0)
        self.assertEqual([os.path.lexists(j) for j in jobs], [False, False, False, True])

    def test_an_old_or_missing_status_file_reads_as_before(self):
        """A status file from before #1784 (no stoppedEarly), none, one it cannot read, or one of another day that
        stopped early: the disk decides, as for any hourly start."""
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        self.assertEqual(self.daily(cfg, at=self.at_hour(0), free=1, hourly=True)[0], 0)
        status = self.status()
        yesterday = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.now - 86400))
        for name, text in (('old', json.dumps({k: v for k, v in status.items() if k != 'stoppedEarly'})),
                           ('broken', '{"version": 1, "stoppedEarly"'),
                           ('another day', json.dumps({**status, 'at': yesterday, 'stoppedEarly': {'left': 3, 'deleted': 1}})),
                           ('none', None)):
            with self.subTest(status=name):
                if text is None:
                    os.unlink(self.path('state', 'daily', 'last.json'))
                else:
                    self.file(self.path('state', 'daily', 'last.json'), text)
                job = self.old_dir('job-1')
                code, lines = self.daily(cfg, at=self.at_hour(1), hourly=True)
                self.assertEqual(code, 0, lines)
                self.assertIn('nothing to do', lines[-1])
                self.assertTrue(os.path.isdir(job))

    def test_the_time_budget_stays_below_the_units_limit(self):
        """The run's budget is set from the unit's TimeoutStartSec: the two cannot drift apart."""
        with open(os.path.join(fx.KIT, 'systemd', 'fork-cleaner.service')) as f:
            limits = [line.split('=', 1)[1].strip() for line in f if line.startswith('TimeoutStartSec=')]
        self.assertEqual(limits, ['2h'])
        self.assertEqual(self.c.daily.UNIT_TIMEOUT_SECONDS, 2 * 3600)
        self.assertLessEqual(self.c.daily.RUN_SECONDS, self.c.daily.UNIT_TIMEOUT_SECONDS - 15 * 60)
        self.assertLessEqual(self.c.daily.RUN_SECONDS, self.c.daily.FIRST_DELETE_SECONDS)
        self.assertLessEqual(self.c.daily.FIRST_DELETE_SECONDS, self.c.daily.UNIT_TIMEOUT_SECONDS - 5 * 60)

    def test_a_failed_run_writes_its_status_and_says_why(self):
        self.old_dir('job-1')
        self.set_units({'old-retention.timer': ['enabled', 'active']})
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        code, lines = self.daily(cfg)
        self.assertEqual(code, 2, lines)
        status = self.status()
        self.assertEqual((status['exit'], status['mode'], status['summary']), (2, 'run', lines[-1]))
        self.assertIn('refuses to delete while an old timer is on: old-retention.timer', status['summary'])
        self.assertNotIn('alert', status)               # the alert is `alerting`'s, once per run (class Alert)
        # The refusal wrote no run file, so the next hour runs whole again and writes the status again.
        self.assertEqual(self.daily(cfg, at=self.now + 3600)[0], 2)
        self.assertEqual(self.status()['at'], time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.now + 3600)))
        # Once the run works the status says so.
        self.set_units(OFF)
        self.assertEqual(self.daily(cfg, at=self.now + 86400)[0], 0)
        self.assertEqual(self.status()['exit'], 0)
        # A broken status file is replaced whole by the next run.
        self.file(self.path('state', 'daily', 'last.json'), '{"version": 0, "exit": 2')
        self.set_units({'old-retention.timer': ['enabled', 'active']})
        self.assertEqual(self.daily(cfg, at=self.now + 3 * 86400)[0], 2)
        self.assertEqual((self.status()['version'], self.status()['exit']), (1, 2))

    def test_a_crash_writes_a_failed_status(self):
        """An uncaught error in the run still writes the status file (exit 1, the error's class), then goes on to
        the journal: the gardener sees "failed" at once, not "late" 30 h later."""
        cfg = self.daily_cfg('compare')

        def facts(cfg):
            raise RuntimeError('a bug in a rule')
        with self.assertRaises(RuntimeError):
            self.c.daily.daily(cfg, [].append, facts=facts, systemctl=self.systemctl, now=lambda: self.now,
                               free=lambda path: 1000)
        status = self.status()
        self.assertEqual((status['exit'], status['mode']), (1, 'compare'))
        self.assertIn('RuntimeError', status['summary'])

    def test_new_only_is_exit_3_and_a_failure_hides_it(self):
        new = self.old_dir('job-1')
        cfg = self.daily_cfg(sources=[self.source()])
        code, lines = self.daily(cfg)
        self.assertEqual(code, 3, lines)
        self.assertTrue(lines[-1].endswith('exit 3: done, the compare found new only paths'), lines)
        self.assertTrue(os.path.isdir(new))
        out = self.path('state', 'daily')
        self.file(os.path.join(out, 'plan-2020-01-01.txt'), 'x')
        os.chmod(out, 0o500)                                                # nothing can be written or trimmed
        try:
            code, lines = self.daily(cfg)
        finally:
            os.chmod(out, 0o700)
        self.assertEqual(code, 1, lines)
        self.assertEqual([line for line in lines if line.endswith('exit 1: something failed')][:1], [lines[-2]], lines)
        self.assertEqual(lines[-1], f'fork-cleaner daily: could not write its status file in {out} (Permission denied)')
        self.set_old([], code=1)                                            # an old tool fails: incomplete, not new only
        code, lines = self.daily(cfg)
        self.assertEqual(code, 1, lines)

    def test_an_orphaned_worktree_in_the_temp_folder_goes_by_age_and_is_no_error(self):
        """A worktree whose main repository was removed holds no commit (#519): the tmp rule deletes it by its
        pattern's age, and the daily run is not marked failed for it."""
        tree = self.old_dir('agent-tree')
        self.file(os.path.join(tree, '.git'), f'gitdir: {self.path("gone-repo", ".git", "worktrees", "agent-tree")}\n')
        self.age(tree, 30)
        job = self.old_dir('job-1')
        self.set_units(OFF)
        code, lines = self.daily(self.daily_cfg('run', ['old-retention.timer']))
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(tree))
        self.assertFalse(os.path.lexists(job))
        text = self.out(f'run-{self.today()}.txt')
        self.assertIn(f'deleted {tree} (', text)
        self.assertIn('orphaned worktree: its git folder', text)

    def test_the_out_folder_is_never_a_must_keep_path_a_root_or_the_home(self):
        for out in ('~/.claude/daily', '~/notes/repair-backups/x', self.tmp + '/daily', self.tmp, '~', '/'):
            with self.subTest(out=out), self.assertRaises(machine_file.MachineFileError):
                self.tmp_cfg(daily={'outDir': out})
        # The home folder or one above it: the must-keep paths in the home refuse it too, so they are put aside
        # here to show this check refuses it on its own.
        with mock.patch.object(self.c.config, 'must_keep_match', lambda patterns, path: None), \
                mock.patch.object(self.c.config, 'MUST_KEEP_NAMES', ()):
            for out in (self.home, os.path.dirname(self.home), '/'):
                with self.subTest(out=out), self.assertRaises(machine_file.MachineFileError):
                    self.c.config.Config({'daily': {'outDir': out}, 'logFile': self.path('state', 'cleaner.log')},
                                         home=self.home)
        self.c.config.Config({'daily': {'outDir': '~/.local/state/x'}, 'logFile': self.path('state', 'cleaner.log')},
                             home=self.home)
        for bad in ({'mode': 'delete'}, {'oldTimers': ['old.service']}, {'oldTimers': ['../x.timer']},
                    {'keepDays': 0}, {'what': 1}, {'wholeRunWindow': 'bad'}, {'wholeRunWindow': '01:00-01:00'},
                    {'wholeRunWindow': '24:00-05:00'}, {'wholeRunWindow': '1:00-5:00'},
                    {'wholeRunWindow': '01:00-05:60'}, {'wholeRunWindow': 123}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.tmp_cfg(daily=bad)

    def test_whole_run_window_runs_once_per_day_on_healthy_disk_and_skips_outside(self):
        """#3053: healthy disk inside wholeRunWindow runs whole once; a second start the same day does not; outside
        the window it does not; next day runs again; compare mode never deletes."""
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'], window='01:00-05:00')
        before = self.old_dir('job-before')
        code, lines = self.daily(cfg, at=self.at_hour(0), free=1000, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(before))                              # outside window: nothing deleted
        self.assertIn('nothing to do', lines[-1])
        self.assertFalse(os.path.exists(self.path('state', 'daily', 'last.json')))

        code, lines = self.daily(cfg, at=self.at_hour(1), free=1000, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(before))                           # first start in window: runs whole
        self.assertIn('inside wholeRunWindow 01:00-05:00 UTC', lines[0])
        self.assertEqual(self.status()['doneDay'], self.today())

        second = self.old_dir('job-second')
        code, lines = self.daily(cfg, at=self.at_hour(2), free=1000, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(second))                              # second start same day: skipped
        self.assertIn('nothing to do', lines[-1])

        code, lines = self.daily(cfg, at=self.at_hour(5), free=1000, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(second))                              # after window: skipped

        code, lines = self.daily(cfg, at=self.at_hour(1) + fx.DAY, free=1000, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(second))                           # next UTC day in window: runs once

        compare_cfg = self.daily_cfg('compare', ['old-retention.timer'], window='01:00-05:00')
        keep = self.old_dir('job-compare')
        code, lines = self.daily(compare_cfg, at=self.at_hour(1) + 2 * fx.DAY, free=1000, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(keep))
        self.assertIn('compare mode deletes nothing', lines[-1])

    def test_whole_run_window_stopped_early_goes_on_and_finishes_the_day(self):
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'], window='01:00-05:00')
        first, second = self.old_dir('job-1'), self.old_dir('job-2')
        code, lines = self.daily(cfg, at=self.at_hour(1), free=1000, hourly=True, budget=self.budget(1))
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(first))
        self.assertTrue(os.path.isdir(second))
        self.assertNotIn('doneDay', self.status())
        self.assertEqual(self.status()['stoppedEarly'], {'left': 1, 'deleted': 1})

        # A busy queue must leave both the pending work and the retry count alone, even past the window.
        pending = self.status()
        for hour in (2, 5):
            busy = mock.Mock(return_value=0)
            code, lines = self.daily(cfg, at=self.at_hour(hour), hourly=True, queue=busy)
            self.assertEqual(code, 0, lines)
            busy.assert_called_once()
            self.assertTrue(os.path.isdir(second))
            self.assertEqual(self.status(), pending)

        def admitted(say, memory):
            return self.c.daily.queue_run(say, memory, env={'FORK_CLEANER_QUEUED': '1'},
                                          heavy_bin=self.systemctl, heavy_config=self.units)

        # An older cleaner stopped again outside the window. Its timestamp only dates the retry.
        remaining = self.old_dir('job-extra')
        code, lines = self.daily(cfg, at=self.at_hour(6), hourly=True, queue=admitted, budget=self.budget(1))
        self.assertEqual(code, 0, lines)
        pending = self.status()
        pending.pop('scheduled')
        self.c.daily.write_status(cfg, pending)
        busy = mock.Mock(return_value=0)
        self.assertEqual(self.daily(cfg, at=self.at_hour(7), hourly=True, queue=busy)[0], 0)
        busy.assert_called_once()
        self.assertEqual(self.status(), pending)
        self.assertTrue(os.path.isdir(remaining))

        code, lines = self.daily(cfg, at=self.at_hour(8), hourly=True, queue=admitted)
        self.assertEqual(code, 0, lines)
        self.assertIn('stopped early (1 left): goes on', lines[0])
        self.assertFalse(os.path.lexists(second))
        self.assertFalse(os.path.lexists(remaining))
        self.assertEqual(self.status()['doneDay'], self.today())

        third = self.old_dir('job-3')
        code, lines = self.daily(cfg, at=self.at_hour(9), hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(third))
        self.assertIn('nothing to do', lines[-1])

        # Emergencies and manual runs still run directly.
        fourth = self.old_dir('job-4')
        code, lines = self.daily(cfg, at=self.at_hour(1) + fx.DAY, hourly=True, budget=self.budget(1))
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(fourth))
        queue = mock.Mock(return_value=0)
        code, lines = self.daily(cfg, at=self.at_hour(2) + fx.DAY, hourly=True, free=1, queue=queue)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(fourth))
        self.assertEqual(self.daily(cfg, at=self.at_hour(3) + fx.DAY, queue=queue)[0], 0)
        for day, hourly, free in ((2, False, 1000), (3, True, 1)):
            self.old_dir('job-5')
            last = self.old_dir('job-6')
            at = self.at_hour(1) + day * fx.DAY
            code, lines = self.daily(cfg, at=at, hourly=hourly, free=free, budget=self.budget(1), queue=queue)
            self.assertEqual(code, 0, lines)
            self.assertIs(self.status()['scheduled'], False)
            self.assertEqual(self.daily(cfg, at=at + fx.HOUR, hourly=True, queue=queue)[0], 0)
            self.assertFalse(os.path.lexists(last))
        queue.assert_not_called()

    def test_whole_run_window_missing_unreadable_or_old_status_file(self):
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'], window='01:00-05:00')
        status_path = self.path('state', 'daily', 'last.json')
        at = self.at_hour(1)
        today_stamp = time.strftime('%Y-%m-%dT01:30:00Z', time.gmtime(at))
        yesterday_stamp = time.strftime('%Y-%m-%dT01:30:00Z', time.gmtime(at - fx.DAY))

        for name, content in (('missing', None), ('unreadable', '{broken json'), ('empty', '{}'),
                              ('yesterday', json.dumps({'version': 1, 'at': yesterday_stamp, 'mode': 'run', 'exit': 0})),
                              ('compare-today', json.dumps({'version': 1, 'at': today_stamp, 'mode': 'compare', 'exit': 0}))):
            with self.subTest(status=name):
                if content is None:
                    if os.path.exists(status_path):
                        os.unlink(status_path)
                else:
                    self.file(status_path, content)
                job = self.old_dir(f'job-{name}')
                code, lines = self.daily(cfg, at=at, free=1000, hourly=True)
                self.assertEqual(code, 0, lines)
                self.assertFalse(os.path.lexists(job))

        # An older status file (without day/doneDay) showing a complete run today counts as done.
        self.file(status_path, json.dumps({'version': 1, 'at': today_stamp, 'mode': 'run', 'exit': 0, 'summary': 'ok',
                                           'unread': []}))
        keep = self.old_dir('job-old-done')
        code, lines = self.daily(cfg, at=self.at_hour(2), free=1000, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(keep))
        self.assertIn('nothing to do', lines[-1])

    def test_whole_run_window_retries_failure_at_most_once_then_waits_until_tomorrow(self):
        self.set_units({'old-retention.timer': ['enabled', 'active']})
        cfg = self.daily_cfg('run', ['old-retention.timer'], window='01:00-05:00')
        sent = []

        def tick(hour, free=1000):
            at = self.at_hour(hour)
            lines, memory = [], self.c.daily.Memory()

            def job(tell):
                code, said = self.daily(cfg, at=at, free=free, hourly=True, memory=memory)
                for line in said:
                    tell(line)
                return code
            code = self.c.daily.alerting(job, lines.append, send=lambda text: (sent.append(text), (True, ''))[1],
                                         memory=memory, now=lambda: at)
            return code, lines

        self.assertEqual(tick(1)[0], 2)                                     # try 1: fails and alerts
        self.assertEqual(self.status()['failedTries'], 1)
        self.assertEqual(len(sent), 1)

        code, lines = tick(2)                                               # try 2: at most one retry
        self.assertEqual(code, 2, lines)
        self.assertIn('retry 2 of 2', lines[0])
        self.assertEqual(self.status()['failedTries'], 2)
        self.assertEqual(len(sent), 1)                                      # same alert not sent again

        calls_before = len(self.calls(self.units))
        code, lines = tick(3)                                               # try 3: skipped, no full read
        self.assertEqual(code, 0, lines)
        self.assertIn('already failed 2 times', lines[-1])
        self.assertEqual(len(self.calls(self.units)), calls_before)
        self.assertTrue(os.path.isfile(self.path('state', 'daily', 'last-alert.json')))

        # Low disk still runs even after the healthy-disk failure cap.
        self.assertEqual(tick(4, free=1)[0], 2)
        self.assertGreater(len(self.calls(self.units)), calls_before)

        # Next day in the window tries again and succeeds once fixed.
        self.set_units(OFF)
        job = self.old_dir('job-next-day')
        code, lines = tick(1 + 24)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(job))
        self.assertNotIn('failedTries', self.status())

    def test_whole_run_window_crossing_midnight_and_clock_crossing_midnight_during_run(self):
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'], window='23:00-03:00')
        base = self.now // fx.DAY * fx.DAY                                  # 00:00 UTC today

        # 23:30 UTC on day 0 starts the window; even if the clock passes midnight during the run, day is day 0.
        first = self.old_dir('job-night-1')
        code, lines = self.daily(cfg, at=base + 23.5 * fx.HOUR, free=1000, hourly=True)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(first))
        day0 = time.strftime('%Y-%m-%d', time.gmtime(base))
        self.assertEqual((self.status()['day'], self.status()['doneDay']), (day0, day0))

        # 00:30 and 02:30 UTC on day 1 are still inside day 0's 23:00-03:00 window -> do not run again.
        second = self.old_dir('job-night-2')
        for offset in (24.5, 26.5):
            code, lines = self.daily(cfg, at=base + offset * fx.HOUR, free=1000, hourly=True)
            self.assertEqual(code, 0, lines)
            self.assertTrue(os.path.isdir(second))
            self.assertIn('nothing to do', lines[-1])

        # A stop at 23:30 UTC on day 1 can resume after midnight.
        third = self.old_dir('job-night-3')
        code, lines = self.daily(cfg, at=base + (24 + 23.5) * fx.HOUR, free=1000, hourly=True, budget=self.budget(1))
        self.assertEqual(code, 0, lines)
        self.assertEqual(sum(os.path.exists(p) for p in (second, third)), 1)
        # A stop saved before the queue flag was introduced still belongs to this window.
        prior = self.status()
        prior.pop('scheduled', None)
        self.c.daily.write_status(cfg, prior)
        busy = mock.Mock(return_value=0)
        code, lines = self.daily(cfg, at=base + (48 + 0.5) * fx.HOUR, hourly=True, queue=busy)
        self.assertEqual(code, 0, lines)
        busy.assert_called_once()
        self.assertEqual(self.status(), prior)
        # A report interrupted after midnight leaves a continuation for the same window, even past its end.
        with self.assertRaises(KeyboardInterrupt):
            self.daily(cfg, at=base + (48 + 1.5) * fx.HOUR, hourly=True, budget=self.budget(0),
                       report=mock.Mock(side_effect=KeyboardInterrupt))
        self.assertTrue(self.status()['scheduled'])
        day1 = time.strftime('%Y-%m-%d', time.gmtime(base + fx.DAY))
        self.assertEqual(self.status()['day'], day1)
        refused = self.at_hour(48 + 4)
        self.set_units({'old-retention.timer': ['enabled', 'active']})
        self.assertEqual(self.daily(cfg, at=refused)[0], 2)
        self.assertEqual(self.status()['at'], time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(refused)))
        self.assertEqual(self.status()['day'], day1)
        self.set_units(OFF)
        queue = mock.Mock(return_value=None)
        code, lines = self.daily(cfg, at=self.at_hour(48 + 5), hourly=True, queue=queue)
        self.assertEqual(code, 0, lines)
        queue.assert_called_once()
        self.assertIn('stopped early (1 left): goes on', lines[0])
        self.assertFalse(os.path.lexists(second) or os.path.lexists(third))
        self.assertEqual(self.status()['doneDay'], day1)

        # Finishing after the window must not consume the next one.
        fourth = self.old_dir('job-night-4')
        queue.reset_mock()
        code, lines = self.daily(cfg, at=self.at_hour(48 + 23), hourly=True, queue=queue)
        self.assertEqual(code, 0, lines)
        queue.assert_called_once()
        self.assertFalse(os.path.lexists(fourth))

    def test_legacy_retry_after_midnight_cannot_finish_the_upcoming_window(self):
        cfg = self.daily_cfg('run', [], window='23:00-03:00')
        yesterday = time.strftime('%Y-%m-%d', time.gmtime(self.now - fx.DAY))
        jobs = [self.old_dir(f'job-{i}') for i in range(3)]
        for hour, left in ((1, 2), (3, 1)):
            code, lines = self.daily(cfg, at=self.at_hour(hour), hourly=True, budget=self.budget(1))
            self.assertEqual(code, 0, lines)
            self.assertEqual(self.status()['day'], yesterday)
            self.assertEqual(self.status()['stoppedEarly'], {'left': left, 'deleted': 1})
            # The old writer had no origin and recomputed day at each stop, even outside the window.
            legacy = self.status()
            legacy.pop('scheduled')
            legacy['day'] = yesterday if hour == 1 else self.today()
            self.c.daily.write_status(cfg, legacy)

        queue = mock.Mock(return_value=None)
        code, lines = self.daily(cfg, at=self.at_hour(5), hourly=True, queue=queue)
        self.assertEqual(code, 0, lines)
        queue.assert_called_once()
        self.assertFalse(any(map(os.path.exists, jobs)))
        self.assertEqual(self.status()['doneDay'], yesterday)
        job = self.old_dir('job-next')
        queue.reset_mock()
        self.assertEqual(self.daily(cfg, at=self.at_hour(23), hourly=True, queue=queue)[0], 0)
        queue.assert_called_once()
        self.assertFalse(os.path.exists(job))
        self.assertEqual(self.status()['doneDay'], self.today())

    def test_overnight_deferrals_and_a_refusal_keep_the_pending_window(self):
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'], window='23:00-03:00')
        jobs = [self.old_dir(f'job-{i}') for i in range(3)]
        self.assertEqual(self.daily(cfg, at=self.at_hour(-1), hourly=True, budget=self.budget(1))[0], 0)
        pending = self.status()
        yesterday = time.strftime('%Y-%m-%d', time.gmtime(self.now - fx.DAY))
        self.assertEqual(pending['day'], yesterday)
        self.assertEqual(pending['stoppedEarly'], {'left': 2, 'deleted': 1})
        for hour in (0, 1, 2, 3):
            busy = mock.Mock(return_value=0)
            self.assertEqual(self.daily(cfg, at=self.at_hour(hour), hourly=True, queue=busy)[0], 0)
            busy.assert_called_once()
            self.assertEqual(self.status(), pending)
            self.assertEqual(sum(map(os.path.exists, jobs)), 2)

        self.set_units({'old-retention.timer': ['enabled', 'active']})
        queue = mock.Mock(return_value=None)
        self.assertEqual(self.daily(cfg, at=self.at_hour(3), queue=queue)[0], 2)
        queue.assert_not_called()
        refused = self.status()
        self.assertEqual(refused['day'], yesterday)
        self.assertIs(refused['scheduled'], True)
        self.assertEqual(refused['stoppedEarly'], pending['stoppedEarly'])
        self.assertNotIn('failedTries', refused)
        self.set_units(OFF)
        code, lines = self.daily(cfg, at=self.at_hour(4), hourly=True, queue=queue)
        self.assertEqual(code, 0, lines)
        queue.assert_called_once()
        self.assertFalse(any(map(os.path.exists, jobs)))
        self.assertEqual(self.status()['doneDay'], yesterday)

        # Even if admission never came, the next window starts fresh at exactly 23:00.
        self.c.daily.write_status(cfg, refused)
        job = self.old_dir('job-next')
        queue.reset_mock()
        start = self.at_hour(23) - fx.HOUR // 2
        self.assertEqual(self.daily(cfg, at=start, hourly=True, queue=queue)[0], 0)
        queue.assert_called_once()
        self.assertFalse(os.path.exists(job))
        self.assertEqual(self.status()['doneDay'], self.today())

        # A stale stop alone cannot trigger an out-of-window run the following morning.
        self.c.daily.write_status(cfg, refused)
        queue.reset_mock()
        self.assertEqual(self.daily(cfg, at=self.at_hour(24 + 4), hourly=True, queue=queue)[0], 0)
        queue.assert_not_called()
        self.assertEqual(self.status(), refused)

    def test_whole_run_window_uses_heavy_queue_when_configured(self):
        self.set_units(OFF)
        cfg = self.daily_cfg('run', ['old-retention.timer'], window='01:00-05:00')
        heavy_cfg = self.file(self.path('heavy-config.json'), '{"slice": "heavy.slice"}\n')
        stub_heavy = '''#!{python} -I
import json, os, sys
with open({state!r}) as f:
    state = json.load(f)
with open({state!r} + '.calls', 'a') as f:
    f.write(json.dumps({{'argv': sys.argv[1:], 'queued': os.environ.get('FORK_CLEANER_QUEUED')}}) + '\\n')
for line in state.get('stderr', []):
    sys.stderr.write(line + '\\n')
for line in state.get('stdout', []):
    sys.stdout.write(line + '\\n')
sys.exit(state.get('code', 0))
'''
        heavy_bin, heavy_state = self.stub('heavy', stub_heavy, {'code': 0, 'stdout': ['fork-cleaner daily (run): done']})
        at = self.at_hour(1)

        def queue(say, memory, env=None):
            return self.c.daily.queue_run(say, memory, heavy_bin=heavy_bin, heavy_config=heavy_cfg,
                                          cleaner_bin=self.path('fake-cleaner'), env=env if env is not None else {})

        # When heavy is configured and not already in a heavy scope, scheduled whole run delegates to heavy.
        job = self.old_dir('job-queued')
        code, lines = self.daily(cfg, at=at, free=1000, hourly=True, queue=queue)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(job))                                 # stub heavy ran instead of local delete
        [call] = self.calls(heavy_state)
        self.assertEqual(call['queued'], '1')
        self.assertEqual(call['argv'][:6], ['--kind', 'server.cleaner', '--mb', '512', '--wait', '300'])
        self.assertEqual(call['argv'][-2:], ['daily', '--hourly'])

        # Exit 76 with heavy's wait-timeout line is not a failure: returns 0, keeps last-alert, no status written.
        with open(heavy_state, 'w') as f:
            json.dump({'code': 76, 'stderr': ['heavy: gave up after waiting 300s']}, f)
        mem = self.c.daily.Memory()
        code, lines = self.daily(cfg, at=at, free=1000, hourly=True, memory=mem, queue=queue)
        self.assertEqual(code, 0, lines)
        self.assertFalse(mem.ran)
        self.assertIn('machine busy', lines[-1])
        self.assertFalse(os.path.exists(self.path('state', 'daily', 'last.json')))

        # Failed child through heavy puts stdout summary last (after heavy's stderr wait line) for alerting.
        with open(heavy_state, 'w') as f:
            json.dump({'code': 1, 'stderr': ['heavy: waiting for room'],
                       'stdout': ['fork-cleaner daily (run): exit 1: something failed']}, f)
        code, lines = self.daily(cfg, at=at, free=1000, hourly=True, queue=queue)
        self.assertEqual(code, 1, lines)
        self.assertEqual(lines[-1], 'fork-cleaner daily (run): exit 1: something failed')

        # Already inside HEAVY_SCOPE: runs directly without calling heavy again.
        calls_before = len(self.calls(heavy_state))
        code, lines = self.daily(cfg, at=at, free=1000, hourly=True,
                                 queue=lambda say, memory: queue(say, memory, env={'HEAVY_SCOPE': 'heavy-x.scope'}))
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(job))
        self.assertEqual(len(self.calls(heavy_state)), calls_before)

        # Missing heavy binary or config: runs directly without heavy.
        job2 = self.old_dir('job-no-heavy')
        code, lines = self.daily(
            cfg, at=at + fx.DAY, free=1000, hourly=True,
            queue=lambda say, memory: self.c.daily.queue_run(say, memory, heavy_bin=self.path('missing-heavy'),
                                                             heavy_config=heavy_cfg, env={}))
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(job2))


class Compare(Case):
    def test_new_only_is_a_bug_until_explained(self):
        both, new = self.old_dir('job-1'), self.old_dir('job-2')
        fresh, busy = self.old_dir('fresh', days=1), self.old_dir('busy')
        self.busy.add(busy)
        self.set_old([f'2026-01-01T00:00:00Z would delete {both} (1.0 MB, tmp: old)',
                      f'2026-01-01T00:00:00Z would delete {fresh} (1.0 MB, tmp: old)',
                      f'2026-01-01T00:00:00Z would delete {busy} (1.0 MB, tmp: old)',
                      '2026-01-01T00:00:00Z would delete 3 Gradle cache entries in /x (2.0 MB, gradle: cap)',
                      f'2026-01-01T00:00:00Z kept {new} (referenced)'])
        cfg = self.daily_cfg(sources=[self.source()])
        lines = []
        code = self.c.compare.compare(cfg, self.facts(cfg), lines.append)
        self.assertEqual(code, 3, lines)
        text = '\n'.join(lines)
        self.assertIn('new only (a bug until explained): 1', text)
        self.assertIn(f'  {new} (tmp: ', text)
        self.assertIn('old only (fork-cleaner keeps it): 2', text)
        self.assertIn(f'  {busy} [old-retention] (tmp: in use', text)
        self.assertIn(f'  {fresh} [old-retention] (no kept line: no rule of fork-cleaner takes it, or it is too new for one)', text)
        self.assertIn('both: 1', text)
        self.assertTrue(all(os.path.isdir(p) for p in (both, new, fresh, busy)))    # a compare deletes nothing

    def test_what_fork_cleaner_deletes_inside_an_old_folder_is_both(self):
        job = self.old_dir('job-1')
        self.set_old([f'x would delete {self.tmp} (1.0 MB, tmp: old)'])      # the old tool deletes all of it
        cfg = self.daily_cfg(sources=[self.source()])
        lines = []
        self.assertEqual(self.c.compare.compare(cfg, self.facts(cfg), lines.append), 0, lines)
        self.assertIn('both: 1', lines)
        self.assertIn('new only (a bug until explained): 0', lines)
        self.assertIn(f'  {self.tmp} [old-retention] (deletes more: fork-cleaner only {job} in it)', lines)

    def test_a_folder_holding_what_an_old_tool_deletes_is_new_only(self):
        """The old tool deletes /x/data.bin, fork-cleaner all of /x: the rest of /x is deleted only by the cleaner."""
        job = self.old_dir('job-1')
        self.set_old([f'x would delete {job}/data.bin (1.0 MB, tmp: old)'])
        cfg = self.daily_cfg(sources=[self.source()])
        lines = []
        self.assertEqual(self.c.compare.compare(cfg, self.facts(cfg), lines.append), 3, lines)
        self.assertIn('new only (a bug until explained): 1', lines)
        self.assertIn(f'  {job} (tmp: not changed for 30 days (*: 7 days); deletes more: the old tools only {job}/data.bin in it)', lines)
        self.assertIn('both: 0', lines)
        self.assertIn('old only (fork-cleaner keeps it): 0', lines)

    def test_a_source_that_fails_makes_it_incomplete(self):
        job = self.old_dir('job-1')
        self.set_old([f'x would delete {job} (1.0 MB, tmp: old)'], code=1)
        broken = {'name': 'missing', 'command': [self.path('no-such-tool')], 'pattern': OLD_PATTERN}
        cfg = self.daily_cfg(sources=[self.source(), broken])
        lines = []
        self.assertEqual(self.c.compare.compare(cfg, self.facts(cfg), lines.append), 1, lines)
        self.assertIn('incomplete: old-retention: exit 1', lines)
        self.assertTrue(any(line.startswith('incomplete: missing: could not run') for line in lines), lines)
        self.assertIn('both: 1', lines)                                     # what it printed still counts

    def test_bad_sources_are_refused(self):
        good = self.source()
        for bad in ({**good, 'command': ['relative/tool']}, {**good, 'command': []}, {**good, 'pattern': '(a)(b)'},
                    {**good, 'pattern': 'no group'}, {**good, 'pattern': '('}, {**good, 'name': '../x'},
                    {'name': 'x', 'command': [self.old]}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.daily_cfg(sources=[bad])
        with self.assertRaises(machine_file.MachineFileError):
            self.daily_cfg(sources=[good, good])


class Command(Case):
    def test_the_example_machine_file_section_loads(self):
        with open(os.path.join(fx.COMMON, 'machine.example.json')) as f:
            section = json.load(f)['cleaner']
        self.assertEqual(section['tmp']['root'], '/tmp')
        section['tmp']['root'] = self.tmp           # the test's home is inside /tmp, which no root may hold
        # The same for agent scratch's default root, /tmp/claude-<uid>, the temp folder of some agents (#624).
        self.assertNotIn('root', section['agentScratch'])
        section['agentScratch']['root'] = self.mkdir('scratch-root')
        cfg = self.c.config.Config(section, home=self.home)
        self.assertEqual(cfg.daily_mode, 'compare')
        self.assertEqual([s.name for s in cfg.sources], ['example-retention'])
        self.assertEqual(cfg.sources[0].pattern.search('would remove /x/y (a, b)').group(1), '/x/y')
        # The example turns every rule on (#491), so each rule's keys are shown working together.
        on = {'worktrees': bool(cfg.repos) and all(r.merged_branches for r in cfg.repos), 'docker': cfg.docker_enabled,
              'tmp': bool(cfg.tmp_patterns), 'agent-scratch': cfg.scratch_enabled,
              'compress-cold': bool(cfg.cold_folders), 'dedupe': bool(cfg.dedupe_folders),
              'idle': bool(cfg.idle_folders), 'clones': bool(cfg.clone_roots), 'pack-backups': bool(cfg.backup_folder),
              'checkpoints': bool(cfg.checkpoint_repos), 'work-folders': bool(cfg.work_roots)}
        self.assertEqual(set(on), set(self.c.rules.RULES), 'a new rule: add it to the example machine file and here')
        self.assertEqual([rule for rule, yes in on.items() if not yes], [])

    def test_the_kit_list_names_every_rule(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'README.md')) as f:
            text = f.read()
        self.assertEqual([rule for rule in self.c.rules.RULES if f'`{rule}`' not in text], [])

    def test_the_commands_read_the_machine_file(self):
        path = self.path('machine.json')
        self.old_dir('job-1')
        with open(path, 'w') as f:
            json.dump({'version': 1, 'cleaner': {**self.section, 'tmp': {'root': self.tmp, 'patterns': {'*': 7}},
                                                 'daily': {'outDir': self.path('state', 'daily'),
                                                           'compare': [self.source()]}}}, f)
        lines = []
        with mock.patch.object(self.c.config, 'MACHINE_FILE', path), \
                mock.patch.object(self.c.config, 'MACHINE_OWNER', os.getuid()), \
                mock.patch.object(self.c.facts, 'UNIT_DIRS', (self.mkdir('units'),)):
            self.assertEqual(self.c.engine.main(['compare'], say=lines.append), 3)       # job-1: new only
            self.assertIn('new only (a bug until explained): 1', lines)
            self.assertEqual(self.c.engine.main(['daily', 'now'], say=lines.append), 2)
            self.assertEqual(self.c.engine.main(['daily'], say=lines.append), 3)    # by hand: whole
            self.assertEqual(json.loads(self.out('last.json'))['exit'], 3)
            self.assertEqual(self.c.engine.main(['daily', '--hourly'], say=lines.append), 0)   # the timer's start
            self.assertIn('compare mode deletes nothing', lines[-1])
        missing = self.path('no-machine.json')
        with mock.patch.object(self.c.config, 'MACHINE_FILE', missing):
            for command in (['daily'], ['compare']):
                self.assertEqual(self.c.engine.main(command, say=lines.append), 2)       # no machine file: nothing done
        self.assertTrue(os.path.isdir(self.path('tmp', 'job-1')))


# The alert command of the machine file's alert channel: it writes its stdin and the FORK_KIT_ALERT_* names it got.
STUB_ALERT = '''#!{python} -I
import json, os, sys
with open({state!r}) as f:
    state = json.load(f)
with open({state!r} + '.sent', 'a') as f:
    f.write(json.dumps({{'text': sys.stdin.read(), 'env': {{k: v for k, v in os.environ.items()
                                                       if k.startswith('FORK_KIT_ALERT_')}}}}) + '\\n')
sys.exit(state.get('code', 0))
'''


class Alert(Case):
    """The daily timer failed every day for days and nobody heard. Every exit but 0 alerts."""

    def run_job(self, code, said=('step one', 'last line')):
        sent, lines = [], []

        def job(tell):
            for line in said:
                tell(line)
            return code
        got = self.c.daily.alerting(job, lines.append, send=lambda text: (sent.append(text), (True, ''))[1])
        return got, sent, lines

    def test_every_exit_but_0_alerts_with_the_last_line(self):
        self.assertEqual(self.run_job(0)[1], [])
        for code in (1, 2, 3):
            with self.subTest(code=code):
                got, sent, lines = self.run_job(code)
                self.assertEqual(got, code)
                self.assertEqual(sent, [f'fork-cleaner daily exit {code}: last line'])
                self.assertEqual(lines, ['step one', 'last line'])

    def hourly(self, cfg, hour, sent, free=1000, by_hand=False):
        """(exit code, lines) of the timer's start `at_hour(hour)`, inside `alerting` as the command runs it;
        what it sends goes to `sent`."""
        lines, memory = [], self.c.daily.Memory()
        at = self.at_hour(hour)

        def job(tell):
            code, said = self.daily(cfg, at=at, free=free, hourly=not by_hand, memory=memory)
            for line in said:
                tell(line)
            return code
        code = self.c.daily.alerting(job, lines.append, send=lambda text: (sent.append(text), (True, ''))[1],
                                     memory=memory, now=lambda: at)
        return code, lines

    def test_one_lasting_failure_alerts_once_a_day_and_a_new_one_at_once(self):
        """The timer starts it every hour, and a run-mode refusal writes no run file, so every start runs whole and
        fails the same way: one alert, not one an hour. A different failure is news; after a day the same one goes
        again; a start that ends 0 forgets it."""
        self.old_dir('job-1')
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        self.set_units({'old-retention.timer': ['enabled', 'active']})
        sent = []
        for hour in range(5):
            code, lines = self.hourly(cfg, hour, sent, free=1)
            self.assertEqual(code, 2, lines)
        self.assertEqual(len(sent), 1, sent)
        self.assertIn('refuses to delete while an old timer is on', sent[0])
        self.assertIn('alert not sent again: the same one went at', lines[-1])
        self.assertTrue(os.path.isfile(self.path('state', 'daily', 'last-alert.json')))
        self.set_units({'fail': True})                                      # another failure: sent at once
        self.assertEqual(self.hourly(cfg, 5, sent, free=1)[0], 2)
        self.assertEqual(len(sent), 2, sent)
        self.assertIn('cannot tell whether the old timers are on', sent[1])
        self.assertEqual(self.hourly(cfg, 6, sent, free=1)[0], 2)
        self.assertEqual(len(sent), 2, sent)
        self.assertEqual(self.hourly(cfg, 6 + 24, sent, free=1)[0], 2)               # a day later: once more
        self.assertEqual(len(sent), 3, sent)
        self.set_units(OFF)                                                 # it works: the file goes
        self.assertEqual(self.hourly(cfg, 31, sent, free=1)[0], 0)
        self.assertFalse(os.path.lexists(self.path('state', 'daily', 'last-alert.json')))
        self.set_units({'fail': True})                                      # the same failure again: news again
        self.assertEqual(self.hourly(cfg, 32, sent, by_hand=True)[0], 2)
        self.assertEqual(len(sent), 4, sent)
        self.assertEqual(sent[3], sent[2])

    def test_a_low_disk_that_keeps_failing_alerts_once(self):
        """Run mode on a low disk starts again every hour; a failure that stays (here a half-deleted entry the rule
        no longer takes) ends each start 1 with the same words, but another file name of the day: one alert. An
        hourly start with nothing to do (the disk not low) is no success and forgets nothing."""
        cfg = self.daily_cfg('run', ['old-retention.timer'])
        self.set_units(OFF)
        young = self.mkdir('tmp', 'job-young')
        os.makedirs(os.path.dirname(cfg.journal_file), exist_ok=True)
        with open(cfg.journal_file, 'w') as f:
            f.write(json.dumps({'kind': 'path', 'path': young, 'rule': 'tmp', 'at': '2026-01-01T00:00:00Z'}) + '\n')
        sent = []
        for hour, free in ((0, 1000), (1, 10), (2, 1000), (3, 10), (4, 10)):
            code, lines = self.hourly(cfg, hour, sent, free=free)
            self.assertEqual(code, 0 if free == 1000 else 1, lines)
        self.assertTrue(os.path.isdir(young))
        self.assertTrue(os.path.exists(self.path('state', 'daily', f'run-{self.today()}.3.txt')))
        self.assertFalse(os.path.exists(self.path('state', 'daily', f'run-{self.today()}.4.txt')))
        self.assertEqual(len(sent), 1, sent)
        self.assertIn('exit 1: something failed', sent[0])

    def test_an_alert_that_cannot_be_sent_is_a_line_and_no_other_exit_code(self):
        lines = []
        got = self.c.daily.alerting(lambda tell: 2, lines.append, send=lambda text: (False, 'no channel'))
        self.assertEqual((got, lines), (2, ['fork-cleaner daily: alert not sent: no channel']))

    def machine(self, alert=None, cleaner=None):
        path = self.path('machine.json')
        body = {'version': 1, 'cleaner': cleaner if cleaner is not None else {}}
        if alert is not None:
            body['alert'] = alert
        with open(path, 'w') as f:
            json.dump(body, f)
        return path

    def main_daily(self, path):
        lines = []
        with mock.patch.object(self.c.config, 'MACHINE_FILE', path), \
                mock.patch.object(self.c.config, 'MACHINE_OWNER', os.getuid()):
            code = self.c.engine.main(['daily'], say=lines.append)
        return code, lines

    def test_the_command_sends_through_the_machine_files_channel_a_bad_cleaner_section_too(self):
        command, state = self.stub('alert', STUB_ALERT, {})
        code, lines = self.main_daily(self.machine({'command': [command]}, {'nonsense': 1}))
        self.assertEqual(code, 2)
        [sent] = [json.loads(line) for line in read(state + '.sent').splitlines()]
        self.assertTrue(sent['text'].startswith('fork-cleaner daily exit 2: fork-cleaner: '), sent['text'])
        self.assertIn("unknown key 'nonsense'", sent['text'])
        self.assertEqual((sent['env']['FORK_KIT_ALERT_KIT'], sent['env']['FORK_KIT_ALERT_EVENT']),
                         ('cleaner', 'daily-failed'))
        self.assertFalse(any('alert not sent' in line for line in lines), lines)

    def test_no_channel_or_a_failing_command_is_said_and_changes_no_code(self):
        code, lines = self.main_daily(self.machine(None, {'nonsense': 1}))
        self.assertEqual(code, 2)
        self.assertIn('fork-cleaner daily: alert not sent: no alert channel in the machine file (journal only)', lines)
        command, state = self.stub('alert', STUB_ALERT, {'code': 4})
        code, lines = self.main_daily(self.machine({'command': [command]}, {'nonsense': 1}))
        self.assertEqual(code, 2)
        self.assertIn('fork-cleaner daily: alert not sent: the alert command exited 4', lines)

    def test_a_crash_alerts_and_still_ends_the_run_as_a_crash(self):
        sent, lines = [], []

        def job(tell):
            tell('step one')
            raise KeyError('cfg')
        with self.assertRaises(KeyError):
            self.c.daily.alerting(job, lines.append, send=lambda text: (sent.append(text), (True, ''))[1])
        self.assertEqual(sent, ["fork-cleaner daily crashed: KeyError: 'cfg'"])
        with self.assertRaises(KeyError):                            # an alert that fails too: the crash wins
            self.c.daily.alerting(job, lines.append, send=lambda text: (False, 'exit 4'))
        self.assertEqual(lines[-1], 'fork-cleaner daily: alert not sent: exit 4')

    def test_a_send_that_raises_never_hides_the_runs_code(self):
        lines = []

        def send(text):
            raise RuntimeError('broken sender')
        self.assertEqual(self.c.daily.alerting(lambda tell: 1, lines.append, send=send), 1)
        self.assertEqual(lines, ['fork-cleaner daily: alert not sent: RuntimeError: broken sender'])

    def test_failing_every_day_alerts_once_a_run_and_the_unit_stays_failed(self):
        command, state = self.stub('alert', STUB_ALERT, {'code': 4})
        path = self.machine({'command': [command]}, {'nonsense': 1})
        for _ in range(3):                                           # three days: one alert a day, each failed
            self.assertEqual(self.main_daily(path)[0], 2)
        self.assertEqual(len(read(state + '.sent').splitlines()), 3)

    def test_a_failed_daily_run_sends_one_alert_and_still_writes_its_status(self):
        """The daily command has one alert path (`alerting`): a failed run, a crash too, sends exactly one alert,
        and the run still writes last.json for the gardener's cleaner-daily check."""
        command, state = self.stub('alert', STUB_ALERT, {})
        self.old_dir('job-1')
        self.set_old([], code=5)                                     # the old tool fails: the compare is incomplete
        path = self.machine({'command': [command]},
                            {**self.section, 'tmp': {'root': self.tmp, 'patterns': {'*': 7}},
                             'daily': {'outDir': self.path('state', 'daily'), 'compare': [self.source()]}})
        with mock.patch.object(self.c.facts, 'UNIT_DIRS', (self.mkdir('units'),)):
            code, lines = self.main_daily(path)
        self.assertEqual(code, 1, lines)
        status = json.loads(self.out('last.json'))
        self.assertEqual((status['exit'], status['mode']), (1, 'compare'))
        self.assertEqual([json.loads(line)['text'] for line in read(state + '.sent').splitlines()],
                         [f'fork-cleaner daily exit 1: {status["summary"]}'])
        self.assertFalse(any('alert' in line for line in lines), lines)
        os.unlink(state + '.sent')
        os.unlink(self.path('state', 'daily', 'last.json'))
        with mock.patch.object(self.c.facts, 'UNIT_DIRS', (self.mkdir('units-2'),)), \
                mock.patch.object(self.c.engine, 'execute', side_effect=RuntimeError('a bug in a rule')), \
                self.assertRaises(RuntimeError):
            self.main_daily(path)
        status = json.loads(self.out('last.json'))
        self.assertEqual(status['exit'], 1)
        self.assertIn('RuntimeError', status['summary'])
        self.assertEqual([json.loads(line)['text'] for line in read(state + '.sent').splitlines()],
                         ['fork-cleaner daily crashed: RuntimeError: a bug in a rule'])

    def test_the_command_alerts_once_for_one_lasting_failure(self):
        """The command keeps the last alert in outDir: the same failure twice (the second run writes plan-<day>.2.txt
        and compare-<day>.2.txt, the same words otherwise) sends one alert and says why the second is not sent."""
        command, state = self.stub('alert', STUB_ALERT, {})
        self.old_dir('job-1')
        self.set_old([], code=5)
        path = self.machine({'command': [command]},
                            {**self.section, 'tmp': {'root': self.tmp, 'patterns': {'*': 7}},
                             'daily': {'outDir': self.path('state', 'daily'), 'compare': [self.source()]}})
        for n in (1, 2):
            with mock.patch.object(self.c.facts, 'UNIT_DIRS', (self.mkdir(f'units-{n}'),)):
                code, lines = self.main_daily(path)
            self.assertEqual(code, 1, lines)
        self.assertEqual(len(read(state + '.sent').splitlines()), 1)
        self.assertIn('alert not sent again', lines[-1])
        self.assertTrue(os.path.exists(self.path('state', 'daily', f'plan-{self.today()}.2.txt')))

    def main_plan(self, path):
        lines = []
        with mock.patch.object(self.c.config, 'MACHINE_FILE', path), \
                mock.patch.object(self.c.config, 'MACHINE_OWNER', os.getuid()):
            code = self.c.engine.main(['plan'], say=lines.append)
        return code, lines

    def test_plan_refuses_while_this_user_cannot_use_the_alert_channel(self):
        command, state = self.stub('alert', STUB_ALERT, {})
        key = self.path('notify.key')
        with open(key, 'w') as f:
            f.write('k')
        os.chmod(key, 0o600)
        path = self.machine({'command': [command], 'readsFiles': [key]})
        code, lines = self.main_plan(path)
        self.assertNotEqual(code, 2, lines)                          # this user can read it: the plan runs
        self.assertFalse(any('alert channel' in line for line in lines), lines)
        os.chmod(key, 0o000)
        if os.access(key, os.R_OK):
            self.skipTest('runs as a user who reads every file')
        code, lines = self.main_plan(path)
        self.assertEqual(code, 2)
        self.assertIn(f'fork-cleaner: alert channel: {key}: this user (uid {os.getuid()}) cannot read it', lines[0])
        self.assertIn('nothing planned', lines[-1])
        code, lines = self.main_plan(self.machine({'command': 'notify'}))     # a broken section is said too
        self.assertEqual(code, 2)
        self.assertIn('MachineFileError', lines[0])
        self.assertFalse(os.path.exists(state + '.sent'))            # a check never sends


EARLY = 'test_a_run_that_runs_out_of_time_stops_cleanly_and_the_next_start_goes_on'
MUTATIONS = {
    'daily: a failed run alerts': ('daily', '    if code != 0:\n        alert(', '    if False:\n        alert(',
                                   Alert, 'test_every_exit_but_0_alerts_with_the_last_line'),
    'daily: the same alert once a day': ('daily', "if last is not None and _same(last['text']) == _same(text) and 0 <= now() - last['at'] < DAY:",
                                         'if False:', Alert, 'test_one_lasting_failure_alerts_once_a_day_and_a_new_one_at_once'),
    'daily: a changed alert is news': ('daily', "_same(last['text']) == _same(text) and", 'True and', Alert,
                                       'test_one_lasting_failure_alerts_once_a_day_and_a_new_one_at_once'),
    'daily: after a day the same alert again': ('daily', "0 <= now() - last['at'] < DAY:", 'True:', Alert,
                                                'test_one_lasting_failure_alerts_once_a_day_and_a_new_one_at_once'),
    'daily: a start that ends 0 forgets the alert': ('daily', '        _remember(memory, None, say)        # it works', '        pass        # it works',
                                                     Alert, 'test_one_lasting_failure_alerts_once_a_day_and_a_new_one_at_once'),
    'daily: nothing to do forgets nothing': ('daily', '                memory.ran = False      # no success', '                pass      # no success',
                                             Alert, 'test_a_low_disk_that_keeps_failing_alerts_once'),
    'daily: the day\'s file names do not count': ('daily', "return DAY_FILE.sub(r'\\1<day>.txt', text)", 'return text', Alert,
                                                'test_a_low_disk_that_keeps_failing_alerts_once'),
    'daily: the command keeps the last alert': ('engine', "say, memory=memory)", 'say)', Alert,
                                                'test_the_command_alerts_once_for_one_lasting_failure'),
    'daily: a failed alert is said': ('daily', "            say(f'fork-cleaner daily: alert not sent: {why}')", '            pass',
                                      Alert, 'test_an_alert_that_cannot_be_sent_is_a_line_and_no_other_exit_code'),
    'daily: the command alerts': ('engine', "        return daily.alerting(lambda tell: _with_config(tell, lambda cfg: daily.daily(cfg, tell, hourly=hourly,\n"
                                            "                                                                                      memory=memory,\n"
                                            "                                                                                      queue=daily.queue_run)),\n"
                                            "                              say, memory=memory)",
                                  "        return _with_config(say, lambda cfg: daily.daily(cfg, say, hourly=hourly))", Alert,
                                  'test_the_command_sends_through_the_machine_files_channel_a_bad_cleaner_section_too'),
    'daily: the alert kit and event': ('daily', "env=channel.environment(KIT, EVENT)", "env=channel.environment('cleaner', 'other')",
                                       Alert, 'test_the_command_sends_through_the_machine_files_channel_a_bad_cleaner_section_too'),
    'daily: a crash alerts': ('daily', "        alert(f'fork-cleaner daily crashed:", "        pass  # (",
                              Alert, 'test_a_crash_alerts_and_still_ends_the_run_as_a_crash'),
    'daily: a raising send is a line': ('daily', '        except Exception as ex:     # noqa: BLE001 - never hides',
                                        '        except ArithmeticError as ex:     # noqa: BLE001 - never hides',
                                        Alert, 'test_a_send_that_raises_never_hides_the_runs_code'),
    'daily: plan checks the alert channel': ('engine', '        if problems:\n            for problem',
                                             '        if False:\n            for problem', Alert, 'test_plan_refuses_while_this_user_cannot_use_the_alert_channel'),
    'daily: a failing alert command': ('daily', "return (True, '') if done.returncode == 0 else", "return (True, '') if True else",
                                       Alert, 'test_no_channel_or_a_failing_command_is_said_and_changes_no_code'),
    'daily: run refuses while an old timer is on': ('daily', '        if on:\n            say(f\'fork-cleaner daily: refuses',
                                                    '        if False:\n            say(f\'fork-cleaner daily: refuses',
                                                    Daily, 'test_run_mode_refuses_while_an_old_timer_is_on'),
    'daily: enabled alone is on': ('daily', 'if enabled not in OFF_ENABLED or active not in OFF_ACTIVE:',
                                   'if active not in OFF_ACTIVE:', Daily, 'test_run_mode_refuses_while_an_old_timer_is_on'),
    'daily: active alone is on': ('daily', 'if enabled not in OFF_ENABLED or active not in OFF_ACTIVE:',
                                  'if enabled not in OFF_ENABLED:', Daily, 'test_run_mode_refuses_while_an_old_timer_is_on'),
    'daily: systemd that cannot answer': ('daily', "    if not answer or '\\n' in answer:\n        raise",
                                          "    if False:\n        raise", Daily, 'test_run_mode_refuses_while_an_old_timer_is_on'),
    'daily: a timer no scope knows is on': ('daily', '        if not states:\n', '        if False:\n', Daily,
                                            'test_run_mode_refuses_while_an_old_timer_is_on'),
    'daily: the system scope is asked': ('daily', "SCOPES = ('--user', '--system')", "SCOPES = ('--user',)", Daily,
                                         'test_run_mode_refuses_while_an_old_timer_is_on'),
    'daily: a running service is on': ('daily', '            elif running not in OFF_ACTIVE:', '            elif False:',
                                       Daily, 'test_run_mode_refuses_while_an_old_timer_is_on'),
    'daily: compare mode never deletes': ('daily', "engine.execute(cfg, facts(cfg), mode == 'run',",
                                          'engine.execute(cfg, facts(cfg), True,', Daily,
                                          'test_compare_mode_plans_reports_and_compares_and_deletes_nothing'),
    'daily: trims only its own names': ('daily', r"DATED = re.compile(r'^(?:plan|run|compare)-(\d{4}-\d\d-\d\d)(?:\.\d+)?\.txt$')",
                                        r"DATED = re.compile(r'^\w+-(\d{4}-\d\d-\d\d)')", Daily,
                                        'test_old_dated_files_are_trimmed_and_nothing_else'),
    'daily: never over a file of the day': ('daily', 'os.link(new, name)', 'os.replace(new, name)', Daily,
                                            'test_a_second_run_the_same_day_never_writes_over_the_first'),
    'daily: new only has its own code': ('daily', 'else NEW_ONLY if NEW_ONLY in codes else 0', 'else 0', Daily,
                                         'test_new_only_is_exit_3_and_a_failure_hides_it'),
    'daily: a failure hides new only': ('daily', 'final = 1 if any(c not in (0, NEW_ONLY) for c in codes) else',
                                        'final = 1 if NEW_ONLY not in codes and any(c not in (0, NEW_ONLY) for c in codes) else',
                                        Daily, 'test_new_only_is_exit_3_and_a_failure_hides_it'),
    'daily: an orphaned worktree is its own state': ('guard', 'gone = None if bare else orphaned_worktree(where)',
                                                     'gone = None', Daily,
                                                     'test_an_orphaned_worktree_in_the_temp_folder_goes_by_age_and_is_no_error'),
    'daily: the out folder not in a root': ('config', "('daily.outDir', daily['outDir'], self.daily_dir)", '', Daily,
                                            'test_the_out_folder_is_never_a_must_keep_path_a_root_or_the_home'),
    'daily: the out folder is not the home or above it': ('config', '        if _holds(self.daily_dir, self.home):',
                                                          '        if False:', Daily,
                                                          'test_the_out_folder_is_never_a_must_keep_path_a_root_or_the_home'),
    'daily: the status file is written': ('daily', '        write_status(cfg, status)', '        pass', Alert,
                                          'test_a_failed_daily_run_sends_one_alert_and_still_writes_its_status'),
    'daily: a crash writes a failed status': ('daily', "    except Exception as ex:         # a bug", "    except ImportError as ex:         # a bug",
                                              Daily, 'test_a_crash_writes_a_failed_status'),
    'daily: an hourly start runs only on a low disk': ('daily', "if cfg.daily_mode != 'run' or (left is not None and left >= cfg.low_free_gb):",
                                                 "if cfg.daily_mode != 'run':", Daily,
                                                 'test_an_hourly_start_runs_only_on_a_low_disk'),
    'daily: a low disk runs': ('daily', '(left is not None and left >= cfg.low_free_gb)', 'True', Daily,
                                     'test_an_hourly_start_runs_only_on_a_low_disk'),
    'daily: the budget stops new deletes': ('engine', 'if really and budget is not None and (budget.left or budget.over()):',
                                            'if False:', Daily, EARLY),
    'daily: the run gets the budget': ('daily', "say=lines.append, budget=budget)", 'say=lines.append)', Daily, EARLY),
    'daily: an early stop goes on at the next hourly start': (
        'daily', 'pending or (None, wday or today, False)', '(None, wday or today, False)', Daily, EARLY),
    'daily: the status says it stopped early': ('daily', "    if budget.left:\n        status['stoppedEarly']",
                                                "    if budget.left:\n        status['stopped']", Daily, EARLY),
    'daily: an early stop writes its status before the report': (
        'daily', '    if budget.left:\n        _early_status(', '    if False:\n        _early_status(', Daily,
        'test_an_early_stop_killed_in_its_report_still_goes_on_at_the_next_start'),
    'daily: stopped early with nothing deleted fails': ('daily', '        if not budget.deleted:\n', '        if False:\n',
                                                        Daily, 'test_a_run_out_of_time_with_nothing_deleted_fails'),
    'daily: a start that deletes nothing keeps the early stop': ('daily', "    elif not budget.finished and cfg.daily_mode == 'run':",
                                                                 "    elif False:", Daily,
                                                                 'test_a_start_that_deletes_nothing_keeps_what_the_early_stop_left'),
    'daily: a whole list finishes the day': ('engine', '        budget.finished = True\n', '        pass\n', Daily, EARLY),
    'daily: a slow plan still deletes': ('engine', 'and (self.deleted > 0 or now >= self.first_end)', '', Daily,
                                         'test_a_slow_plan_still_deletes_something'),
    'daily: the first delete only until its end': ('engine', 'self.deleted > 0 or now >= self.first_end', 'self.deleted > 0',
                                                   Daily, 'test_a_slow_plan_still_deletes_something'),
    'tmp: a left delete stays first': ('rules', "            return judged[at - 1][0] if at else start\n",
                                       "            return after\n", Daily,
                                       'test_a_temp_entry_the_budget_left_comes_first_next_time'),
    'daily: an early stop of another day': ('daily', "str(status.get('at', '')).startswith(today + 'T')", 'True', Daily,
                                            'test_an_old_or_missing_status_file_reads_as_before'),
    'daily: wholeRunWindow runs inside the window': (
        'daily', "if not early and cfg.daily_mode == 'run' and wday is not None:", 'if False:', Daily,
        'test_whole_run_window_runs_once_per_day_on_healthy_disk_and_skips_outside'),
    'daily: wholeRunWindow skips outside the window': ('daily', 'if pos >= length and not', 'if False and not', Daily,
                                                       'test_whole_run_window_runs_once_per_day_on_healthy_disk_and_skips_outside'),
    'daily: wholeRunWindow runs only once per day': ('daily', 'if not done and tries < MAX_WINDOW_TRIES:',
                                                     'if tries < MAX_WINDOW_TRIES:', Daily,
                                                     'test_whole_run_window_runs_once_per_day_on_healthy_disk_and_skips_outside'),
    'daily: wholeRunWindow caps failed retries': ('daily', 'if not done and tries < MAX_WINDOW_TRIES:',
                                                  'if not done:', Daily,
                                                  'test_whole_run_window_retries_failure_at_most_once_then_waits_until_tomorrow'),
    'daily: wholeRunWindow bad value refused': ('config', "if len(parts) != 2 or not all(TIME_RE.match(p) for p in parts) or parts[0] == parts[1]:",
                                                'if False:', Daily,
                                                'test_the_out_folder_is_never_a_must_keep_path_a_root_or_the_home'),
    'daily: wholeRunWindow queues through heavy when configured': ('daily', 'if scheduled and queue is not None:',
                                                                   'if False:', Daily,
                                                                   'test_whole_run_window_uses_heavy_queue_when_configured'),
    'compare: new only has its own code': ('compare', 'else NEW_ONLY if new_only else 0', 'else 0', Compare,
                                           'test_new_only_is_a_bug_until_explained'),
    'compare: a failed source is incomplete': ('compare', 'if done.returncode != 0:', 'if False:', Compare,
                                               'test_a_source_that_fails_makes_it_incomplete'),
    'compare: inside an old folder counts as the same': ('compare', "return path == folder or path.startswith(folder.rstrip('/') + '/')",
                                                         'return path == folder', Compare,
                                                         'test_what_fork_cleaner_deletes_inside_an_old_folder_is_both'),
    'compare: holding an old path is new only': ('compare', 'if _within(path, other)), None)',
                                                 'if _within(path, other) or _within(other, path)), None)', Compare,
                                                 'test_a_folder_holding_what_an_old_tool_deletes_is_new_only'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
