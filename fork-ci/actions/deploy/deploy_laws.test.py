#!/usr/bin/env python3
"""Law tests of deploy.py (run: python3 -I -B fork-ci/actions/deploy/deploy_laws.test.py). The contract is
fork-ci/laws/README.md. Each try plays a list of calls (deploy a version, or recover) against the real Deployer with
fake steps and a fake process table: a step may pass, fail (its change made), run over its timeout and not end, or the
run may be killed before or after a step's change, or killed while the step runs on (its change lands later: when a
later run stops its process group, or on its own before a later call). A journal write may be killed before or after
it, may fail (a full disk: it and every later write of the call fail), or may fail after its rename (the folder's
fsync). A fresh Deployer reads the journal after every call, as the next run would.

The laws:
  L1 a call that ends with no rollback pending leaves the live system on the last version that passed its smoke test
     (or on nothing before the first)
  L2 a deployed (or tag-failed) call leaves its own version live and recorded as the last good one
  L3 nothing new is built, migrated or installed while an earlier rollback is pending
  L4 a tag runs only for a version whose smoke test passed in the same call
  L5 rollback-failed always leaves its rollback pending
  L6 the journal's last good version (and the one before it) always passed a smoke test (checked after every call)
  L7 a rollback never goes back to the version it rolls back (a failed redeploy goes back to the good one before)
  L8 no step (rollback or new) starts while a process of an earlier step may still run
  L9 a journal-failed call whose journal still has a rollback pending ran that rollback in the same call

A second part plays a step's processes against the real stop code (stop_step, ShellRunner.stop_earlier) with a fake
process table and a fake clock: processes in the step's group, in another group of its session (GNU `timeout`,
`set -m`), in a session of their own that keep the step's id (a setsid'd helper), services started without the id,
processes with a cleared environment or of another user (`sudo`), ones that ignore SIGTERM, end slowly, start a new
process when signalled or never end, unrelated processes, and a session id another process took after the step's
session was gone. A step's processes are its session's and those that carry its DEPLOY_STEP_ID:
  L10 a stop of a step ends only when none of its processes is left, or says the step is still running (exit 73),
      and says that only while one of them is left
  L11 a stop signals no process that is not the step's (a service started without its id, another session, one
      that took the step's session id)
  L12 a later run goes ahead past an earlier run's step only when none of that step's processes is left
"""
import os, sys, unittest

sys.dont_write_bytecode = True   # leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '..', 'laws'))
import deploy  # noqa: E402
import laws  # noqa: E402

SEED, TRIES = 856, 600
OUTCOMES = ('ok',) * 16 + ('fail',) * 3 + ('kill',) * 1 + ('kill_after',) * 1 + ('orphan',) * 2 + ('stuck',) * 1
ORDER = ('build', 'migrate', 'install', 'smoke', 'rollback', 'tag')
CONFIG = {'steps': {name: name for name in ORDER}, 'timeouts': {}}
SAVE_FAULTS = ('before', 'after', 'fail', 'fail_replaced')
MUST_SEE = ('deployed', 'rolled-back', 'rollback-failed', 'build-failed', 'tag-failed', 'nothing', 'busy',
            'step-running', 'journal-failed', 'killed in a step', 'killed in a journal write', 'a failed journal write',
            'a pending rollback ran first', 'killed with its step still running', 'an earlier step was stopped first',
            'an earlier step ended on its own', 'a rollback held the lock', 'a redeploy rolled back to the one before')


class Killed(BaseException):
    """The run's process is gone: nothing after this point of the call runs (its step may run on)."""


class Group:
    """A step's process group, as the fake process table has it. `change` is what it still does to the live system
    before it ends."""

    def __init__(self, pgid, step, change, holds_lock):
        self.pgid, self.step, self.change, self.holds_lock, self.alive = pgid, step, change, holds_lock, True

    def end(self):
        self.change()
        self.alive = False


class World:
    def __init__(self):
        self.app = self.schema = None
        self.journal = None          # the saved journal, as the next run reads it
        self.smoked = set()          # every version whose smoke test passed, in any call
        self.groups = []             # every step's process group, for L8
        self.calls = []              # (step, version) of this try, for the failure message

    def alive(self):
        return [g for g in self.groups if g.alive]


