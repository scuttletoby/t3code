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

    def stop_earlier(self, group):
        found = [g for g in self.world.groups if g.pgid == group['pgid'] and g.alive]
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
            started({'pgid': pgid, 'id': f'step-{pgid}', 'boot': 'boot'})   # a kill or a failed write: never ran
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


if __name__ == '__main__':
    unittest.main()
