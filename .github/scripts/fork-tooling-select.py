#!/usr/bin/env python3
"""Which fork tooling tests a pull request runs (#1390 tier 1; the Changes job of fork-tests.yml).

A pull request into the default branch runs only the fork tooling tests its change can affect: the test-select
action (fork-ci/actions/test-select) in its declared mode, with the map .github/fork-test-select.json (what each test
reads, cross-folder reads included). Every other run runs every tooling test, and so does a pull request when:
  - it is not into the default branch (a stacked pull request: its diff is against its parent);
  - its auto-merge is on when the run starts (GitHub keeps it on after a push and merges the new head on this run's
    green);
  - the repository variable FORK_CI_TOOLING_SELECT is `off` (the kill switch; anything else is on);
  - the changed paths are missing or empty (ci-changes could not diff), are not `git diff -z` output (NUL after each
    path: what upstream's ci-changes action writes), or name no file of the repository (changed_paths());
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

Each pull request push has one run, and it is the full run (#1858, owner 12-19): the tests chosen above run in the jobs
they belong to, the kit tests and the secret scan's included. No label starts a run.

An app-only release run (APP_ONLY=true: fork-release.yml's call of fork-tests.yml) runs the short jobs' tooling tests
and shuts the tooling job (app_only()): the app ships there, the host tools that job tests do not.

A tooling test the full run runs but the map does not name runs on every pull request, next to the chosen ones, until
the map names it (tooling_tests(); a list that cannot be read: every test). So a test that lands on the default branch
without a map entry costs its own run time, and never a red check or a missed test.

Outputs (GITHUB_OUTPUT): `tooling` (`all`, or a JSON list of the chosen test files: FORK_CI_TEST_SELECT of
fork-ci-tests.cjs), and two gates: `tooling_tests`, `true` when the job of that name (every kit, action, fleet walls
and root test, and the secret scan's own) has a test to run, so a pull request with none starts no runner for it; and
`secret_tests`, `true` when a pull request changes one of the scanner's own files (the map's reads of its tests), also
when every other test runs, and in every run that is no pull request (secret_gate). The jobs that also do other work
(workflows, lint) always run and run only their chosen tests. A gate that wrongly says `false` leaves a chosen test
without a record, which fails fork-ci-result (the records check), so a mistake here turns the run red, never green;
the secret scan's tests leave no record, so anything unclear opens their gate.

`--split` uses that original selection and gates. Ordinary tests may move from tooling_tests to workflows
(plannedMoves() of fork-ci-tests.cjs says which). A closed gate or FORK_CI_TOOLING_BALANCE=off keeps the original
parts.

`--check` (the lint job, on the whole tree; its test also runs it in the sparse checkout of `workflows`), exit 1 when
one fails:
  - every test of the map is a tooling test fork-ci-tests.cjs runs, and the map has no gap (every test has an inputs
    entry, every read names a file: a renamed file's new path is often another test's read, `.github/**` say, so it
    would not count as unknown and its own reader would be left out). A tooling test the map does not name is only a
    notice (it runs on every pull request);
  - tooling_tests() is the runner's own list;
  - the trace check: the selector's own trace (test_select.Graph, as its traced mode reads a test's code) of every
    test finds no file, folder or glob that the test's reads, always_all or FIXTURES (a path the test only names, for
    a temporary folder) do not cover. A test with marks (an input the trace cannot place) is traced as far as it goes
    and what it found is held to the map all the same. A traced path that no job running the test checks out is
    not a read (in CI the test cannot see it), and the trace does not go on into it, in any checkout. Of a test that
    runs on the whole tree, only the lint job's check follows everything: a sparse checkout follows what it has. Any
    other file that is not on disk stops the trace. A test the trace cannot follow at all reads `**`, or UNTRACED
    names it with the files that stand in for it (why, in words) and their trace is held to its reads instead. A test
    whose trace runs through files that name most of the tree is in TRACE_EXEMPT, with the reason. A FIXTURES,
    UNTRACED or TRACE_EXEMPT entry that no longer does anything fails too;
  - the checkouts of NARROW_JOBS can be read and are sparse (a blank line inside a sparse list does not end it:
    actions/checkout keeps every pattern); and a test run in a job that checks out the whole tree reads `**` or is in
    WHOLE_TREE (its reads are not bounded by a checkout, so the rule above cannot stand in for a miss);
  - the jobs of fork-tests.yml that call fork-ci-tests.cjs are exactly NARROW_JOBS and WIDE_JOBS (a new or renamed
    job that runs tooling tests cannot slip past the `**`-only rule).

Test: fork-tooling-select.test.py.
"""
import itertools
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile

CONFIG = '.github/fork-test-select.json'
SELECTOR = 'fork-ci/actions/test-select/test_select.py'
RUNNER = '.github/scripts/fork-ci-tests.cjs'
LIST = '.github/fork-ci-tests.txt'
ENTRIES = 'docs/fork/ci-tests/'   # one `<test>.txt` per test that is not in LIST
SWITCH_OFF = 'off'
# The parts of fork-tests.yml's jobs that run only tooling tests, as the runner matches them (a path prefix; `run by`
# entries are not in a part). fork-tooling-select.test.py checks these against the workflow.
ACTION_PART = ('fork-ci/', '.github/scripts/fork-fleet-walls')
KIT_PART = ('fork-kit/',)
OWN_RUNNER = '.github/workflows/fork-tests.yml'
# The secret scan's own tests: a plain step of the tooling job with a gate of its own (secret_gate).
SECRET_TEST = '.github/scripts/fork-secret-scan.test.sh'
# The seam list's test reads every upstream file the list names, one entry file each (SEAMS + <path>.json).
SEAM_TEST, SEAMS = '.github/scripts/fork-seam-check.test.cjs', 'docs/fork/seams/'
TEST_LIKE = re.compile(r'^(?:\.github/scripts/fork-[^/]*|fork-ci/.*|fork-kit/.*)\.test\.\w+$')
# A test whose reads hold all of these lists the fork's tooling tree: it runs for any change there, and skips on a
# change to the app alone.
TOOLING_TREE = ('.github/**', 'fork-ci/**', 'fork-kit/**')
# What the runner takes for a test file, and for the fork's own one (fork-ci-tests.cjs TEST_DIRS, TEST_FILE, FORK_OWN).
TEST_FILE = re.compile(r'(?:\.github/scripts|fork-ci|fork-kit)/(?:.*/)?[^/]*\.test\.[^./]+')
FORK_OWN = re.compile(r'(?:fork-kit/|fork-ci/|\.github/scripts/fork-)\S*\.test\.\w+')
GATES = ('tooling_tests', 'secret_tests')
# The jobs of fork-tests.yml that run only tooling tests from a sparse checkout (their union bounds what such a test
# can read in CI).
NARROW_JOBS = ('workflows', 'tooling_tests')
# The other jobs that run tooling tests (call fork-ci-tests.cjs), each with why the bound above need not hold for it.
# --check fails when the jobs that call the runner are not exactly these and NARROW_JOBS: a new or renamed job that
# runs tooling tests must be put in one of the two.
WIDE_JOBS = {
    'lint': 'it checks out the whole tree; its one tooling test reads `**` (the whole-tree check below holds that)',
}
RUNNER_CALL = re.compile(r'\bnode\s+(?:\S*/)?fork-ci-tests\.cjs\b')
# Tests run where the whole tree is checked out, whose reads are not `**` (fork-ci-tests.txt `run by` lines): why each
# is safe without the checkout bound.
WHOLE_TREE = {}
# The trace check's exceptions: (test, traced path, why). A traced file is the path; a folder ends in `/`; a glob is
# `glob:<glob>`. Each is a path the test only names, for a file it writes in a temporary folder (not a read of this
# repository: no checkout of its job has it, or the test makes it itself).
FIXTURES = (
    ('fork-kit/review/tests/merge.test.py', '.github/', 'a folder of its temporary repositories'),
    ('fork-kit/review/tests/merge.test.py', 'glob:.github/**', 'a rule in the config of its temporary repositories'),
    ('fork-kit/slot-filler/tests/filler.test.py', 'glob:.github/**', 'a glob of the area map it gives the filler'),
    ('fork-kit/adopt/tests/adopt.test.py', 'fork-ci/', 'a path in the pin URLs, branches and uses: lines it writes'),
    ('fork-kit/adopt/tests/adopt.test.py', 'glob:.github/**/*.*', 'a pinFiles glob in its temporary project'),
    ('.github/scripts/fork-ci-cache-keys.test.cjs', 'pnpm-lock.yaml', 'a hashFiles() expression of its fixture'),
    ('.github/scripts/fork-ci-cache-keys.test.cjs', '.repos/', 'a sparse-checkout line of its fixture'),
    ('.github/scripts/fork-setup-copy-check.test.cjs', 'package.json', 'a file of its temporary workspace'),
    ('.github/scripts/fork-setup-copy-check.test.cjs', 'pnpm-lock.yaml', 'a file of its temporary workspace'),
    ('.github/scripts/fork-setup-copy-check.test.cjs', 'apps/web/', 'a folder of its temporary workspace'),
    ('.github/scripts/fork-tests-drift.test.cjs', 'apps/web/', 'an input value of its fixture workflow'),
    ('.github/scripts/fork-vitest-gc-check.test.cjs', 'package.json', 'a file of its temporary workspace'),
    ('.github/scripts/fork-vitest-gc-check.test.cjs', 'apps/web/', 'a folder of its temporary workspace'),
    ('fork-ci/actions/issue-state/issue_state.test.py', 'glob:.github/*', 'a pattern machines.py matches path names with'),
    ('fork-ci/actions/docs-scope/docs-scope.test.py', 'README.md', 'a file of its temporary repository'),
    ('fork-ci/actions/docs-scope/docs-scope.test.py', 'glob:docs/**', 'a glob of its fixture registry'),
    ('fork-ci/actions/job-changed/job-changed.test.py', 'docs/README.md', 'a file of its temporary repository'),
    ('fork-kit/cleaner/tests/worktrees.test.py', 'README.md', 'a file of its temporary worktrees'),
    ('fork-kit/gardener/tests/checks.test.py', '.t3code/issues.json', 'a file of its temporary project'),
    ('fork-kit/gardener/tests/checks.test.py', '.github/nightly-audit.json', 'a file of its temporary repository'),
    ('fork-kit/gardener/tests/report.test.py', '.gitignore', 'a file of its temporary repository'),
    ('fork-kit/gardener/tests/run.test.py', 'AGENTS.md', 'a file of its temporary repository'),
    ('fork-kit/heavy/tests/install.test.py', 'README.md', 'a README its files name; its job does not check out the '
                                                           'top-level one'),
)