class MemoryStore:
    folder = '/nonexistent/deploy-laws'

    def __init__(self, world, fault):
        self.world, self.fault, self.saves, self.full = world, fault, 0, False

    def load(self):
        j = self.world.journal
        return deploy.empty_journal() if j is None else _copy(j)

    def save(self, journal):
        at, how = self.fault or (None, None)
        index, self.saves = self.saves, self.saves + 1
        if index == at and how == 'fail':
            self.full = True
        if self.full:
            raise deploy.SaveFailed(OSError(28, 'No space left on device'), False)
        if index == at and how == 'before':
            raise Killed()
        self.world.journal = _copy(journal)
        if index == at and how == 'after':
            raise Killed()
        if index == at and how == 'fail_replaced':
            raise deploy.SaveFailed(OSError(5, 'Input/output error'), True)


def _copy(value):
    if isinstance(value, dict):
        return {k: _copy(v) for k, v in value.items()}
    return value


def pending_now(world):
    return (world.journal or {}).get('pending_rollback')


class FakeRunner:
    def __init__(self, world, call, seen, smoked, earlier_stuck):
        self.world, self.call, self.seen, self.smoked = world, call, seen, smoked
        self.earlier_stuck, self.settling = earlier_stuck, True

    def change_of(self, name, env):
        v, previous = env['DEPLOY_VERSION'], env['DEPLOY_PREVIOUS'] or None
        world = self.world

        def change():
            if name == 'migrate':
                world.schema = v
            elif name == 'install':
                world.app = v
            elif name == 'rollback':
                world.app = world.schema = previous
        return change

    def stop_earlier(self, record):
        found = [g for g in self.world.groups if g.pgid == record['sid'] and g.alive]
        if not found:
            return False
        if self.earlier_stuck:
            raise deploy.StepStillRunning('the earlier group would not end')
        found[0].end()   # the worst case: its change lands while it is being stopped
        self.seen.add('an earlier step was stopped first')
        return True

    def run(self, name, command, env, timeout, started=None, hold_lock=False):
        world, v = self.world, env['DEPLOY_VERSION']
        kind, version, outcomes = self.call[:3]
        outcome = dict(zip(ORDER, outcomes))
        still = world.alive()
        if still:
            raise laws.Broken('L8 no step starts while an earlier step may still run',
                              f'{name} {v} started while {still[0].step} (group {still[0].pgid}) still ran')
        pgid = 100 + len(world.groups)
        if started is not None:
            # a kill or a failed write: never ran
            started({'sid': pgid, 'id': f'step-{pgid}', 'boot': 'boot', 'ns': 'ns', 'start': pgid})
        world.calls.append((name, v))
        if name == 'rollback':
            if self.settling and v != version:
                self.seen.add('a pending rollback ran first')
            if env['DEPLOY_PREVIOUS'] == v:
                raise laws.Broken('L7 a rollback never goes back to itself', f'rollback {v} to {v}')
            if hold_lock:
                self.seen.add('a rollback held the lock')
            if (world.journal or {}).get('last_good') == v:
                self.seen.add('a redeploy rolled back to the one before')
        if name in ('build', 'migrate', 'install'):
            self.settling = False
            pending = pending_now(world)
            if pending is not None and pending['version'] != v:
                raise laws.Broken('L3 nothing new while a rollback is pending',
                                  f'{name} {v} ran while the rollback of {pending["version"]} was pending')
            if name == 'build' and pending is not None:
                raise laws.Broken('L3 nothing new while a rollback is pending', f'build {v} with {pending}')
        if name == 'tag' and v not in self.smoked:
            raise laws.Broken('L4 tag only after its smoke test', f'tag {v} without a passed smoke test')
        how = outcome[name]
        change = self.change_of(name, env)
        group = Group(pgid, name, change, hold_lock)
        world.groups.append(group)
        if how == 'kill':
            group.alive = False   # killed with the run (its change not made)
            self.seen.add('killed in a step')
            raise Killed()
        if how == 'orphan':   # the run is SIGKILLed; the step runs on and makes its change later
            self.seen.add('killed with its step still running')
            raise Killed()
        if how == 'stuck':    # over its timeout, and still there after SIGKILL
            raise deploy.StepStillRunning(f'{name} would not end')
        group.end()
        if name == 'smoke':
            passed = how != 'fail' and world.app == v and world.schema == v
            if passed:
                self.smoked.add(v)
                world.smoked.add(v)
            if how == 'kill_after':
                self.seen.add('killed in a step')
                raise Killed()
            return passed, '' if passed else 'smoke failed'
        if name == 'rollback' and how == 'fail':
            return False, 'rollback failed'
        if how == 'kill_after':
            self.seen.add('killed in a step')
            raise Killed()
        return how != 'fail', '' if how != 'fail' else f'{name} failed'


