#!/usr/bin/env python3
"""Which fork tooling tests a pull request runs (#1390 tier 1; the Changes job of fork-tests.yml).

A pull request into the default branch runs only the fork tooling tests its change can affect: the test-select
action (fork-ci/actions/test-select) in its declared mode, with the map .github/fork-test-select.json (what each test
reads, cross-folder reads included). Every other run runs every tooling test, and so does a pull request when:
  - it is not into the default branch (a stacked pull request: its diff is against its parent);
  - it has the label fork:merge-ready when the run starts (adding the label starts no run: the merge conveyor never
    counts a pull request run, it starts a full run of the head itself, so a run for the label would only be spent);
  - the repository variable FORK_CI_TOOLING_SELECT is `off` (the kill switch; anything else is on);
  - the changed paths are missing or empty (ci-changes could not diff);
  - a changed path looks like a fork test (`*.test.*` under .github/scripts/fork-*, fork-ci/ or fork-kit/) but the
    map's tests do not name it (a new test the map does not know yet);
  - the selector fails, or says every test (a CI file, the map, a ledger or shared code changed; a path no read of
    the map names);
  - a changed path that is not a test is named by no read of the map but `**` (the tests that read the whole tree)
    nor by its no_test_reads, and a job that runs only tooling tests checks it out (a sparse checkout of
    fork-tests.yml: NARROW_JOBS): a test of that job could read it although the map does not say so, so the path
    counts as unknown. A path no such job checks out (an app file, say) runs only the `**` tests: the other tests
    run where it is not there.
Fail closed: any error here also runs every test.

Outputs (GITHUB_OUTPUT): `tooling` (`all`, or a JSON list of the chosen test files: FORK_CI_TEST_SELECT of
fork-ci-tests.cjs) and one gate per job that runs only tooling tests, `true` when it has a chosen test:
action_tests, kit_tests, kit_root_tests, secret_tests. The jobs that also do other work (workflows, lint) always run
and run only their chosen tests. A gate that wrongly says `false` leaves a chosen test without a record, which fails
fork-ci-result (the records check), so a mistake here turns the run red, never green.

`--check` (the workflows job), exit 1 when one fails:
  - the map's tests are exactly the tooling tests fork-ci-tests.cjs runs, and the map has no gap (every test has an
    inputs entry, every read names a file);
  - the trace check: the selector's own trace (test_select.Graph, as its traced mode reads a test's code) of each test
    it can follow to the end finds no file, folder or glob that the test's reads, always_all or FIXTURES (a path the
    test only names, for a temporary folder) do not cover; a FIXTURES entry the trace no longer finds fails too;
  - the checkouts of NARROW_JOBS can be read and are sparse; and a test run in a job that checks out the whole tree
    reads `**` or is in WHOLE_TREE (its reads are not bounded by a checkout, so the rule above cannot stand in for
    a miss).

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
# The jobs of fork-tests.yml that run only tooling tests from a sparse checkout (their union bounds what such a test
# can read in CI). lint checks out the whole tree; its one tooling test reads `**`.
NARROW_JOBS = ('workflows', 'action_tests', 'kit_tests', 'kit_root_tests')
# Tests run where the whole tree is checked out, whose reads are not `**` (fork-ci-tests.txt `run by` lines): why each
# is safe without the checkout bound.
WHOLE_TREE = {
    '.github/scripts/fork-secret-scan.test.sh': 'it scans temporary repositories it makes; of this repository it reads '
                                                 'only its script, its config and the folders its reads name',
}
# The trace check's exceptions: (test, traced path, why). A traced file is the path; a folder ends in `/`; a glob is
# `glob:<glob>`. Each is a path the test only names, for a file it writes in a temporary folder (not a read of this
# repository: no checkout of its job has it, or the test makes it itself).
FIXTURES = (
    ('.github/scripts/fork-ci-cache-keys.test.cjs', 'pnpm-lock.yaml', 'a hashFiles() expression of its fixture'),
    ('.github/scripts/fork-ci-cache-keys.test.cjs', '.repos/', 'a sparse-checkout line of its fixture'),
    ('.github/scripts/fork-setup-copy-check.test.cjs', 'package.json', 'a file of its temporary workspace'),
    ('.github/scripts/fork-setup-copy-check.test.cjs', 'pnpm-lock.yaml', 'a file of its temporary workspace'),
    ('.github/scripts/fork-setup-copy-check.test.cjs', 'apps/web/', 'a folder of its temporary workspace'),
    ('.github/scripts/fork-tests-drift.test.cjs', 'apps/web/', 'an input value of its fixture workflow'),
    ('.github/scripts/fork-vitest-gc-check.test.cjs', 'package.json', 'a file of its temporary workspace'),
    ('.github/scripts/fork-vitest-gc-check.test.cjs', 'apps/web/', 'a folder of its temporary workspace'),
    ('fork-ci/actions/docs-scope/docs-scope.test.py', 'README.md', 'a file of its temporary repository'),
    ('fork-ci/actions/docs-scope/docs-scope.test.py', 'glob:docs/**', 'a glob of its fixture registry'),
    ('fork-ci/actions/job-changed/job-changed.test.py', 'docs/README.md', 'a file of its temporary repository'),
    ('fork-kit/cleaner/tests/worktrees.test.py', 'README.md', 'a file of its temporary worktrees'),
    ('fork-kit/gardener/tests/report.test.py', '.gitignore', 'a file of its temporary repository'),
    ('fork-kit/gardener/tests/run.test.py', 'AGENTS.md', 'a file of its temporary repository'),
    ('fork-kit/heavy/tests/install.test.py', 'README.md', 'a README its files name; its job does not check out the '
                                                           'top-level one'),
)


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
    ts = load_ts(root)
    return ts.universe(ts.load_config(root, CONFIG)[0], ts.tracked_files(root))


def load_ts(root):
    """The selector's module, from this tree."""
    sys.path.insert(0, os.path.join(root, os.path.dirname(SELECTOR)))
    try:
        import test_select
    finally:
        sys.path.pop(0)
    return test_select