# Tests the trace cannot follow at all, even as a partial trace (test_select.AllTests): {test glob: (stand-in glob,
# why)}. The trace check traces each tracked file of the stand-in glob instead (what the test reaches by a name the
# trace cannot work out) and holds what those files read to the test's reads, FIXTURES keyed by the stand-in file. A
# test the trace cannot follow fails the check unless its reads are `**` or a glob here matches it; a glob that
# matches no such test fails too. Globs, not test names: the trace follows every path this file names, so a test name
# here would pull that test (and what stops its trace) into the trace of every test that reaches this script.
UNTRACED = {
    'fork-kit/gh-apps/tests/*.test.py': (
        'fork-kit/gh-apps/lib/ghapps/*.py',
        'tests/kit_driver.py imports `ghapps.<name>` by a name the test passes (importlib): every module it can '
        'import is in the kit\'s lib/ghapps'),
}
# Files whose text names most of the tree, each with why: a trace that reaches one finds hundreds of paths a test
# never reads (from it, the trace walks every test file it names, and on through what those name).
TRACE_HUBS = {
    '.github/scripts/fork-ci-tests.cjs': 'the tooling-test runner: it names every tooling test and its own tests\' '
                                         'fixtures, so a trace through it walks the whole fork tooling and on into '
                                         'the app files their scripts import',
}
# Tests whose (partial) trace is not held to their reads: {test: the hub of TRACE_HUBS its trace reaches}. Their reads
# are listed in the map and bounded by each job's checkout. The check fails for an
# entry whose test's trace no longer reaches the hub, or finds no read its reads miss: drop it then, and the test is
# held to the map again.
TRACE_EXEMPT = {
    t: '.github/scripts/fork-ci-tests.cjs' for t in (
        '.github/scripts/fork-check-record.test.py',
        '.github/scripts/fork-ci-plan.test.py',
        '.github/scripts/fork-ci-quarantine.test.cjs',
        '.github/scripts/fork-follow-config.test.cjs',
        '.github/scripts/fork-follow-config.test.sh',
        '.github/scripts/fork-follow.test.sh',
        '.github/scripts/fork-interaction-limit.test.sh',
        '.github/scripts/fork-release-workflow.test.py',
        '.github/scripts/fork-release.test.sh',
        '.github/scripts/fork-run-alert.test.sh',
        '.github/scripts/fork-secret-scan.test.sh',
        '.github/scripts/fork-temp-files.test.sh',
        '.github/scripts/fork-tooling-select.test.py',
        '.github/scripts/fork-workflow-triggers.test.cjs',
        # They pin fork-checks.yml's call from Fork tests full (owner 12-18), so they read or name
        # fork-tests-full.yml, which calls fork-tests.yml and through it the runner; they run neither.
        '.github/scripts/fork-schema-check.test.cjs',
        '.github/scripts/fork-upstream-files-check.test.cjs',
        'fork-kit/agent-guards/tests/kitcmds.test.py',
        # The launcher names the runner for its CI lane. These tests read the launcher's contract or exercise the
        # fleet's desk, refresh and isolation paths, without running the repository's tooling suite through it.
        '.github/scripts/fork-fleet-desk-agent.test.py',
        '.github/scripts/fork-fleet-desk-seed.test.py',
        '.github/scripts/fork-fleet-desk.test.py',
        '.github/scripts/fork-fleet-refresh.test.py',
        '.github/scripts/fork-fleet-walls-contract.test.py',
        '.github/scripts/fork-fleet-walls-wsl2.test.py',
        '.github/scripts/fork-fleet-walls.test.py',
        'fork-kit/ci-lane/tests/parts.test.py',
        'fork-kit/desk/tests/install.test.py',
        'fork-kit/desk/tests/windows.test.py',
        'fork-kit/runner-pool/tests/pool.test.py',
        # These list or exercise the tooling tree, or check repositories they make; none runs the suite through the runner.
        '.github/scripts/fork-ci-release-cleanup.test.py',
        '.github/scripts/fork-ci-release.test.py',
        '.github/scripts/fork-ci-tests.test.cjs',
        '.github/scripts/fork-contracts.test.py',
        '.github/scripts/fork-fleet.test.py',
        '.github/scripts/fork-git-retry.test.py',
        '.github/scripts/fork-merge-skip.test.cjs',
        '.github/scripts/fork-owned-paths.test.py',
        '.github/scripts/fork-seam-check.test.cjs',
        '.github/scripts/fork-server-shards.test.cjs',
        '.github/scripts/fork-test-seconds.test.cjs',
        'fork-ci/actions/pr-queue/review_judge.test.py',
    )
}