def play(steps, seen):
    world = World()
    for call in steps:
        kind, version, outcomes, fault, ended, earlier_stuck = call
        if ended and world.alive():   # time passed: the steps a killed run left ran to their end
            for g in world.alive():
                g.end()
            seen.add('an earlier step ended on its own')
        if any(g.holds_lock for g in world.alive()):   # main(): the lock is held, nothing runs (exit 75)
            seen.add('busy')
            continue
        first = len(world.calls)
        store = MemoryStore(world, fault)
        runner = FakeRunner(world, call, seen, set(), earlier_stuck)
        d = deploy.Deployer(CONFIG, store, runner, log=lambda line: None, now=lambda: 0, base_env={})
        if fault is not None and fault[1].startswith('fail'):
            seen.add('a failed journal write')
        try:
            res = d.recover() if kind == 'recover' else d.run(version)
        except Killed:
            if fault is not None and store.saves > fault[0]:
                seen.add('killed in a journal write')
            res = None
        j = world.journal or deploy.empty_journal()
        for key in ('last_good', 'good_before'):
            if j[key] is not None and j[key] not in world.smoked:
                raise laws.Broken('L6 the last good version passed its smoke test',
                                  f'{key}={j[key]}, smoke tests passed: {sorted(world.smoked)}')
        if res is None:
            continue
        seen.add(res['result'])
        if res['result'] == 'journal-failed' and j['pending_rollback'] is not None:
            if ('rollback', j['pending_rollback']['version']) not in world.calls[first:]:
                raise laws.Broken('L9 a failed journal write still rolls back',
                                  f'{res["reason"]}; pending {j["pending_rollback"]}, no rollback ran')
        if res['result'] == 'rollback-failed':
            if j['pending_rollback'] is None:
                raise laws.Broken('L5 rollback-failed leaves it pending', f'{res}, journal {j}')
            continue
        if res['result'] in ('deployed', 'tag-failed'):
            if (world.app, world.schema, j['last_good']) != (version, version, version):
                raise laws.Broken('L2 deployed is live and recorded',
                                  f'{res["result"]} {version}: live app={world.app} schema={world.schema},'
                                  f' last_good={j["last_good"]}')
        if j['pending_rollback'] is None and (world.app, world.schema) != (j['last_good'], j['last_good']):
            raise laws.Broken('L1 no pending rollback means the last good version is live',
                              f'after {kind} {version} -> {res["result"]}: live app={world.app}'
                              f' schema={world.schema}, last_good={j["last_good"]}')


def generate(rng):
    steps = []
    for _ in range(rng.randint(1, 8)):
        kind = 'recover' if rng.random() < 0.2 else 'deploy'
        version = f'v{rng.randint(1, 3)}'
        outcomes = tuple(rng.choice(OUTCOMES) for _ in ORDER)
        fault = (rng.randint(0, 9), rng.choice(SAVE_FAULTS)) if rng.random() < 0.2 else None
        steps.append((kind, version, outcomes, fault, rng.random() < 0.3, rng.random() < 0.15))
    return steps


OK6 = ('ok',) * 6


def call(kind, version, outcomes=OK6, fault=None, ended=False, earlier_stuck=False):
    return (kind, version, outcomes, fault, ended, earlier_stuck)