def sparse_re(glob):
    """A sparse-checkout (non-cone, gitignore-style) pattern body, as a regex of one path."""
    out = ''
    for part in re.split(r'(\*\*|\*|\?)', glob):
        out += {'**': '.*', '*': '[^/]*', '?': '[^/]'}.get(part, re.escape(part))
    return re.compile(out)


def checkouts(root):
    """{job: [(negated, regex, folder only)] of its sparse checkout} for NARROW_JOBS; [] for a job that checks out the
    whole tree (a checkout without a sparse list). ValueError when the workflow cannot be read so."""
    with open(os.path.join(root, OWN_RUNNER), encoding='utf-8') as f:
        lines = f.read().split('\n')
    jobs, job = {}, None
    for i, line in enumerate(lines):
        m = re.match(r'^  ([A-Za-z0-9_-]+):\s*$', line)
        if m:
            job = m.group(1)
            continue
        if re.match(r'^\S', line):
            job = None
        if job not in NARROW_JOBS:
            continue
        j = jobs.setdefault(job, {'checkouts': 0, 'lists': []})
        if re.match(r'^\s+(?:-\s+)?uses:\s+actions/checkout@', line):
            j['checkouts'] += 1
        m = re.match(r'^(\s+)sparse-checkout:\s*\|\s*$', line)
        if m:
            pats, ind = [], len(m.group(1))
            for nxt in lines[i + 1:]:
                if not nxt.strip() or len(nxt) - len(nxt.lstrip()) <= ind:
                    break
                p = nxt.strip()
                neg = p.startswith('!')
                body = p[1:] if neg else p
                if not body.startswith('/') or body == '/':
                    raise ValueError(f'{job}: the sparse-checkout line {p!r} is not anchored at the top (`/...`)')
                body = body[1:]
                pats.append((neg, sparse_re(body.rstrip('/')), body.endswith('/')))
            j['lists'].append(pats)
    out = {}
    for name in NARROW_JOBS:
        j = jobs.get(name)
        if not j or not j['checkouts']:
            raise ValueError(f'{OWN_RUNNER} has no job {name} with a checkout')
        # A checkout step without its own sparse list checks out the whole tree.
        out[name] = [] if j['checkouts'] > len(j['lists']) else [p for pats in j['lists'] for p in pats]
    return out


def checked_out(pats, path):
    """Is `path` in a sparse checkout of these patterns ([]: the whole tree)? The last matching pattern decides; a
    pattern matches the path or a folder above it (a folder-only one: only a folder above it)."""
    if not pats:
        return True
    parts = path.split('/')
    folders = ['/'.join(parts[:n]) for n in range(1, len(parts))]
    got = False
    for neg, rx, folder_only in pats:
        if any(rx.fullmatch(x) for x in (folders if folder_only else folders + [path])):
            got = not neg
    return got


