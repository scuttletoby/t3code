#!/usr/bin/env python3
"""Which fork tooling tests a pull request runs (#1390 tier 1; the Changes job of fork-tests.yml).

A pull request into the default branch runs only the fork tooling tests its change can affect: the test-select
action (fork-ci/actions/test-select) in its declared mode, with the map .github/fork-test-select.json (what each test
reads, cross-folder reads included). Every other run runs every tooling test, and so does a pull request when:
  - it is not into the default branch (a stacked pull request: its diff is against its parent);
  - it has the label fork:merge-ready (the merge conveyor tests it next: that run must be the full one);
  - the repository variable FORK_CI_TOOLING_SELECT is `off` (the kill switch; anything else is on);
  - the changed paths are missing or empty (ci-changes could not diff);
  - a changed path looks like a fork test (`*.test.*` under .github/scripts/fork-*, fork-ci/ or fork-kit/) but the
    map's tests do not name it (a new test the map does not know yet);
  - the selector fails, or says every test (a CI file, the map, a ledger or shared code changed; an unmapped path).
Fail closed: any error here also runs every test.

Outputs (GITHUB_OUTPUT): `tooling` (`all`, or a JSON list of the chosen test files: FORK_CI_TEST_SELECT of
fork-ci-tests.cjs) and one gate per job that runs only tooling tests, `true` when it has a chosen test:
action_tests, kit_tests, kit_root_tests, secret_tests. The jobs that also do other work (workflows, lint) always run
and run only their chosen tests. A gate that wrongly says `false` leaves a chosen test without a record, which fails
fork-ci-result (the records check), so a mistake here turns the run red, never green.

`--check` (the workflows job): the map's tests must be exactly the tooling tests fork-ci-tests.cjs runs, and the map
must have no gap (every test has an inputs entry, every read names a file). Exit 1 otherwise.

Test: fork-tooling-select.test.py.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

CONFIG = '.github/fork-test-select.json'
SELECTOR = 'fork-ci/actions/test-select/test_select.py'
RUNNER = '.github/scripts/fork-ci-tests.cjs'
LIST = '.github/fork-ci-tests.txt'
READY_LABEL = 'fork:merge-ready'
SWITCH_OFF = 'off'
# The parts of fork-tests.yml's jobs that run only tooling tests, as the runner matches them (a path prefix; `run by`
# entries are not in a part). fork-tooling-select.test.py checks these against the workflow.
ACTION_PART = ('fork-ci/', '.github/scripts/fork-fleet-walls')
KIT_PART = ('fork-kit/',)
OWN_RUNNER = '.github/workflows/fork-tests.yml'
SECRET_RUNNER = '.github/workflows/fork-secret-scan.yml'
TEST_LIKE = re.compile(r'^(?:\.github/scripts/fork-[^/]*|fork-ci/.*|fork-kit/.*)\.test\.\w+$')
GATES = ('action_tests', 'kit_tests', 'kit_root_tests', 'secret_tests')


class All(Exception):
    """Every tooling test runs; the message says why."""


def run_by(root):
    """{test: the file that runs it} for the list's `<test> run by <file>` lines."""
    out = {}
    with open(os.path.join(root, LIST), encoding='utf-8') as f:
        for line in f:
            m = re.match(r'^(\S+)\s+run by\s+(\S+)', line)
            if m and not line.startswith('#'):
                out[m.group(1)] = m.group(2)
    return out


def gates(chosen, runs):
    """{gate: 'true'|'false'}: does each tooling-only job have a chosen test?"""
    def has(pred):
        return 'true' if any(pred(t) for t in chosen) else 'false'
    return {
        'action_tests': has(lambda t: t not in runs and t.startswith(ACTION_PART)),
        'kit_tests': has(lambda t: t not in runs and t.startswith(KIT_PART)),
        'kit_root_tests': has(lambda t: runs.get(t) == OWN_RUNNER and t.startswith(KIT_PART)),
        'secret_tests': has(lambda t: runs.get(t) == SECRET_RUNNER),
    }


def selector(root, args, env_extra=None):
    """(returncode, stdout+stderr) of the selector."""
    env = {k: v for k, v in os.environ.items() if k != 'GITHUB_OUTPUT'}
    env.update(env_extra or {})
    p = subprocess.run([sys.executable, '-I', '-B', os.path.join(root, SELECTOR), '--root', root, '--config', CONFIG]
                       + args, capture_output=True, text=True, env=env, cwd=root)
    return p.returncode, (p.stdout + p.stderr).strip()


def universe(root):
    """The map's test files (the selector's own reading of its tests)."""
    sys.path.insert(0, os.path.join(root, os.path.dirname(SELECTOR)))
    try:
        import test_select
    finally:
        sys.path.pop(0)
    loaded = test_select.load_config(root, CONFIG)
    return test_select.universe(loaded[0], test_select.tracked_files(root))