class All(Exception):
    """Every tooling test runs; the message says why."""


def switched_off(switch):
    """Is a kill switch (a repository variable; None or empty: not set) off?"""
    return (switch or '').strip().lower() == SWITCH_OFF


def run_by(root):
    """{test: the file that runs it}: the list's `<test> run by <file>` lines. ValueError: another line, or none."""
    out = {}
    with open(os.path.join(root, LIST), encoding='utf-8') as f:
        for line in f:
            line = line.split('#')[0].strip()
            m = re.fullmatch(r'(\S+)\s+run by\s+(\S+)(?:\s+(?:unittest|ok lines))?', line)
            if m:
                out[m.group(1)] = posixpath.normpath(m.group(2))
            elif line:
                raise ValueError(f'{LIST}: cannot read {line!r}')
    if not out:
        raise ValueError(f'{LIST} names no test')
    return out


def tooling_tests(root):
    """Read the unsplit inventory from the git index, independent of what either sparse checkout materializes.
    --check compares it to the runner's own list."""
    tracked = load_ts(root).tracked_files(root)
    entries = sorted(f for f in tracked if f.startswith(ENTRIES) and f != ENTRIES + 'README.md')
    odd = [f for f in entries if not f.endswith('.txt')]
    if odd or not entries:
        raise ValueError(f'{odd[0]} is not an entry' if odd else f'{ENTRIES} has no entry')
    listed = [t for t, by in run_by(root).items() if by == OWN_RUNNER and FORK_OWN.fullmatch(t)]
    listed += [f[len(ENTRIES):-len('.txt')] for f in entries]
    return [t for t in listed if t in tracked and TEST_FILE.fullmatch(t)]


def in_tooling_job(t, runs):
    """Does the original tooling part or a separate step in that job own t, before balancing?"""
    return (t == SECRET_TEST or t.startswith(KIT_PART) and runs.get(t, OWN_RUNNER) == OWN_RUNNER
            or t not in runs and t.startswith(ACTION_PART))


def changed_paths(root, path):
    """The changed paths in the ci-changes action's file. All when the file is not what that action writes today: a
    list read in the wrong format is one long path that only `**` matches, so nearly no test would run."""
    try:
        with open(path, encoding='utf-8', newline='') as f:
            text = f.read()
    except OSError:
        raise All('no changed paths (ci-changes could not diff)')
    except ValueError:
        raise All('the changed paths are not UTF-8')
    if not text:
        raise All('the change lists no path')
    if not text.endswith('\0'):
        raise All('the changed paths are not `git diff -z` output (a NUL after each path)')
    ts = load_ts(root)
    try:
        return ts.changed_list(path, ts.tracked_files(root))
    except ts.AllTests as e:
        raise All(str(e))


def secret_gate(root, event, changed_path, switch, verify_base=''):
    """'true' unless this is a pull request (or a push's post-merge range, `verify_base`) that changes none of the
    scanner's own files (the map's reads of its tests), whatever else it runs: Fork tests full always runs them.
    Anything unclear is 'true'."""
    narrow = event == 'pull_request' or (event == 'push' and bool(verify_base))
    if not narrow or switched_off(switch):
        return 'true'
    try:
        changed = changed_paths(root, changed_path)
        ts = load_ts(root)
        loaded = ts.load_config(root, CONFIG)
        every = ts.universe(loaded[0], ts.tracked_files(root))
        rxs = [ts.docs_scope.glob_re(g) for g in ts.declared_of(loaded[4], every, CONFIG)[SECRET_TEST][0]]
        return 'false' if changed and rxs and not any(r.match(c) for c in changed for r in rxs) else 'true'
    except (Exception, SystemExit):
        return 'true'


def gates(chosen, runs, secret):
    """{gate: 'true'|'false'}: does the tooling job have a test to run (chosen: None for every test), and are the
    secret scan's among them?"""
    some = chosen is None or secret == 'true' or any(in_tooling_job(t, runs) for t in chosen if t != SECRET_TEST)
    return {'tooling_tests': 'true' if some else 'false', 'secret_tests': secret}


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
        # actions/checkout, or the fork's retried one (fork-ci/actions/checkout, #2191): the same sparse-checkout input.
        if re.match(r'^\s+(?:-\s+)?uses:\s+(?:actions|scuttletoby/t3code/fork-ci/actions)/checkout@', line):
            j['checkouts'] += 1
        m = re.match(r'^(\s+)sparse-checkout:\s*\|\s*$', line)
        if m:
            pats, ind = [], len(m.group(1))
            for nxt in lines[i + 1:]:
                if not nxt.strip():
                    continue   # a `|` block keeps the lines after a blank one, and actions/checkout uses them all
                if len(nxt) - len(nxt.lstrip()) <= ind:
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