def star_only(root, changed):
    """The changed paths that are not a map test, that no read of the map but `**` names (nor its no_test_reads), and
    that a NARROW_JOBS job checks out."""
    ts = load_ts(root)
    loaded = ts.load_config(root, CONFIG)
    every = ts.universe(loaded[0], ts.tracked_files(root))
    declared = ts.declared_of(loaded[4], every, CONFIG)
    named = {g for t in every for g in declared.get(t, ((), ''))[0] if g != '**'}
    named |= {g for g, _ in loaded[6]['no_test_reads']}   # the map's word that no test reads it: named too
    rxs = [ts.docs_scope.glob_re(g) for g in sorted(named)]
    narrow = checkouts(root)
    return [c for c in changed if c not in every and not any(r.match(c) for r in rxs)
            and any(checked_out(p, c) for p in narrow.values())]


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
        try:
            unknown = star_only(root, changed)
        except (OSError, ValueError) as e:
            raise All(f'cannot read the sparse checkouts of {OWN_RUNNER} ({e})')
        if unknown:
            raise All(f'{unknown[0]} is named by no read of the map but `**`, and a job that runs only tooling tests '
                      f'checks it out: unknown')
        return chosen, reason
    except All as e:
        return None, str(e)
    except (Exception, SystemExit) as e:   # anything nobody foresaw (the selector's own load exits): every test
        return None, f'the tooling selection failed ({type(e).__name__}: {e})'


def trace_gaps(root):
    """The trace check (see the docstring): one line per traced read the map lacks, per stale FIXTURES entry, and per
    test of a whole-tree job that neither reads `**` nor is in WHOLE_TREE."""
    ts = load_ts(root)
    tests, always, roots, _, inputs, follow, _ = ts.load_config(root, CONFIG)
    tracked = ts.tracked_files(root)
    every = ts.universe(tests, tracked)
    declared = ts.declared_of(inputs, every, CONFIG)
    graph = ts.Graph(ts.Repo(root, tracked, ()), roots, {}, ts.follow_of(follow, tracked, CONFIG))
    always_rx = [ts.docs_scope.glob_re(g) for g, _ in always]
    fixtures = {(t, p) for t, p, _ in FIXTURES}
    lines, used = [], set()
    for t in every:
        reads = declared.get(t, ((), ''))[0]
        rxs = [ts.docs_scope.glob_re(g) for g in reads] + always_rx
        try:
            files, dirs, globs, marks = graph.inputs(t)
        except ts.AllTests:
            continue   # the trace cannot follow it to the end: the reads are the map's word alone
        if marks:
            continue
        seen = ([(f, f) for f in files if f != t] + [(d + '/', d + '/x') for d in dirs]
                + [('glob:' + g, g.replace('*', 'x')) for g in globs if g not in reads and not g.startswith('**/')])
        for name, probe in sorted(seen):
            if (t, name) in fixtures:
                used.add((t, name))
            elif not any(r.match(probe) for r in rxs):
                lines.append(f'{t}: the trace reads {name}, which its reads in {CONFIG} do not cover (add it, or to '
                             f'FIXTURES in fork-tooling-select.py when the test only names it)')
    lines += [f'FIXTURES ({t}, {p}): the trace no longer finds it (drop the entry)' for t, p in sorted(fixtures - used)]
    runs = run_by(root)
    for t in every:
        narrow = t not in runs or (runs[t] == OWN_RUNNER and t.startswith(KIT_PART))
        if not narrow and '**' not in declared.get(t, ((), ''))[0] and t not in WHOLE_TREE:
            lines.append(f'{t}: run where the whole tree is checked out, but its reads are not `**` and WHOLE_TREE '
                         f'does not name it')
    lines += [f'WHOLE_TREE {t}: not a test of the map run in a whole-tree job (drop the entry)'
              for t in sorted(WHOLE_TREE) if t not in every or t not in runs]
    return lines


def check(root):
    """(ok, lines): the map's tests are exactly the runner's tooling tests, the map has no gap, the trace check finds
    nothing, and the narrow jobs' checkouts can be read."""
    p = subprocess.run(['node', os.path.join(root, RUNNER), '--tooling-tests'], capture_output=True, text=True,
                       cwd=root)
    if p.returncode != 0:
        return False, [f'{RUNNER} --tooling-tests failed: {(p.stdout + p.stderr).strip()[-400:]}']
    runs = [x for x in p.stdout.split('\n') if x]
    rc, text = selector(root, ['--check-config'] + [a for t in runs for a in ('--runs', t)])
    lines = text.splitlines()
    if rc != 0:
        return False, lines
    try:
        whole = [j for j, pats in checkouts(root).items() if not pats]
    except (OSError, ValueError) as e:
        return False, lines + [f'the sparse checkouts of {OWN_RUNNER} cannot be read: {e}']
    gaps = trace_gaps(root) + [f'{j}: checks out the whole tree; NARROW_JOBS names only sparse ones' for j in whole]
    return not gaps, lines + (gaps or ['trace check: every traced read is in the map'])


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