class Laws(unittest.TestCase):
    def test_fixed_histories(self):
        fixed = {
            # A rollback killed after it changed the live system, then a recover: the rollback runs again.
            'a killed rollback runs again': [
                call('deploy', 'v1'),
                call('deploy', 'v2', ('ok', 'ok', 'ok', 'fail', 'kill_after', 'ok')),
                call('recover', 'v1'),
            ],
            # Killed right after the journal write that records the smoke test passed: v2 stays the good one.
            'killed after the smoke-passed write': [
                call('deploy', 'v1'),
                call('deploy', 'v2', fault=(4, 'after')),
                call('deploy', 'v3', ('fail',) + OK6[1:]),
            ],
            # Killed before the journal write that marks a migrate pending: nothing ran, nothing to roll back.
            'killed before the migrate write': [
                call('deploy', 'v1'),
                call('deploy', 'v2', fault=(1, 'before')),
                call('recover', 'v1'),
            ],
            # The run is SIGKILLed during install, which runs on (the lens's script A): recover stops it first.
            'a killed run\'s install runs on, then recover': [
                call('deploy', 'v1'),
                call('deploy', 'v2', ('ok', 'ok', 'orphan', 'ok', 'ok', 'ok')),
                call('recover', 'v1'),
                call('deploy', 'v3'),
            ],
            # Killed during its own rollback, which runs on: the next run stops it before it rolls back again.
            'a killed rollback runs on': [
                call('deploy', 'v1'),
                call('deploy', 'v2', ('ok', 'ok', 'ok', 'fail', 'orphan', 'ok')),
                call('deploy', 'v3'),
            ],
            # A step over its timeout that will not end: nothing more runs until it is gone.
            'a stuck install': [
                call('deploy', 'v1'),
                call('deploy', 'v2', ('ok', 'ok', 'stuck', 'ok', 'ok', 'ok')),
                call('deploy', 'v3', earlier_stuck=True),
                call('deploy', 'v3'),
            ],
            # The disk fills during smoke: the rollback still runs in that run (the lens's script C).
            'a full disk after a failed smoke test': [
                call('deploy', 'v1'),
                call('deploy', 'v2', ('ok', 'ok', 'ok', 'fail', 'ok', 'ok'), fault=(4, 'fail')),
                call('deploy', 'v3'),
            ],
            # The disk fills just before the rollback, which is then killed and runs on: it holds the lock.
            'a full disk, then the rollback is killed and runs on': [
                call('deploy', 'v1'),
                call('deploy', 'v2', ('ok', 'ok', 'ok', 'fail', 'orphan', 'ok'), fault=(4, 'fail')),
                call('deploy', 'v3'),
                call('deploy', 'v3', ended=True),
            ],
            # The folder's fsync fails after the smoke-passed rename: v2 is what the next run reads, so it stays.
            'a failed folder fsync after the smoke-passed write': [
                call('deploy', 'v1'),
                call('deploy', 'v2', fault=(4, 'fail_replaced')),
                call('deploy', 'v3', ('fail',) + OK6[1:]),
            ],
            # A redeploy of the live version fails its smoke test: back to the good one before, never to itself.
            'a failed redeploy goes back to the one before': [
                call('deploy', 'v1'),
                call('deploy', 'v2'),
                call('deploy', 'v2', ('ok', 'ok', 'ok', 'fail', 'ok', 'ok')),
                call('deploy', 'v2', ('ok', 'ok', 'ok', 'fail', 'ok', 'ok')),
            ],
        }
        for name, steps in fixed.items():
            with self.subTest(name):
                play(steps, set())

    def test_generated_histories(self):
        seen = set()
        played = laws.check('deploy', generate, lambda steps: play(steps, seen), seed=SEED, tries=TRIES,
                            rerun=f'python3 -I -B {os.path.relpath(__file__)}')
        if not any(os.environ.get(k) for k in ('LAWS_SEED', 'LAWS_TRIES', 'LAWS_TRY')):   # the CI run: all of it
            cover = laws.Coverage(MUST_SEE)
            for kind in seen:
                cover.saw(kind)
            cover.check()
        self.assertGreater(played, 0)



# --------------------------------------------------------------------------------- the step's processes (L10-L12)

PROC_SEED, PROC_TRIES = 857, 400
LEADER = 500
KINDS = ('group',) * 3 + ('timeout',) * 3 + ('setsid',) * 2 + ('service', 'cleared', 'regrouped', 'sudo', 'other') * 1
ENDS = ('dies',) * 4 + ('slow',) * 2 + ('ignores', 'spawns', 'never')
PROC_MUST_SEE = ('stopped', 'still running', 'nothing left', 'confirmed by its leader', 'confirmed by its id',
                 'not confirmed', 'a reused session id', 'a setsid helper stopped', 'a timeout child stopped',
                 'a regrouped child without the id stopped')


class FakeProc:
    def __init__(self, pid, pgid, sid, start, token, ours, end, other_user=False):
        self.pid, self.pgid, self.sid, self.start, self.token, self.ours = pid, pgid, sid, start, token, ours
        self.end, self.other_user, self.state, self.dies_at, self.spawned = end, other_user, 'S', None, False