def runner_jobs(root):
    """The jobs of fork-tests.yml with a (non-comment) line that runs fork-ci-tests.cjs: the jobs that run tooling
    tests."""
    with open(os.path.join(root, OWN_RUNNER), encoding='utf-8') as f:
        lines = f.read().split('\n')
    out, job, in_jobs = set(), None, False
    for line in lines:
        if re.match(r'^\S', line):
            in_jobs, job = line.rstrip() == 'jobs:', None
            continue
        m = re.match(r'^  ([A-Za-z0-9_-]+):\s*$', line)
        if m:
            job = m.group(1) if in_jobs else None
            continue
        if job and not line.lstrip().startswith('#') and RUNNER_CALL.search(line):
            out.add(job)
    return out


def in_checkout(pats):
    """A function of one path: is it in a sparse checkout of these patterns ([]: the whole tree)? The last matching
    pattern decides; a pattern matches the path or a folder above it (a folder-only one: only a folder above it).
    Neighbours of the same sign are one regex, tried from the last group up: --check asks this of every tracked file."""
    if not pats:
        return lambda path: True
    groups = []
    for neg, group in itertools.groupby(pats, key=lambda p: p[0]):
        # The pattern must end where a folder above the path ends (before a `/`), or at the path's own end.
        any_of = '|'.join(f'(?:{rx.pattern})' + ('(?=/)' if folder_only else r'(?=/|\Z)')
                          for _, rx, folder_only in group)
        groups.append((not neg, re.compile(any_of)))
    groups.reverse()
    return lambda path: next((got for got, rx in groups if rx.match(path)), False)


def names_of(reads):
    """The globs of a test's reads that tell who reads a path. A test that reads the whole tree, or the whole tooling
    tree, says nothing about who else reads a path in it; nor does a scanner of a tooling root (a test whose every
    read lies inside a root of TOOLING_TREE it reads whole, such as one that reads `fork-kit/**`): its other reads
    still name their paths."""
    if set(TOOLING_TREE) <= set(reads):
        return set()
    roots = {g for g in reads if g in TOOLING_TREE}
    rest = {g for g in reads if g != '**' and g not in roots}
    if roots and all(any(g.startswith(r[:-2]) for r in roots) for g in rest):
        return rest
    return rest | roots


def star_only(root, changed):
    """The changed paths that are not a map test, that no read of the map but `**` names (nor its no_test_reads), and
    that a NARROW_JOBS job checks out."""
    ts = load_ts(root)
    loaded = ts.load_config(root, CONFIG)
    every = ts.universe(loaded[0], ts.tracked_files(root))
    declared = ts.declared_of(loaded[4], every, CONFIG)
    named = {g for t in every for g in names_of(declared.get(t, ((), ''))[0])}
    named |= {g for g, _ in loaded[6]['no_test_reads']}   # the map's word that no test reads it: named too
    rxs = [ts.docs_scope.glob_re(g) for g in sorted(named)]
    narrow = [in_checkout(p) for p in checkouts(root).values()]
    return [c for c in changed if c not in every and not any(r.match(c) for r in rxs)
            and any(has(c) for has in narrow)]


def choose(root, event, base_ref, default_branch, switch, event_path, changed_path, verify_base=''):
    """(chosen test files or None for every test, reason). `verify_base`: a push to main's post-merge check (#862
    S5) chooses as a pull request does, from the change since that commit (`changed_path` holds it)."""
    try:
        push = event == 'push' and bool(verify_base)
        if event != 'pull_request' and not push:
            raise All(f'a {event or "(no event)"} run runs every tooling test')
        if switched_off(switch):
            raise All('FORK_CI_TOOLING_SELECT is off')
        if not push:
            if not default_branch or base_ref != default_branch:
                raise All(f'a pull request into {base_ref or "(none)"}, not {default_branch or "(none)"}: '
                          'its change is not against the default branch')
            try:
                with open(event_path, encoding='utf-8') as f:
                    pull = json.load(f)['pull_request']
                armed = pull.get('auto_merge') is not None
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                raise All(f'cannot read the pull request\'s labels ({type(e).__name__})')
            if armed:
                raise All('the pull request\'s auto-merge is on: GitHub merges it on this run\'s green')
        changed = changed_paths(root, changed_path)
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
        try:
            unmapped = [t for t in tooling_tests(root) if t not in known]
        except (OSError, ValueError) as e:
            raise All(f'cannot read the list of tooling tests ({e})')
        tracked = set(load_ts(root).tracked_files(root))
        if SEAM_TEST in known and SEAM_TEST not in chosen and any(f'{SEAMS}{c}.json' in tracked for c in changed):
            chosen.append(SEAM_TEST)
            reason += f'; and {SEAM_TEST} (the seam list names a changed file)'
        if unmapped:
            reason += f'; and {len(unmapped)} the map does not name (they run on every pull request)'
        return chosen + unmapped, reason
    except All as e:
        return None, str(e)
    except (Exception, SystemExit) as e:   # anything nobody foresaw (the selector's own load exits): every test
        return None, f'the tooling selection failed ({type(e).__name__}: {e})'


