# test-select

A composite action that answers one question about a pull request: **which test files can its change reach?** A
test file runs when a changed path is one of its inputs; the rest need not run on that pull request. Anything it
cannot work out runs every test (or, when it is one test's own unknown, always runs that test). A push picks the same
way from what it pushed ([The change on push](#the-change-on-push)); every other run (a merge queue, a schedule, a
manual run) runs every test.

It is the general half. The project half is a JSON config in the calling repository: the test files, the paths that
always run every test (the runner, shared helpers and fixtures), and extra folders imports load from.

## Usage

Pin a release commit by its full SHA, never a commit of main ([why](../../README.md#pinning)):

```yaml
jobs:
  tooling:
    steps:
      - uses: actions/checkout@<sha> # the default ref: on pull_request GitHub's merge commit ($GITHUB_SHA)
        with: { fetch-depth: 0 } # the merge base (a push: its before commit) must be there
      - id: select
        uses: scuttletoby/t3code/fork-ci/actions/test-select@<release sha> # ci/vN
        with:
          config: .github/test-select.json # default
          # base: <sha>   # optional, a push only: pick from this commit instead of the event's before
      - env:
          ALL: ${{ steps.select.outputs.all }}
          LIST: ${{ steps.select.outputs.list }}
        run: |
          if [ "$ALL" != false ]; then python3 run_tests.py tests/test_*.py   # every test (also: output missing)
          elif [ -s "$LIST" ]; then mapfile -t files < "$LIST"; python3 run_tests.py "${files[@]}"
          else echo "no tool test touched"; fi
```

Always test `all != 'false'`, never `all == 'true'`: a missing or empty output then means "every test". The list file
holds every test when `all` is not `false`, so a caller may also just run the list.

### Outputs

| Output   | Value                                                                                      |
| -------- | ------------------------------------------------------------------------------------------ |
| `all`    | `false` only when a pull request's or a push's tests were picked; `true` for every test    |
| `count`  | how many test files the list holds                                                         |
| `total`  | how many test files the config names                                                       |
| `list`   | a file with the test files to run, one per line, in config order                           |
| `reason` | one line: `selected N of M test files`, `no tool test touched: ...` or `all M test files:` |

The step log then prints one line per chosen test with the changed path it takes in. Control characters and bytes
that are not UTF-8 in a file name are printed escaped, so a file name can neither start a `::workflow-command::` line
nor add an output.

### Config

```json
{
  "tests": ["tests/test_*.py", "tools/check/test_install.py"],
  "always_all": [
    { "glob": "tests/run_tests.py", "why": "the test runner" },
    { "glob": "tests/_*.py", "why": "a shared test helper" },
    { "glob": "tests/fixtures/**", "why": "shared fixtures" }
  ],
  "always_run": [{ "glob": "tests/test_inventory.py", "why": "reads file names from a data file" }],
  "inputs": [{ "test": "tests/test_backup.py", "reads": [], "why": "lists only its temp folders" }],
  "follow_calls": [
    { "glob": "tools/build.py", "why": "most tool tests import it, each for a few functions" }
  ],
  "import_roots": ["lib"]
}
```

- `tests`: globs from the repository root (`**/` any folders, `*` and `?` inside one name) or literal paths, in the
  order the list keeps. A literal path that is not in the repository, or a glob that matches no file of it, fails the
  step (a renamed or moved test must be renamed here too; it would otherwise drop out of every run, green).
- `always_all`: a changed path that matches one runs every test, with its `why` in the log. List what tests read in
  ways the action cannot see: a runner, helpers every test loads, fixture folders, data files whose names come from
  data.
- `always_run`: test files (globs over `tests`' files) that run on every pull request, with their `why` in the log:
  a test the [trace check](#trace-check) shows reading files the action cannot place. A glob that matches no test
  file fails the step (a renamed test must be renamed here too).
- `inputs`: what a test reads that the action cannot see, declared: `test` (a glob over `tests`' files), `reads`
  (globs; may be empty) and `why`. The test's own "always runs" reasons from its own file then give way to `reads`:
  a changed path that matches one picks it, and the log says `(declared in inputs)`. A reason from any other file it
  reaches still runs it always. Use it for a test that lists folders the action cannot work out but that are not the
  repository (its temporary folders, passed to helpers as parameters). A wrong declaration is a miss the
  [trace check](#trace-check) reports. A `test` glob that matches no test file fails the step.
- `follow_calls`: large shared Python modules (globs over the repository's `.py` files) whose top-level functions
  count only for the tests that can reach them. Without it, a test that imports the module takes in every path the
  module names; with it, a path named inside a top-level function counts only when the function is reached:
  - module-level code, classes (their bodies run on import), decorated functions (a decorator may register them) and
    dunder functions (`__getattr__`) always count, and so does every import the module makes;
  - a function is reached when that code, a reached function, or any other file among the test's inputs says its
    name: in code, an import, an attribute (`build.make_x`), a keyword, or a word in a string, a script or a data
    file (`mock.patch('tools.build.make_x')`, `python3 -c '...'` in a shell file). The test's inputs include every
    tracked file under a folder it lists and matching a glob it names (and its `inputs` in this config), and what
    those import or name. Names, not a call graph: a name in common use picks more tests, never fewer;
  - a name it cannot work out counts the whole module: `getattr`/`setattr`/`hasattr`/`delattr` with a name that is
    not a written string, `operator.attrgetter`/`methodcaller` or `__getattribute__` likewise, any of these passed
    on as a value or imported under another name, `globals()`, `locals()`, `vars()`, `dir()`, `eval`, `exec`,
    `inspect.getmembers`, `.__dict__` or `sys.modules`, anywhere in the module or in the test's other inputs (in a
    shell or JavaScript input, any such call, as its text is not parsed); so does a file under a listed folder that
    does not parse or imports a module it cannot find;
  - a change to the module itself still picks every test that imports it.

  The [trace check](#trace-check) measures it as it measures the rest. A glob that matches no tracked `.py` file
  fails the step.

- `import_roots`: folders searched for imports after the importing file's folder and the `sys.path` entries it can
  work out (code that loads from an install path that mirrors a repository folder).
- `include`: optional list of repository globs for JSON fragment files (for example `["tools/*/test-select.json"]`),
  so each tool can keep its own `tests`, `inputs` and `always_run` entries without editing the shared config. Fragments
  are discovered from git's tracked files in sorted path order, may hold only `tests`, `inputs` and `always_run` (non-empty
  object), and cannot duplicate entries across files or resolve to a test already listed by another file (fail closed).
  A change to any file matching an `include` glob always runs every test.

A change to the config itself, to an included fragment, or to a workflow file (`.github/workflows/`), always runs every test.

### Declared mode

`"mode": "declared"` traces nothing. Use it where tracing cannot follow how the tests reach their inputs: modules
loaded by a computed name (`importlib.import_module('pkg.' + name)`), folders a caller passes in, installed scripts
that import repository code. Each test's inputs are then its own file plus the `reads` of its `inputs` entry, and
the config says the rest:

```json
{
  "mode": "declared",
  "tests": ["tools/*/tests/*.test.py"],
  "always_all": [{ "glob": "tools/common/**", "why": "every tool loads it" }],
  "inputs": [
    {
      "test": "tools/backup/tests/*.test.py",
      "reads": ["tools/backup/**", "config/hosts.json"],
      "why": "the backup tool and the host list its tests load"
    }
  ],
  "no_test_reads": [{ "glob": "apps/**", "why": "the app: its own CI tests it" }]
}
```

- Every test needs an `inputs` entry (`reads` may list folders in other places). A test without one fails the step,
  so a new test file cannot quietly drop out of every pull request.
- A `reads` or `no_test_reads` glob that names no file of the repository fails the step (a renamed file must be
  renamed here too).
- `no_test_reads`: paths no test reads. A changed path that is no test file, no test's read and none of these is
  **unmapped** and runs every test (fail closed: a new shared file nobody declared never picks none).
- `import_roots` and `follow_calls` belong to the traced mode and fail the step here.
- `--check-config` also reports every gap above, one line each.

### Checking the config against the full run

A project's own test that the config names exactly the files its full run runs can match more widely than the
selector does (Python's `fnmatch` lets `*` cross a `/`), and `git ls-files` lists an unmerged file once per stage
during a conflict. Use the selector's check instead, with its own matching and each tracked file once:

```sh
python3 -I fork-ci/actions/test-select/test_select.py --check-config --runs 'tests/test_*.py' --runs tools/check/test_install.py
```

`--runs` (repeat it) is what the full run runs: globs as above or paths. Exit 0 when the config's tests are exactly
those files; 1, naming each file, when the full run runs one the config misses (no pull request would pick it) or
the config names one the full run does not run. It also checks the rest of the config as a run would (an
`always_run`, `inputs` or `follow_calls` glob that names nothing).

## What counts as an input

Worked out from the checkout on every run (never cached, so it cannot go stale), starting at each test file:

- the test file itself;
- **Python**: every import that is a file of the repository, searched in the order Python searches: the importing
  file's folder, the `sys.path` entries it can work out (`sys.path.insert`/`append`, under any alias; one list for
  the whole process), `import_roots`; a module more than one of them holds counts in each. Relative imports and
  packages (`__init__.py`, also `from . import x`), `importlib.import_module`, `__import__`, `python -m`/
  `runpy.run_module` (in a list or a command string) with a name it can work out; each followed to its own inputs.
  A bare `run_module(...)` or `import_module(...)` counts only when the file imports it from `runpy` or `importlib`
  (also under an alias): a function of its own by that name is just a function. A module loaded from a path
  (`importlib.util.spec_from_file_location`, `importlib.machinery.SourceFileLoader`, `runpy.run_path`) whose last
  part is computed (`os.path.join(TOOLS, f"{name}.py")`) follows each `.py` file directly in that folder (that the
  known start of the name allows) where the folder counts as an input (below): a load is an import, not a read;
- every path a Python file names that the action can work out: string literals, `__file__`, `os.path.join`,
  `dirname`, `abspath`, `pathlib` `/`, `.parent`, `.parents[n]`, `.joinpath`, f-strings, `+`, `'/'.join`,
  `.format`, `%`, `a or b` and `a if c else b` (each side), a loop variable over a literal list (each element), a
  function's return values, through names by Python's scope rule (every assignment counts; `global`; `with ... as`;
  `self.x`), and a name imported from a repository module (`from tools import ROOT`, `tools.ROOT`): its value there.
  Then:
  - a path that names a file is an input (a script it runs is followed the same way);
  - a folder counts with everything under it only when the file lists it (`os.walk`, `os.listdir`, `glob`, `.glob`,
    `.rglob`, `.iterdir`, `shutil.copytree`); a folder only named is a base for other paths; a `.glob` method lists its
    own value (`(RUN / "x").glob("*")`), never the working directory as `glob.glob("*")` does;
  - a glob with a known folder (`docs/*.md`) takes in the changed paths it matches; one that starts with a wildcard
    names no place;
  - a known folder with an unknown rest (`ROOT / "plugins" / name`, also `os.path.join(TOOLS, f"{name}.py")`) takes
    in that folder; for a folder the file is inside (its own folder or the root), see the next section;
  - an unknown start with a known rest (a parameter, `Path.cwd()`, `os.getcwd()`, an environment variable, `x +=
    "/name"`, a path built part by part in a loop, joined onto `"/data/b.json"`) takes in every repository path that
    ends in that rest (`**/data/b.json`; a listed one, everything under such folders); a rest without a `/` before
    it is not placed: see the next section;
  - text with a space, quote, `(` or `$` is a message or a shell line, not a path; a temporary folder the test makes
    (`tempfile`) and paths under it are not the repository;
- **shell and JavaScript files** it reaches (`.sh`, `.bash`, `.mjs`, `.cjs`, `.js`, or such a `#!` line): every word
  that names a file of the repository, relative to the file or the root, followed the same way; `$HERE/x`,
  `${DIR}/x` and `$(dirname "$0")/x` resolve when the variable is set from the script's own folder (`dirname "$0"`,
  `BASH_SOURCE`, `readlink -f`, `cd ... && pwd`); after any other variable (`"${ROOT:-/srv/app}/tools/x.sh"`) a rest
  that names a repository file (from the script's folder or the root) takes that file in; a folder word takes in the
  folder unless the file is inside it;
- **symlinks**: a tracked link (to a file or a folder) counts as its target too, both ways: a change to the target
  picks every test that reaches the link, and a change to the link picks the tests that reach the target.

A deleted path counts as present, so a test that still names a deleted or renamed file runs (and fails there).

## A test always runs on a pull request when

The step log names the reason (`run X: always (file:line: why)`):

- its own file lists the repository (`git ls-files`), lists a folder it cannot work out, builds a path under its own
  folder or the root that it cannot work out (`HERE / name`, `f"{ROOT}/{x}"`), lists a folder with an unknown start
  and a relative rest, or (shell) uses a path from a variable not set from its own folder;
- its own file starts a listing process (`find`, `ls`, `tree`, `du`, `grep -r`, `rg`, `fd`, in an argument list or a
  shell command string) on a folder it cannot work out or on the working directory (a temporary folder and a named
  repository folder are placed as above);
- it reaches, in any file, a module run by a name it cannot work out (`python -m`, `runpy`), a listing of the
  repository root, a value with more than 64 forms that names a repository path, or a value deeper than 40 steps;
- `always_run` names it.

`inputs` turns the first two kinds off for a test whose own file it declares (see Config).

## The change on push

A push picks from the pushed range: the event's `before` (the branch's commit before the push) .. HEAD, which must be
`$GITHUB_SHA`, with `before` on HEAD's first-parent line ([docs-scope's rule](../docs-scope/README.md) for a base). Every
test runs for a push to a tag (a release), and when `before` is missing or all zeros (a new branch), or is not on that
line (a force push). A `before` the
checkout lacks is fetched first (retried after a connection error; a shallow checkout is left as it is, and runs every
test). A full checkout lacks only a commit that is not HEAD's ancestor, so the fetch there only confirms a force push.

Unlike docs-scope's base, `before` need not have passed: when push A went red or was cancelled and push B then changes
something else, B's run does not run A's tests again. Run every test on a schedule (any event other than
`pull_request` and `push` runs every test), so such a break shows within a night.

### The `base` input

A caller that must not leave a red or unfinished push untested can pass `base`: a push then picks from that commit
instead of `before`, e.g. the last commit of the branch whose tests passed. Push B after a red push A then runs the
tests A's change reaches too, and only those, instead of every test. The caller finds that commit (its own CI
history); the action only checks it. It must be a full commit SHA on HEAD's first-parent line, like `before`, and is
fetched the same way when the checkout lacks it. Anything else (a branch name, all zeros, another branch's commit, a
commit the remote lacks) runs every test, and so does a `base` equal to HEAD (no change). The step log's first line
ends with `(changed since the base input <sha>)`. A pull request ignores `base`: it always picks from its merge base.

```yaml
- id: select
  uses: scuttletoby/t3code/fork-ci/actions/test-select@<release sha> # ci/vN
  with:
    base: ${{ steps.last-green.outputs.sha }} # empty: the push's before
```

## Every test runs when

- the event is neither `pull_request` nor `push`, or a push has no range to diff, or its `base` input is not a
  commit on HEAD's first-parent line (above);
- the change is unknown or empty (HEAD must be GitHub's merge commit: [docs-scope's rule](../docs-scope/README.md));
- the config, a workflow file or an `always_all` path changed;
- a Python file among a test's inputs does not parse;
- an `importlib.import_module` or `__import__` name cannot be worked out;
- an import names a module that is in the repository but not where the import looks (a `sys.path` entry it could
  not work out); an import of a name no repository file has is taken as the standard library or third-party;
- anything else goes wrong in the action.

## What it guarantees, and what a miss costs

Guaranteed: a test runs on a pull request when the change touches a file its code names in a way listed above, or
when the test itself does something listed under "always runs". Not guaranteed: a path that only exists at run time
in a module the test reaches (a tool called with a folder its caller passes, a name read from data, `open(arg)`),
and a file read by a process that is not started by the test. Those are what the [trace check](#trace-check)
measures.

What a miss costs depends on the caller. With a merge queue that runs `merge_group` (every test, the event is not
`pull_request`), a miss is caught before it merges. **Without one, a missed test does not run before the merge: the
break lands on the default branch, and the default branch's next full run shows it.** Run the trace check on that
branch so a miss is found and closed (a general rule here, or `always_run`) before it costs a merge.

## Trace check

`trace/action.yml` (and `trace_check.py`) runs every test once under `strace -f` and puts each tracked file it
opened, ran or checked to this action as a one-file pull request. A file whose change would not pick the test is a
miss, and the step fails, naming the test and the file. Run it on a schedule or after pushes to the default branch,
never as a pull request's gate:

```yaml
trace-check:
  runs-on: ubuntu-latest # needs strace (sudo apt-get install -y strace) and ptrace of its own children
  timeout-minutes: 120
  steps:
    - uses: actions/checkout@<sha>
    # Optional: skip when the last finished trace ran on this same commit. A read that fails runs the check and
    # says why (the exit status and the start of gh's message, on one line: never a workflow command).
    - id: last
      env:
        GH_TOKEN: ${{ github.token }}
      run: |
        if got=$(gh api "repos/$GITHUB_REPOSITORY/actions/workflows/trace.yml/runs?status=success&per_page=1" \
                   --jq '.workflow_runs[0].head_sha // ""' 2>&1); then
          if [ "$got" = "$GITHUB_SHA" ]; then echo skip=true >> "$GITHUB_OUTPUT"; fi
        else
          rc=$?
          echo "trace skip: cannot read the last run (exit $rc: $(printf '%s' "$got" | tr -s '\r\n' '  ' | cut -c1-200)); running the check"
        fi
    - id: trace
      if: steps.last.outputs.skip != 'true'
      uses: scuttletoby/t3code/fork-ci/actions/test-select/trace@<release sha> # ci/vN
      with:
        run: python3 -I -B {test} # how one test runs; {test} is its path, shell-quoted
        jobs: "2"
    # Keep what finished when the run fails, times out or is cancelled.
    - if: always() && steps.trace.outputs.report != ''
      uses: actions/upload-artifact@<sha>
      with:
        name: trace-check
        path: ${{ steps.trace.outputs.report }}
        if-no-files-found: ignore
```

It fails, never passes unchecked, when strace is missing, `--only` matches no test, a test's trace does not show its
own file read, or a test fails, errs or skips tests under the trace: what a test did not run, it did not touch, so it
is reported `not checked` (and still judged by what it touched). Run it as the test job runs the tests: the same
runner, environment variables and working directory, or tests that skip there skip here and fail the check. A test
whose inputs run every test is reported and checked on. The last line gives the number of tests, misses and tests
not checked. Each test's lines print, and go to the `report` file (the action's output of that name), as soon as its
trace ends. A cancelled or timed-out job (SIGTERM, SIGINT) kills every traced test's process group at once, so the
step stops within seconds, and the run ends with `trace-check: cut off by ...` and fails: what finished stays in the
report. A test the stop catches while it is judged counts as not checked, and a second signal (SIGINT, then SIGTERM)
only lets the cleanup finish. Not seen: folder listings (the files read after them
are), files read by a process the test did not start, and files git reads.

### One wrapper around the whole trace

On a machine where work waits in a queue or runs in a capped slice, set `wrapper`: the whole trace then runs behind
that one command, so there is one admission instead of one per test.

```yaml
- id: trace
  uses: scuttletoby/t3code/fork-ci/actions/test-select/trace@<release sha> # ci/vN
  with:
    wrapper: heavy --kind test --mb 1536 --
```

Do not put the queue in `run`: every test would wait for its own turn, and strace would count the files the queue tool
reads as inputs of every test. With `wrapper`, strace starts inside, so those files are never an input.

- The trace command is added at the end of `wrapper`, which is split into words as bash does. Use `env NAME=value ...`
  to set a variable. `;`, `|` and `&&` are errors.
- The wrapper must run the command it is given in the same folder and environment, and end with its exit code. The
  step fails when the wrapper ends well but the report shows no clean trace.
- A step's `timeout-minutes` also counts the time in the queue. Where the wait has no end, let the wrapper limit the
  run and leave the step without one.

## What it saves

It depends on how the tests are built. A test runs when its import closure reaches the change, so a helper module
most tests import passes its inputs to all of them. On its first caller (116 test files, most importing one large
tool module), 48 tests always ran on every pull request before `inputs`; see that caller's pull request for the
measured wall time per pull request.

## Tests

`python3 -B fork-ci/actions/test-select/test-select.test.py` (real git repositories with GitHub's merge commit) and
`python3 -B fork-ci/actions/test-select/trace-check.test.py` (its end-to-end tests skip without strace).