class FakeTable:
    """/proc and signals for deploy.Procs' methods, with a clock that moves only when the code sleeps."""

    def __init__(self, seen):
        self.t, self.procs, self.next_pid, self.seen = 0.0, {}, 600, seen

    def add(self, proc):
        self.procs[proc.pid] = proc
        return proc

    def new_pid(self):
        self.next_pid += 1
        return self.next_pid

    def clock(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        for p in list(self.procs.values()):
            if p.state != 'Z' and p.dies_at is not None and p.dies_at <= self.t:
                self.die(p)

    def die(self, p):
        if p.pid == LEADER and getattr(self, 'leader_unreaped', False):
            p.state = 'Z'   # the tool has not reaped it: its pid stays taken
        else:
            del self.procs[p.pid]

    def info(self, pid):
        p = self.procs.get(pid)
        return None if p is None else (p.state, p.pgid, p.sid, p.start)

    def scan(self):
        return {pid: self.info(pid) for pid in self.procs}

    def carries(self, pid, token):
        p = self.procs.get(pid)
        return p is not None and p.state != 'Z' and not p.other_user and p.token == token

    def group_exists(self, pgid):
        return any(p.pgid == pgid for p in self.procs.values())

    def signal(self, pid, sig, still_ours):
        p = self.procs.get(pid)
        if p is None or p.state == 'Z' or not still_ours(pid):
            return
        if not p.ours:
            raise laws.Broken('L11 a stop signals only the step\'s processes',
                              f'signal {sig} to pid {pid} (session {p.sid}, group {p.pgid}), not the step\'s')
        if p.other_user:
            return   # EPERM
        if sig == deploy.signal.SIGKILL:
            if p.end != 'never':
                self.die(p)
        elif sig == deploy.signal.SIGTERM:
            if p.end == 'dies':
                self.die(p)
            elif p.end == 'slow' and p.dies_at is None:
                p.dies_at = self.t + p.slow
            elif p.end == 'spawns' and not p.spawned:   # it starts one more before it ends
                p.spawned = True
                child = self.add(FakeProc(self.new_pid(), p.pgid, p.sid, self.t + 1, p.token, True, 'ignores'))
                child.slow = 0
                self.die(p)


def build_world(steps, seen):
    """steps: ('mode', where, leader), then ('proc', kind, end, slow) per process. where: 'run' (this run's step;
    its leader is not reaped) or 'earlier' (a killed run's step). leader: 'runs', 'gone' or 'reused'."""
    mode = next((s for s in steps if s[0] == 'mode'), ('mode', 'run', 'runs'))
    _, where, leader = mode
    if where == 'run' and leader != 'runs':
        leader = 'exited'   # this run's leader is a zombie until the step is over
    table = FakeTable(seen)
    table.leader_unreaped = where == 'run'
    token, start = 'step-token', 1000
    if leader in ('runs', 'exited'):
        p = table.add(FakeProc(LEADER, LEADER, LEADER, start, token, True, 'dies'))
        if leader == 'exited':
            p.state = 'Z'
    for s in steps:
        if s[0] != 'proc':
            continue
        _, kind, end, slow = s
        pid = table.new_pid()
        sid = pgid = LEADER
        tok, ours, other = token, True, False
        if kind == 'timeout':
            pgid = pid
        elif kind == 'setsid':
            sid = pgid = pid
        elif kind == 'service':
            sid, pgid, tok, ours = pid, pid, None, False
        elif kind == 'cleared':
            tok = None
        elif kind == 'regrouped':   # set -m or timeout, then env -u DEPLOY_STEP_ID: only its session says it is ours
            pgid, tok = pid, None
        elif kind == 'sudo':
            other = True
        elif kind == 'other':
            sid, pgid, tok, ours = 900, 900, None, False
        proc = table.add(FakeProc(pid, pgid, sid, start + 1 + len(table.procs), tok, ours, end, other))
        proc.slow, proc.kind = slow, kind
    if leader == 'reused':
        # The step's session is gone, so another process may take its number (the kernel frees a session id only
        # when no process has it as its pid, group or session).
        if not any(p.ours and LEADER in (p.sid, p.pgid) for p in table.procs.values()):
            seen.add('a reused session id')
            other = table.add(FakeProc(LEADER, LEADER, LEADER, start + 50, None, False, 'dies'))
            table.add(FakeProc(table.new_pid(), LEADER, LEADER, start + 60, None, False, 'dies'))
            other.slow = 0
    return table, where, {'sid': LEADER, 'id': token, 'start': start}


def ours_left(table):
    return [p for p in table.procs.values() if p.ours and p.state != 'Z']


def play_procs(steps, seen):
    table, where, step = build_world(steps, seen)
    for p in ours_left(table):
        if getattr(p, 'kind', '') == 'setsid':
            seen.add('a setsid helper')
        if getattr(p, 'kind', '') == 'timeout':
            seen.add('a timeout child')
    had = {getattr(p, 'kind', '') for p in ours_left(table)}
    runner = deploy.ShellRunner(procs=table)
    try:
        if where == 'run':
            deploy.stop_step(table, step)
            went_on = True
        else:
            record = dict(step, boot='', ns='')
            if table.info(LEADER) is not None and table.info(LEADER)[3] == step['start']:
                seen.add('confirmed by its leader')
            elif any(p.token == step['id'] and not p.other_user for p in ours_left(table)):
                seen.add('confirmed by its id')
            went_on = True
            runner.stop_earlier(record)
    except deploy.StepStillRunning as e:
        if not ours_left(table):
            raise laws.Broken('L10 still running only while a process of the step is left', str(e))
        seen.add('not confirmed' if 'not stopped from here' in str(e) else 'still running')
        return
    left = ours_left(table)
    if left:
        law = ('L10 a stop ends only when none of the step\'s processes is left' if where == 'run'
               else 'L12 a later run goes ahead only when none of the earlier step\'s processes is left')
        raise laws.Broken(law, f'left: {[(p.pid, p.kind if hasattr(p, "kind") else "leader", p.end) for p in left]}')
    seen.add('stopped' if had - {''} else 'nothing left')
    if 'setsid' in had:
        seen.add('a setsid helper stopped')
    if 'timeout' in had:
        seen.add('a timeout child stopped')
    if 'regrouped' in had:
        seen.add('a regrouped child without the id stopped')


def generate_procs(rng):
    steps = [('mode', rng.choice(('run', 'earlier')), rng.choice(('runs', 'gone', 'reused')))]
    for _ in range(rng.randint(0, 5)):
        steps.append(('proc', rng.choice(KINDS), rng.choice(ENDS), round(rng.uniform(0, 2 * deploy.KILL_GRACE), 2)))
    return steps


class ProcessLaws(unittest.TestCase):
    def setUp(self):
        grace, wait = deploy.KILL_GRACE, deploy.KILL_WAIT
        deploy.KILL_GRACE, deploy.KILL_WAIT = 1.0, 0.5   # fake time: shorter only to keep the plays few
        self.addCleanup(setattr, deploy, 'KILL_GRACE', grace)
        self.addCleanup(setattr, deploy, 'KILL_WAIT', wait)

    def test_fixed_histories(self):
        fixed = {
            # GNU timeout moved the work to its own group; the step timed out (the code lens's script A).
            'a timeout child that ignores SIGTERM': [('mode', 'run', 'runs'), ('proc', 'timeout', 'ignores', 0)],
            # A killed run's step with work under timeout (script C), and the leader still running.
            'a killed run\'s timeout child': [('mode', 'earlier', 'runs'), ('proc', 'timeout', 'slow', 1.5)],
            # A setsid'd helper that keeps the step's id, after the step's own session ended (state lens's C).
            'a setsid helper outlives its session': [('mode', 'earlier', 'gone'), ('proc', 'setsid', 'ignores', 0)],
            # A service started without the id, and an unrelated session that took the step's session id.
            'a service and a reused session id': [('mode', 'earlier', 'reused'), ('proc', 'service', 'dies', 0),
                                                  ('proc', 'setsid', 'dies', 0)],
            # Only a process with a cleared environment is left, and the leader is gone: exit 73, not a go-ahead.
            'a cleared environment, leader gone': [('mode', 'earlier', 'gone'), ('proc', 'cleared', 'dies', 0)],
            # Work in another group of the session that dropped the id: found by its session alone.
            'a regrouped child without the id': [('mode', 'run', 'runs'), ('proc', 'regrouped', 'slow', 0.5)],
        }
        for name, steps in fixed.items():
            with self.subTest(name):
                play_procs(steps, set())

    def test_generated_histories(self):
        seen = set()
        played = laws.check('deploy-processes', generate_procs, lambda steps: play_procs(steps, seen),
                            seed=PROC_SEED, tries=PROC_TRIES, rerun=f'python3 -I -B {os.path.relpath(__file__)}')
        if not any(os.environ.get(k) for k in ('LAWS_SEED', 'LAWS_TRIES', 'LAWS_TRY')):
            cover = laws.Coverage(PROC_MUST_SEE)
            for kind in seen:
                cover.saw(kind)
            cover.check()
        self.assertGreater(played, 0)

if __name__ == '__main__':
    unittest.main()