def app_only(root):
    """(outputs, reason) of an app-only release run (APP_ONLY=true; fork-release.yml): the tooling tests of the short
    jobs (workflows, lint) and none of the tooling job's (the kit, action, fleet walls and root tests and the secret
    scan's: they test host tools, which ship in Fork CI release; their pull requests ran them, the night runs them
    all). Every app job runs. Fail closed: anything it cannot read runs every test."""
    try:
        runs = run_by(root)
        chosen = [t for t in tooling_tests(root) if not in_tooling_job(t, runs)]
    except (Exception, SystemExit) as err:
        return {'tooling': 'all', **gates(None, {}, 'true')}, f'every tooling test: cannot list them ({err})'
    return ({'tooling': json.dumps(chosen, separators=(',', ':')), **gates(chosen, runs, 'false')},
            'app-only release: the short jobs\' tooling tests, no tooling job')


def split_plan(root, selection, gate, switch, attempt, secret):
    """Keep the original inventory independent of the runner's two sparse working trees."""
    runs = run_by(root)
    tests = tooling_tests(root)
    ordinary = sorted(t for t in tests if t not in runs)
    chosen = tests if selection == 'all' else json.loads(selection)
    if (not ordinary or not isinstance(chosen, list) or not set(chosen) <= set(tests)
            or len(set(chosen)) != len(chosen) or gate not in ('true', 'false')
            or secret not in ('true', 'false')):
        raise ValueError('incomplete tooling inventory or invalid selection')
    if gate == 'false' and any(in_tooling_job(t, runs) for t in chosen if t != SECRET_TEST):
        raise ValueError('selected tooling tests have no runner')
    balance = gate == 'true' and not switched_off(switch)
    secret = secret == 'true'
    result = subprocess.run(['node', RUNNER, '--partition'], cwd=root, text=True, stdout=subprocess.PIPE,
                            input=json.dumps({'tests': tests, 'ordinary': ordinary, 'balance': balance,
                                              'secret': secret}),
                            check=True, env={**os.environ, 'FORK_CI_TEST_SELECT': selection})
    part = json.loads(result.stdout)
    return {'v': 1, 'attempt': attempt, 'selection': selection, 'ordinary': ordinary, 'own': part['own'],
            'secret': secret, 'mode': 'balanced' if balance else 'fixed', 'moved': part['moved']}


def job_checkouts(t, runs, outs):
    """The sparse checkouts of the fork-tests.yml jobs that run test t, or None when one of them (or a job elsewhere,
    for a `run by` test) may have the whole tree."""
    if t in runs and not in_tooling_job(t, runs):
        return None
    pats = [outs.get('tooling_tests' if in_tooling_job(t, runs) else 'workflows')]
    if t not in runs and in_tooling_job(t, runs):
        pats.append(outs.get('workflows'))
    return None if any(not p for p in pats) else pats


def left_out(root):
    """The tracked files this checkout's own sparse list leaves out: git marks them (skip-worktree, `S`) and they are
    not on disk. A file deleted from disk has no such mark; a whole checkout has none."""
    out = load_ts(root).git('ls-files', '-t', '-z', cwd=root).split('\0')
    return frozenset(x[2:] for x in out if x.startswith('S ') and not os.path.lexists(os.path.join(root, x[2:])))


def traced(ts, graph, f, unseen):
    """graph.inputs(f, unseen); AllTests too when a file it found is in the index but gone from disk and not unseen (the
    graph takes a missing file without a script's ending for data, and would not say that it could not look into it)."""
    got = graph.inputs(f, unseen)
    gone = sorted(x for x in got[0] if x in graph.repo.tracked and x not in unseen
                  and not os.path.lexists(os.path.join(graph.repo.root, x)))
    if gone:
        raise ts.AllTests(f'{gone[0]}, a test input, is in the git index but not on disk')
    return got


