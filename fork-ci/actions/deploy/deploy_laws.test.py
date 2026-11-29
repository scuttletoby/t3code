#!/usr/bin/env python3
"""Law tests of deploy.py (run: python3 -I -B fork-ci/actions/deploy/deploy_laws.test.py). The contract is
fork-ci/laws/README.md. Each try plays a list of calls (deploy a version, or recover) against the real Deployer with
fake steps: a step may pass, fail (its change made), or the run may be killed before or after a step's change, or
before or after any journal write. A fresh Deployer reads the journal after every kill, as the next run would.

The laws:
  L1 a call that ends with no rollback pending leaves the live system on the last version that passed its smoke test
     (or on nothing before the first)
  L2 a deployed (or tag-failed) call leaves its own version live and recorded as the last good one
  L3 nothing new is built, migrated or installed while an earlier rollback is pending
  L4 a tag runs only for a version whose smoke test passed in the same call
  L5 rollback-failed always leaves its rollback pending
  L6 the journal's last good version is always one whose smoke test passed (checked after every call, killed or not)
"""
import os, sys, unittest

sys.dont_write_bytecode = True   # leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '..', 'laws'))
import deploy  # noqa: E402
import laws  # noqa: E402

SEED, TRIES = 856, 400
OUTCOMES = ('ok',) * 14 + ('fail',) * 3 + ('kill',) * 1 + ('kill_after',) * 2
ORDER = ('build', 'migrate', 'install', 'smoke', 'rollback', 'tag')
CONFIG = {'steps': {name: name for name in ORDER}, 'timeouts': {}}
MUST_SEE = ('deployed', 'rolled-back', 'rollback-failed', 'build-failed', 'tag-failed', 'nothing',
            'killed in a step', 'killed in a journal write', 'a pending rollback ran first')


class Killed(BaseException):
    """The run's process is gone: nothing after this point of the call runs."""


class World:
    def __init__(self):
        self.app = self.schema = None
        self.journal = None          # the saved journal, as the next run reads it
        self.smoked = set()          # every version whose smoke test passed, in any call
        self.calls = []              # (step, version) of this try, for the failure message


class MemoryStore:
    folder = '/nonexistent/deploy-laws'

    def __init__(self, world, save_kill):
        self.world, self.save_kill, self.saves = world, save_kill, 0

    def load(self):
        j = self.world.journal
        return deploy.empty_journal() if j is None else _copy(j)

    def save(self, journal):
        at, when = self.save_kill or (None, None)
        index, self.saves = self.saves, self.saves + 1
        if index == at and when == 'before':
            raise Killed()
        self.world.journal = _copy(journal)
        if index == at and when == 'after':
            raise Killed()


def _copy(value):
    if isinstance(value, dict):
        return {k: _copy(v) for k, v in value.items()}
    return value


def pending_now(world):
    return (world.journal or {}).get('pending_rollback')


def play(steps, seen):
    world = World()
    for call in steps:
        kind, version, outcomes, save_kill = call
        outcome = dict(zip(ORDER, outcomes))
        smoked = set()
        state = {'settling': True}

        def runner(name, command, env, timeout, outcome=outcome, smoked=smoked, version=version):
            v = env['DEPLOY_VERSION']
            world.calls.append((name, v))
            if name == 'rollback' and state['settling'] and v != version:
                seen.add('a pending rollback ran first')
            if name in ('build', 'migrate', 'install'):
                state['settling'] = False
                pending = pending_now(world)
                if pending is not None and pending['version'] != v:
                    raise laws.Broken('L3 nothing new while a rollback is pending',
                                      f'{name} {v} ran while the rollback of {pending["version"]} was pending')
                if name == 'build' and pending is not None:
                    raise laws.Broken('L3 nothing new while a rollback is pending', f'build {v} with {pending}')
            if name == 'tag' and v not in smoked:
                raise laws.Broken('L4 tag only after its smoke test', f'tag {v} without a passed smoke test')
            how = outcome[name]
            if how == 'kill':
                seen.add('killed in a step')
                raise Killed()
            if name == 'smoke':
                passed = how != 'fail' and world.app == v and world.schema == v
                if passed:
                    smoked.add(v)
                    world.smoked.add(v)
                if how == 'kill_after':
                    seen.add('killed in a step')
                    raise Killed()
                return passed, '' if passed else 'smoke failed'
            if name == 'rollback':
                if how == 'fail':
                    return False, 'rollback failed'
                previous = env['DEPLOY_PREVIOUS'] or None
                world.app = world.schema = previous
            elif name == 'migrate':
                world.schema = v
            elif name == 'install':
                world.app = v
            if how == 'kill_after':
                seen.add('killed in a step')
                raise Killed()
            return how != 'fail', '' if how != 'fail' else f'{name} failed'

        store = MemoryStore(world, save_kill)
        d = deploy.Deployer(CONFIG, store, runner, log=lambda line: None, now=lambda: 0, base_env={})
        try:
            res = d.recover() if kind == 'recover' else d.run(version)
        except Killed:
            if save_kill is not None and store.saves > save_kill[0]:
                seen.add('killed in a journal write')
            res = None
        j = world.journal or deploy.empty_journal()
        if j['last_good'] is not None and j['last_good'] not in world.smoked:
            raise laws.Broken('L6 the last good version passed its smoke test',
                              f'last_good={j["last_good"]}, smoke tests passed: {sorted(world.smoked)}')
        if res is None:
            continue
        seen.add(res['result'])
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
        save_kill = (rng.randint(0, 9), rng.choice(('before', 'after'))) if rng.random() < 0.15 else None
        steps.append((kind, version, outcomes, save_kill))
    return steps


OK6 = ('ok',) * 6


class Laws(unittest.TestCase):
    def test_fixed_histories(self):
        fixed = {
            # A rollback killed after it changed the live system, then a recover: the rollback runs again.
            'a killed rollback runs again': [
                ('deploy', 'v1', OK6, None),
                ('deploy', 'v2', ('ok', 'ok', 'ok', 'fail', 'kill_after', 'ok'), None),
                ('recover', 'v1', OK6, None),
            ],
            # Killed right after the journal write that records the smoke test passed: v2 stays the good one.
            'killed after the smoke-passed write': [
                ('deploy', 'v1', OK6, None),
                ('deploy', 'v2', OK6, (6, 'after')),
                ('deploy', 'v3', ('fail',) + OK6[1:], None),
            ],
            # Killed before the journal write that marks a migrate pending: nothing ran, nothing to roll back.
            'killed before the migrate write': [
                ('deploy', 'v1', OK6, None),
                ('deploy', 'v2', OK6, (1, 'before')),
                ('recover', 'v1', OK6, None),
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