def choose(root, event, base_ref, default_branch, switch, event_path, changed_path):
    """(chosen test files or None for every test, reason)."""
    try:
        if event != 'pull_request':
            raise All(f'a {event or "(no event)"} run runs every tooling test')
        if (switch or '').strip().lower() == SWITCH_OFF:
            raise All('FORK_CI_TOOLING_SELECT is off')
        if not default_branch or base_ref != default_branch:
            raise All(f'a pull request into {base_ref or "(none)"}, not {default_branch or "(none)"}: '
                      'its change is not against the default branch')
        try:
            with open(event_path, encoding='utf-8') as f:
                labels = [x.get('name') for x in json.load(f)['pull_request'].get('labels') or []]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise All(f'cannot read the pull request\'s labels ({type(e).__name__})')
        if READY_LABEL in labels:
            raise All(f'the pull request has {READY_LABEL}: the conveyor tests it next')
        try:
            with open(changed_path, encoding='utf-8') as f:
                changed = sorted({x for x in f.read().split('\n') if x})
        except OSError:
            raise All('no changed paths (ci-changes could not diff)')
        if not changed:
            raise All('the change lists no path')
        known = set(universe(root))
        for c in changed:
            if TEST_LIKE.match(c) and c not in known:
                raise All(f'{c} looks like a fork test the map does not name ({CONFIG} tests)')
        with tempfile.TemporaryDirectory() as tmp:
            out, gh = os.path.join(tmp, 'chosen'), os.path.join(tmp, 'output')
            rc, text = selector(root, ['--event', 'pull_request', '--changed', changed_path, '--out', out],
                                {'GITHUB_OUTPUT': gh})
            if rc != 0:
                raise All(f'the selector failed ({rc}): {text.splitlines()[-1] if text else "no output"}')
            with open(gh, encoding='utf-8') as f:
                got = dict(line.split('=', 1) for line in f.read().splitlines() if '=' in line)
            reason = got.get('reason', '')
            if got.get('all') != 'false':
                raise All(f'the selector runs every test: {reason}')
            with open(out, encoding='utf-8') as f:
                chosen = [x for x in f.read().split('\n') if x]
        return chosen, reason
    except All as e:
        return None, str(e)
    except (Exception, SystemExit) as e:   # anything nobody foresaw (the selector's own load exits): every test
        return None, f'the tooling selection failed ({type(e).__name__}: {e})'


def check(root):
    """(ok, lines): the map's tests are exactly the runner's tooling tests, and the map has no gap."""
    p = subprocess.run(['node', os.path.join(root, RUNNER), '--tooling-tests'], capture_output=True, text=True,
                       cwd=root)
    if p.returncode != 0:
        return False, [f'{RUNNER} --tooling-tests failed: {(p.stdout + p.stderr).strip()[-400:]}']
    runs = [x for x in p.stdout.split('\n') if x]
    rc, text = selector(root, ['--check-config'] + [a for t in runs for a in ('--runs', t)])
    return rc == 0, text.splitlines()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    root = os.path.abspath(os.environ.get('FORK_TOOLING_ROOT') or '.')
    if argv == ['--check']:
        ok, lines = check(root)
        print('\n'.join(lines))
        if not ok:
            print(f'::error title=tooling test map::{CONFIG} does not match the tooling tests (see the log)')
        return 0 if ok else 1
    if argv:
        raise SystemExit('usage: fork-tooling-select.py [--check]')
    e = os.environ.get
    chosen, reason = choose(root, e('EVENT_NAME', ''), e('BASE_REF', ''), e('DEFAULT_BRANCH', ''),
                            e('FORK_CI_TOOLING_SELECT', ''), e('GITHUB_EVENT_PATH', ''),
                            e('CHANGED_PATHS') or os.path.join(e('RUNNER_TEMP') or '.', 'changed-paths'))
    if chosen is None:
        out = {'tooling': 'all', **{g: 'true' for g in GATES}}
        print(f'every tooling test: {reason}')
    else:
        out = {'tooling': json.dumps(chosen, separators=(',', ':')), **gates(chosen, run_by(root))}
        print(f'affected tooling tests only: {reason}')
        for t in chosen:
            print(f'  {t}')
    print(' '.join(f'{g}={out[g]}' for g in GATES))
    gh = e('GITHUB_OUTPUT')
    if gh:
        with open(gh, 'a', encoding='utf-8') as f:
            f.write(''.join(f'{k}={v}\n' for k, v in out.items()))
    return 0


if __name__ == '__main__':
    sys.exit(main())