def trace_gaps(root):
    """The trace check (see the docstring): one line per traced read the map lacks, per test the trace cannot follow
    without a `**` read or an UNTRACED entry, per stale FIXTURES, UNTRACED or TRACE_EXEMPT entry, and per test of a
    whole-tree job that neither reads `**` nor is in WHOLE_TREE. A test with marks (inputs the trace cannot place) is
    checked too: a mark means the trace may have missed a read, not that what it found is wrong."""
    ts = load_ts(root)
    tests, always, roots, _, inputs, follow, _ = ts.load_config(root, CONFIG)
    tracked = ts.tracked_files(root)
    every = ts.universe(tests, tracked)
    declared = ts.declared_of(inputs, every, CONFIG)
    graph = ts.Graph(ts.Repo(root, tracked, ()), roots, {}, ts.follow_of(follow, tracked, CONFIG), partial=True)
    always_rx = [ts.docs_scope.glob_re(g) for g, _ in always]
    fixtures = {(t, p) for t, p, _ in FIXTURES}
    lines, used, exempt_gaps, used_untraced = [], set(), set(), set()
    runs = run_by(root)
    try:
        outs = checkouts(root)
    except (OSError, ValueError):
        outs = {}   # check() reports it; every traced read counts then
    here, unseen_by = left_out(root), {}
    has = {id(pats): in_checkout(pats) for pats in outs.values()}
    for t in every:
        reads = declared.get(t, ((), ''))[0]
        there = job_checkouts(t, runs, outs)
        # What the trace does not follow: the files no job that runs the test checks out, the same in every checkout
        # this runs in. A test of a whole-tree job: the files this checkout leaves out (none in the lint job's).
        # A file that is missing for any other reason stops the trace (AllTests), which fails the check.
        if there is None:
            unseen = here
        else:
            key = tuple(id(c) for c in there)
            if key not in unseen_by:
                unseen_by[key] = frozenset(f for f in tracked if not any(has[id(c)](f) for c in there))
            unseen = unseen_by[key]
        rxs = [ts.docs_scope.glob_re(g) for g in reads] + always_rx
        untraced = [k for k in UNTRACED if ts.docs_scope.glob_re(k).match(t)]
        try:
            units = [(t, traced(ts, graph, t, unseen))]
            hub = TRACE_EXEMPT.get(t)
            if hub is not None and hub not in units[0][1][0]:
                lines.append(f'TRACE_EXEMPT {t}: its trace no longer reaches {hub} (drop the entry)')
        except ts.AllTests as e:
            if '**' in reads:
                continue   # it reads everything: nothing to miss
            if not untraced:
                lines.append(f'{t}: the trace cannot follow it ({e}); its reads in {CONFIG} must be `**`, or UNTRACED '
                             f'in fork-tooling-select.py must match it, with the files that stand in for it')
                continue
            used_untraced.update(untraced)
            stand_in = UNTRACED[untraced[0]][0]
            rx = ts.docs_scope.glob_re(stand_in)
            files = [f for f in sorted(tracked) if rx.match(f)]
            if not files:
                lines.append(f'UNTRACED {untraced[0]}: its stand-in glob {stand_in} names no file')
            units = []
            for f in files:
                try:
                    units.append((f, traced(ts, graph, f, unseen)))
                except ts.AllTests as e2:
                    lines.append(f'{t}: UNTRACED stand-in {f} cannot be traced either ({e2})')
        for key, (files, dirs, globs, _) in units:
            seen = ([(f, f) for f in files if f != key] + [(d + '/', d + '/x') for d in dirs]
                    + [('glob:' + g, g.replace('*', 'x')) for g in globs if g not in reads and not g.startswith('**/')])
            for name, probe in sorted(seen):
                if (key, name) in fixtures:
                    used.add((key, name))
                elif there is not None and not any(has[id(c)](probe) for c in there):
                    continue   # no job that runs it checks the path out: in CI the test cannot read it
                elif not any(r.match(probe) for r in rxs):
                    if t in TRACE_EXEMPT:
                        exempt_gaps.add(t)
                        continue
                    via = '' if key == t else f' (through its UNTRACED stand-in {key})'
                    lines.append(f'{t}: the trace reads {name}{via}, which its reads in {CONFIG} do not cover (add '
                                 f'it, or to FIXTURES in fork-tooling-select.py when the test only names it)')
    lines += [f'FIXTURES ({t}, {p}): the trace no longer finds it (drop the entry)' for t, p in sorted(fixtures - used)]
    lines += [f'UNTRACED {k}: matches no test the trace cannot follow (drop the entry)'
              for k in sorted(set(UNTRACED) - used_untraced)]
    lines += [f'TRACE_EXEMPT {t}: its trace finds no read its reads miss (drop the entry)'
              for t in sorted(set(TRACE_EXEMPT) - exempt_gaps)]
    lines += [f'TRACE_EXEMPT {t}: {h} is not in TRACE_HUBS' for t, h in sorted(TRACE_EXEMPT.items())
              if h not in TRACE_HUBS]
    for t in every:
        narrow = t not in runs or in_tooling_job(t, runs)
        if not narrow and '**' not in declared.get(t, ((), ''))[0] and t not in WHOLE_TREE:
            lines.append(f'{t}: run where the whole tree is checked out, but its reads are not `**` and WHOLE_TREE '
                         f'does not name it')
    lines += [f'WHOLE_TREE {t}: not a test of the map run in a whole-tree job (drop the entry)'
              for t in sorted(WHOLE_TREE) if t not in every or t not in runs]
    return list(dict.fromkeys(lines))


def check(root):
    """(ok, lines): the runner runs every test of the map, the map has no gap, tooling_tests() is the runner's list, the
    trace check finds nothing, and the narrow jobs' checkouts can be read. A test the map does not name: a notice."""
    p = subprocess.run(['node', os.path.join(root, RUNNER), '--tooling-tests'], capture_output=True, text=True,
                       cwd=root)
    if p.returncode != 0:
        return False, [f'{RUNNER} --tooling-tests failed: {(p.stdout + p.stderr).strip()[-400:]}']
    runs = [x for x in p.stdout.split('\n') if x]
    try:
        known = set(universe(root))
    except SystemExit as e:
        return False, [str(e)]
    unmapped = [t for t in runs if t not in known]
    # The selector's own check is strict (a test its config misses is an error): it gets the tests the map names.
    rc, text = selector(root, ['--check-config'] + [a for t in runs if t in known for a in ('--runs', t)])
    lines = text.splitlines()
    if unmapped:
        lines.append(f'::notice title=tooling test map::{len(unmapped)} tooling tests run on every pull request until '
                     f'the map names them ({CONFIG}: tests and inputs): {", ".join(unmapped)}')
    if rc != 0:
        return False, lines
    try:
        differ = sorted(set(tooling_tests(root)) ^ set(runs))
    except (OSError, ValueError) as e:
        return False, lines + [f'cannot read the list of tooling tests: {e}']
    if differ:
        return False, lines + [f'{t}: only one of tooling_tests() in fork-tooling-select.py and {RUNNER} '
                               f'--tooling-tests lists it' for t in differ]
    try:
        whole = [j for j, pats in checkouts(root).items() if not pats]
    except (OSError, ValueError) as e:
        return False, lines + [f'the sparse checkouts of {OWN_RUNNER} cannot be read: {e}']
    gaps = trace_gaps(root) + [f'{j}: checks out the whole tree; NARROW_JOBS names only sparse ones' for j in whole]
    try:
        calls = runner_jobs(root)
    except OSError as e:
        calls = set()
        gaps.append(f'cannot read {OWN_RUNNER}: {e}')
    listed = set(NARROW_JOBS) | set(WIDE_JOBS)
    gaps += [f'{j}: runs tooling tests (calls fork-ci-tests.cjs), but neither NARROW_JOBS nor WIDE_JOBS names it'
             for j in sorted(calls - listed)]
    gaps += [f'{j}: in NARROW_JOBS or WIDE_JOBS, but no line of it in {OWN_RUNNER} calls fork-ci-tests.cjs'
             for j in sorted(listed - calls)]
    return not gaps, lines + (gaps or ['trace check: every traced read is in the map'])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    root = os.path.abspath(os.environ.get('FORK_TOOLING_ROOT') or '.')
    if argv == ['--split']:
        env = os.environ
        plan = split_plan(root, env['TOOLING'], env['TOOLING_JOB'], env.get('BALANCE'), int(env['GITHUB_RUN_ATTEMPT']),
                          env['SECRET_TESTS'])
        plan['sha'] = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
        plan['run_id'] = env['GITHUB_RUN_ID']
        print(f"Tooling split: {plan['mode']}, {len(plan['moved'])} moved to workflows")
        with open(env['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
            f.write('split=' + json.dumps(plan, separators=(',', ':')) + '\n')
        return 0
    if argv == ['--check']:
        ok, lines = check(root)
        print('\n'.join(lines))
        if not ok:
            print(f'::error title=tooling test map::{CONFIG} does not match the tooling tests (see the log)')
        return 0 if ok else 1
    if argv:
        raise SystemExit('usage: fork-tooling-select.py [--check|--split]')
    e = os.environ.get
    if e('APP_ONLY') == 'true':
        out, reason = app_only(root)
        print(reason)
        print(' '.join(f'{k}={out[k]}' for k in GATES))
        gh = e('GITHUB_OUTPUT')
        if gh:
            with open(gh, 'a', encoding='utf-8') as f:
                f.write(''.join(f'{k}={v}\n' for k, v in out.items()))
        return 0
    changed_path = e('CHANGED_PATHS') or os.path.join(e('RUNNER_TEMP') or '.', 'changed-paths')
    chosen, reason = choose(root, e('EVENT_NAME', ''), e('BASE_REF', ''), e('DEFAULT_BRANCH', ''),
                            e('FORK_CI_TOOLING_SELECT', ''), e('PR_EVENT_PATH') or e('GITHUB_EVENT_PATH', ''), changed_path,
                            e('VERIFY_BASE', ''))
    secret = secret_gate(root, e('EVENT_NAME', ''), changed_path, e('FORK_CI_TOOLING_SELECT', ''), e('VERIFY_BASE', ''))
    if chosen is None:
        out = {'tooling': 'all', **gates(None, {}, secret)}
        print(f'every tooling test: {reason}')
    else:
        out = {'tooling': json.dumps(chosen, separators=(',', ':')), **gates(chosen, run_by(root), secret)}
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
