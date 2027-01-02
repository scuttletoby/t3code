"""agent_guards.config: the facts of the agent guard hooks, from the machine file's "agent-guards" section.

Every key is optional; a missing machine file or section gives the built-in defaults below (the values the hooks
had before they moved into this kit). Each hook reads only its own part, key by key: a top-level key no hook knows
(a later kit's section) or another hook's broken part changes nothing for it; a bad key of its own keeps that key's
default, an unknown key of its own is ignored, a bad refuseScripts, facts.projects or facts.records row is left out
(each of these is named). A broken file never weakens a guard below the defaults: the hook uses them and names the
problem in its answer (systemMessage, and additionalContext where the event takes it) and on stderr.
`agent-guards self-check` names every problem, unknown keys too.

  "agent-guards": {
    "actionsDisable": {"stateDir": "~/.local/state/actions-disable-guard",
                       "refuseScripts": [{"name": "garden.py", "flag": "--fix", "why": "it disables workflows"}],
                       "strict": false, "notAdminRepos": ["owner/name"]},
    "capacityPipe":   {"commands": ["t3-capacity"]},
    "memoryIndex":    {"maxChars": 6000, "maxLine": 160, "stateDir": "~/.cache/memory-index-guard"},
    "bgGuard":        {"skipSessionsFiles": [], "maxBlocks": 3, "stateDir": "~/.local/state/bg-guard"},
    "agentSlots":     {"sessionsFile": "", "queue": "", "t3ServerState": "", "readyHeading": "## Ready", "maxAlive": 10,
                       "processName": "claude", "note": ""},
    "leakGuard":      {"patternsFile": "/etc/fork-kit/leak-patterns", "maxPushBytes": 20000000,
                       "privateRepos": ["owner/private-repo"], "publicRepos": ["owner/public-upstream"]},
    "facts":          {"dirs": [], "staleDays": 30, "parkedStaleDays": 180, "maxRows": 60, "indexLines": 40, "indexChars": 4000,
                       "projects": [{"match": "github.com/owner/repo", "dirs": ["/srv/repo-facts"], "text": "",
                                     "name": "repo"}],
                       "records": [{"path": "/srv/records", "projectsDir": "projects",
                                    "shared": ["machines", "orch", "shared"]}]},
    "harnessEnv":     [{"name": "API_TIMEOUT_MS", "value": "400000"}, {"name": "DISABLE_AUTOUPDATER", "value": "1"}],
    "pollLoop":       {"enabled": true, "maxSleepSeconds": 120, "loopSleepSeconds": 5, "heavyWrappers": []},
    "readSize":       {"enabled": true, "maxChars": 20000},
    "reviewGuard":    {"enabled": true, "nightlyStateDir": "~/.local/state/nightly-audit",
                       "reviewSkills": ["skyrpg-review", "code-review", "review", "security-review"],
                       "ownerAskedMaxDays": 3},
    "batchNudge":     {"enabled": true, "afterTurns": 3, "tailBytes": 1048576,
                       "readOnlyTools": ["Read", "Grep", "Glob", "LS", "NotebookRead"],
                       "readOnlyCommands": ["cat", "head", "tail", "sed", "grep", "ls", ...]},
    "overseerGuard":  {"logOnly": true, "callCapSeconds": 30, "turnBudgetSeconds": 120, "turnWallSeconds": 600,
                       "passTools": [], "editDirs": ["~/.local/state/example-orch"],
                       "refuseCommands": [{"match": "guest-run\\b", "why": "runs a VM guest script"}],
                       "replyLogOnly": true, "answerChars": 300,
                       "stateDir": "~/.local/state/overseer-guard", "t3ServerState": ""},
    "ruleGuard":      {"off": [], "upstreamRepos": ["upstream-owner/repo"], "t3Names": ["t3"],
                       "t3Binaries": ["/opt/t3/bin/t3"], "issueLabels": {"owner/name": ["type:", "size:"]},
                       "issueDuplicates": ["owner/name"],
                       "issueCheckedRepos": [{"repo": "owner/name", "use": "proj issue new"}],
                       "wideSearchRoots": ["/", "/home", "/Users"],
                       "sharedUnits": ["ci.slice", "heavy.slice", "*runner*", "*merge-queue*"],
                       "sharedImages": ["postgres:16"],
                       "liveDatabases": [{"file": "~/.app/live.sqlite", "use": "app copy-database NEW_FILE"}],
                       "heavyCommands": [{"words": ["vp", "test"], "scopedBy": [], "why": "the whole suite"}, ...],
                       "testJobs": false, "testKind": "test", "testMb": 768,
                       "testCommands": [{"words": ["vitest"]}, {"words": ["python3", "-m", "pytest"]}, ...],
                       "renderJobs": false, "renderKind": "render", "renderMb": 6144,
                       "renderCommands": [{"words": ["blender", "-b"]}, {"words": ["blender", "--background"]}],
                       "typecheckJobs": false, "typecheckKind": "typecheck",
                       "typecheckCommands": [{"words": ["tsc"]}, {"words": ["effect-tsgo", "tsc*"]}, ...]},
    "issuesNamed":    {"repos": [{"repo": "owner/name", "config": ".github/fork-issue-state.json", "branch": "main"}],
                       "visualRepos": ["owner/name"]},
    "budgetedFiles":  {"stateDir": "~/.local/state/budgeted-files", "minIntervalSeconds": 120,
                       "files": [{"name": "orch-state", "kind": "generated", "path": "~/orch/STATE.md",
                                  "maxBytes": 15000, "parts": [...]}, ...]}
  }

The three speed hooks (pollLoop, readSize, batchNudge) differ in one way: a problem in their own part, or in the
file, turns that hook off (it lets every call through and says so) instead of using the defaults, because they guard
speed, not safety, and must never block work on a broken config. "enabled": false turns one off on purpose.

"harnessEnv" is not a hook's part: the installer reads it (harness_env, HARNESS_ENV) for the managed settings' env.

Paths are absolute or start with "~/" (each user's own home). Plain Python 3 standard library.
"""
import copy, hashlib, os, re, sys, time

_kit = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
_common = os.path.join(_kit, 'common')
sys.path.insert(0, _common if os.path.isfile(os.path.join(_common, 'machine_file.py'))
                else os.path.join(os.path.dirname(_kit), 'common'))
import machine_file  # noqa: E402

KIT = 'agent-guards'
MACHINE_PATH = None   # tests only (a runner script sets it); shipped hooks read the fixed path
OWNER_UID = 0         # tests only
REQ = machine_file.REQUIRED
COMMAND_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$')


def _path(value):
    if value and not (os.path.isabs(value) or value.startswith('~/')):
        return 'must be an absolute path or start with "~/"'
    if '\0' in value:
        return 'must not hold a NUL character'
    return None


def _paths(value):
    for v in value:
        if not isinstance(v, str) or not v or _path(v):
            return f'every entry must be an absolute path or start with "~/" ({v!r} is not)'
    return None


def _positive(value):
    return None if value > 0 else 'must be above 0'


def _non_negative(value):
    return None if value >= 0 else 'must be 0 or above'


def _commands(value):
    if not value:
        return 'must name at least one command'
    for v in value:
        if not isinstance(v, str) or not COMMAND_RE.match(v):
            return f'every entry must be a command name (letters, digits, . _ + -), not {v!r}'
    return None


def _projects(value):
    for k, v in enumerate(value):
        p = _project_problem(k, v)
        if p:
            return p
    return None


def _records(value):
    for k, v in enumerate(value):
        p = _record_problem(k, v)
        if p:
            return p
    return None


def _command_row_problem(k, v):
    """The problem of one overseerGuard.refuseCommands row, or None."""
    if not isinstance(v, dict) or set(v) - {'match', 'why'} or not isinstance(v.get('match'), str) \
            or not v['match'] or not isinstance(v.get('why'), str) or not v['why']:
        return f'entry {k} must be {{"match": "<regex at the start of a command>", "why": "<what it does>"}}'
    try:
        re.compile(v['match'])
    except re.error as e:
        return f'entry {k}: "match" is not a regular expression ({e})'
    return None


def _command_rows(value):
    for k, v in enumerate(value):
        p = _command_row_problem(k, v)
        if p:
            return p
    return None


def _tools(value):
    for v in value:
        if not isinstance(v, str) or not re.match(r'^[A-Za-z][A-Za-z0-9_]{0,63}$', v):
            return f'every entry must be a tool name (letters, digits, _), not {v!r}'
    return None


def _repos(value):
    for v in value:
        if not isinstance(v, str) or not re.match(r'^[\w.*?-]+/[\w.*?-]+$', v):
            return f'every entry must be a GitHub repo as owner/name (globs * ? allowed), not {v!r}'
    return None


def _search_roots(value):
    if not value or any(not isinstance(v, str) or not v.startswith('/') or '\0' in v for v in value):
        return 'must be a non-empty list of absolute search roots'
    return None


def _units(value):
    for v in value:
        if not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9@:._*?\[\]-]{1,128}', v):
            return ('every entry must be a systemd unit name or a glob of one (letters, digits, @ : . _ - * ? [ ]), '
                    f'not {v!r}')
    return None


def _images(value):
    for v in value:
        if not isinstance(v, str) or not re.fullmatch(r'[a-z0-9][\w.:/-]{0,254}(?:@sha256:[0-9a-f]{64})?', v):
            return f'every entry must be a Docker image as NAME:TAG or NAME@sha256:DIGEST (no globs), not {v!r}'
    return None


def _exact_repos(value):
    for v in value:
        if not isinstance(v, str) or not re.fullmatch(r'[\w.-]+/[\w.-]+', v):
            return f'every entry must be a GitHub repo as owner/name (no globs), not {v!r}'
    return None


def _issue_labels(value):
    for repo, prefixes in value.items():
        if _exact_repos([repo]):
            return _exact_repos([repo])
        if not isinstance(prefixes, list) or not all(isinstance(p, str) and p.strip() for p in prefixes):
            return f'{repo!r} must have a list of label prefixes like ["type:", "size:"], not {prefixes!r}'
    return None


def _issue_checked(value):
    """ruleGuard.issueCheckedRepos (issueFiling): [{"repo": "owner/name", "use": "the checked command"}]."""
    for v in value:
        if not isinstance(v, dict) or set(v) != {'repo', 'use'}:
            return f'every entry must be {{"repo": "owner/name", "use": "the command that files it"}}, not {v!r}'
        if _exact_repos([v['repo']]):
            return _exact_repos([v['repo']])
        if not isinstance(v['use'], str) or not v['use'].strip() or '`' in v['use'] or '\n' in v['use']:
            return f'"use" must be the one-line command that files an issue there (no backticks), not {v["use"]!r}'
    return None


def _live_databases(value):
    """ruleGuard.liveDatabases (liveDatabase): [{"file": "the database file", "use": "the command that copies it"}]."""
    for v in value:
        if not isinstance(v, dict) or set(v) != {'file', 'use'}:
            return f'every entry must be {{"file": "the database file", "use": "the command that copies it"}}, not {v!r}'
        if _paths([v['file']]):
            return _paths([v['file']])
        if not isinstance(v['use'], str) or not v['use'].strip() or '`' in v['use'] or '\n' in v['use']:
            return f'"use" must be the one-line command that copies the database (no backticks), not {v["use"]!r}'
    return None


def _issues_named(value):
    """issuesNamed.repos: [{"repo": "owner/name", "config": "the check's config in the repo", "branch": "main"}]."""
    for v in value:
        if not isinstance(v, dict) or not {'repo', 'config'} <= set(v) <= {'repo', 'config', 'branch'}:
            return f'every entry must be {{"repo": "owner/name", "config": "path", "branch": "main"}}, not {v!r}'
        if _exact_repos([v['repo']]):
            return _exact_repos([v['repo']])
        for key in ('config', 'branch'):
            if key in v and not (isinstance(v[key], str) and re.fullmatch(r'[\w.-]+(?:/[\w.-]+)*', v[key])
                                 and '..' not in v[key].split('/')):
                return f'"{key}" must be a path in the repository or a branch name, not {v[key]!r}'
    return None


def _words(value):
    for v in value:
        if not isinstance(v, str) or not COMMAND_RE.match(v):
            return f'every entry must be a command name (letters, digits, . _ + -), not {v!r}'
    return None


READ_ONLY_TOOLS = ['Read', 'Grep', 'Glob', 'LS', 'NotebookRead']
READ_ONLY_COMMANDS = ['cat', 'head', 'tail', 'sed', 'grep', 'egrep', 'fgrep', 'rg', 'ls', 'find', 'wc', 'stat', 'file',
                      'tree', 'du', 'df', 'pwd', 'echo', 'printf', 'jq', 'awk', 'sort', 'uniq', 'cut', 'tr', 'nl',
                      'diff', 'cmp', 'readlink', 'realpath', 'basename', 'dirname', 'which', 'type', 'column', 'less',
                      'git', 'facts', 'true']


# rule-guard's patterns (ruleGuard.off). prMerge was removed 12-19 (agents merge by hand again): the name is still
# taken and does nothing, so a machine file that lists it stays valid
RULES = ('ciSkip', 'gitStash', 't3Cli', 'upstream', 'heavy', 'heredoc', 'prMerge', 'rmVar', 'secretRead',
         'issueLabels', 'issueDuplicates', 'unitFreeze', 'issueFiling', 'ciRerun', 'runCancel',
         'sedLink', 'sedVar', 'mvMode', 'loadGate', 'dbVolume', 'wideSearch', 'sharedDocker', 'anonGithub',
         'liveDatabase')
SEARCH_ROOTS = ['/', '/home', '/Users']
# rule-guard's sharedUnits (unitFreeze, 12-19): systemd units and slices no agent may freeze or stop in place, as globs
# over unit names: the CI runners, heavy and the merge queues every agent's work runs in. A machine lists its own
SHARED_UNITS = ['ci.slice', 'heavy.slice', '*runner*', '*merge-queue*']
# rule-guard's heavyCommands: whole-repo runs that belong to CI, not to a shared machine (#1220). A row's "words" are
# the command's first words (globs allowed), its "scopedBy" the flags that narrow it to a part; any other argument
# that is no flag (a file, a filter) narrows it too
HEAVY_COMMANDS = [
    {'words': ['knip'], 'scopedBy': ['--workspace', '-W'], 'why': 'a whole-repo knip run'},
    {'words': ['vp', 'run', 'knip*'], 'scopedBy': [], 'why': 'a whole-repo knip run'},
    {'words': ['pnpm', 'knip*'], 'scopedBy': [], 'why': 'a whole-repo knip run'},
    {'words': ['pnpm', 'run', 'knip*'], 'scopedBy': [], 'why': 'a whole-repo knip run'},
    {'words': ['npm', 'run', 'knip*'], 'scopedBy': [], 'why': 'a whole-repo knip run'},
    {'words': ['vp', 'test'], 'scopedBy': [], 'why': 'the whole test suite'},
    {'words': ['vp', 'test', 'run'], 'scopedBy': [], 'why': 'the whole test suite'},
    {'words': ['vp', 'run', '-r', 'test'], 'scopedBy': ['--filter'], 'why': 'the whole test suite'},
    {'words': ['vp', 'run', '--recursive', 'test'], 'scopedBy': ['--filter'], 'why': 'the whole test suite'},
    {'words': ['vp', 'run', '-r', 'typecheck'], 'scopedBy': ['--filter'], 'why': 'a whole-repo typecheck'},
    {'words': ['vp', 'run', '--recursive', 'typecheck'], 'scopedBy': ['--filter'], 'why': 'a whole-repo typecheck'},
    {'words': ['vp', 'check'], 'scopedBy': [], 'why': 'a whole-repo check'},
]


# rule-guard's testCommands (#1538): Node and Python test runs. Where ruleGuard.testJobs is on (heavy works for this
# machine's agents), each runs only as a heavy job (`heavy --kind <testKind> --mb <testMb> -- <command>`). A row's
# "words" are read as heavyCommands' are (globs allowed after the first word; flags may stand between them). A row of
# these three lists may name its own "kind" and "mb" for the fix. #2840: `playwright test` takes 0.5 GB a worker (1.9 GB
# with four, one worker per two cores by default), so the small price of a unit test does not fit it.
TEST_COMMANDS = [{'words': ['playwright', 'test'], 'kind': 'test.playwright', 'mb': 2304}] + [{'words': [w]} for w in ('vitest', 'jest', 'mocha', 'pytest', 'py.test')] + [
    {'words': ['vp', 'test']}, {'words': ['bun', 'test']}, {'words': ['deno', 'test']}, {'words': ['node', '--test']},
] + [{'words': [py, *rest]} for py in ('python', 'python3', 'python3.*')
     for rest in (['-m', 'pytest'], ['-m', 'unittest'], ['*.test.py'], ['test_*.py'], ['*/test_*.py'],
                  ['*_test.py'])]
# rule-guard's typecheckCommands: type checks (tsc, tsgo, tsrs, the Effect builds, and vp's lint and check, which
# type check where the lint config has typeAware). Where ruleGuard.typecheckJobs is on, each runs only as a heavy job
# (`heavy --kind <typecheckKind> -- <command>`: no --mb, the kind's learned need). 12-18: a plain `heavy npx
# effect-tsgo tsc` grew to 12 GB; plain heavy reserves and learns nothing, so it started with 2.5 GB free.
# #2840: a lint of named files has a kind of its own (one file 0.4 to 1.3 GB, 25 files 2.3 GB), or it would reserve what
# the whole repo's type check needs (6 GB). The fork's two scripts that lint are rows by name: in a checkout from before
# #2840 they start it bare.
LINT_FILES = {'kind': 'typecheck.files', 'mb': 1536}
TYPECHECK_COMMANDS = [{'words': [*pre, 'vp', 'lint', '*.ts*'], **LINT_FILES} for pre in ([], ['effect-tsgo'])] + [
    {'words': ['node', '*lint-staged.ts'], **LINT_FILES},
    {'words': ['node', '*check-changed.ts'], 'kind': 'typecheck.changed', 'mb': 5248}] + [{'words': [w]} for w in ('tsc', 'tsgo', 'tsrs', 'vue-tsc')] + [
    {'words': ['effect-tsgo', w]} for w in ('tsc*', 'tsrs*', 'oxlint')] + [
    {'words': ['oxlint', '--type-aware']}] + [
    {'words': [*pre, 'vp', w]} for pre in ([], ['effect-tsgo']) for w in ('check', 'lint')] + [
    {'words': ['vp', 'run', 'typecheck']}]
# rule-guard's renderCommands (#3131): renders without a window, which can take many GB. Where ruleGuard.renderJobs is on,
# each runs only as a heavy job (`heavy --kind <renderKind> --mb <renderMb> -- <command>`), also when a shell script the
# command runs starts it. A row's first word is the program, its other words stand anywhere before a `--`.
# #2840: headless Chrome too (one page 0.3 to 0.5 GB; several at once, or a loop of them, took 6 GB).
RENDER_COMMANDS = [{'words': ['blender', '-b']}, {'words': ['blender', '--background']}] + [
    {'words': words, 'kind': 'render.page', 'mb': 640} for words in (
        *([w, '--headless*'] for w in ('chrome', 'google-chrome', 'google-chrome-stable', 'chromium',
                                       'chromium-browser')), ['chrome-headless-shell'])]
KIND_RE = re.compile(r'^(?=.{1,40}\Z)[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*\Z')   # heavy_queue.KIND_RE


def _kind(value):
    if not KIND_RE.match(value):
        return f'must be a heavy kind (lower-case letters, digits, _ -, dotted segments; at most 40), not {value!r}'
    return None


def _rules(value):
    for v in value:
        if v not in RULES:
            return f'every entry must be one of {", ".join(RULES)}, not {v!r}'
    return None


def _heavy_problem(k, v):
    """The problem of one ruleGuard.heavyCommands row, or None."""
    if not isinstance(v, dict) or set(v) - {'words', 'scopedBy', 'why'} or not isinstance(v.get('words'), list) \
            or not isinstance(v.get('scopedBy', []), list) or not isinstance(v.get('why', ''), str):
        return f'entry {k} must be {{"words": ["<word>", ...], "scopedBy": ["<flag>", ...], "why": "<text>"}}'
    if not v['words'] or not all(isinstance(w, str) and re.match(r'^[A-Za-z0-9*?._:+/-]{1,64}$', w)
                                 for w in v['words']):
        return f'entry {k}: "words" must be one or more plain words (letters, digits, * ? . _ : + / -)'
    if not re.match(r'^[A-Za-z0-9._+-]+$', v['words'][0]):
        return f'entry {k}: the first word must be a command name, not {v["words"][0]!r}'
    if not all(isinstance(f, str) and re.match(r'^-{1,2}[A-Za-z0-9][A-Za-z0-9-]*$', f) for f in v.get('scopedBy', [])):
        return f'entry {k}: "scopedBy" must be options like --workspace'
    return None


def _job_problem(k, v):
    """The problem of one testCommands, typecheckCommands or renderCommands row: a heavyCommands row that may name the
    heavy "kind" and "mb" of its own fix (#2840), or None."""
    if not isinstance(v, dict):
        return _heavy_problem(k, v)
    if 'kind' in v and not (isinstance(v['kind'], str) and KIND_RE.match(v['kind'])):
        return f'entry {k}: "kind" must be a heavy kind (lower-case letters, digits, _ -, dotted segments)'
    if 'mb' in v and not (type(v['mb']) is int and v['mb'] > 0):
        return f'entry {k}: "mb" must be a whole number above 0'
    return _heavy_problem(k, {key: x for key, x in v.items() if key not in ('kind', 'mb')})


def _budget_problem(k, v):
    """The problem of one budgetedFiles.files row, or None (README.md, Budgeted files, has every key)."""
    kinds = {'generated': {'name', 'kind', 'path', 'maxBytes', 'parts'},
             'capped-notes': {'name', 'kind', 'path', 'maxBytes', 'noteStart', 'newest', 'keepBytes', 'archiveDir'},
             'memory-index': {'name', 'kind', 'paths'}}
    if not isinstance(v, dict):
        return f'entry {k} must be a JSON object'
    name, kind = v.get('name'), v.get('kind')
    if not isinstance(name, str) or not _NAME_RE.match(name):
        return f'entry {k}: "name" must be one name (letters, digits, . _ -)'
    if kind not in kinds:
        return f'entry {k} ({name}): "kind" must be one of {", ".join(kinds)}'
    if set(v) - kinds[kind]:
        return f'entry {k} ({name}): unknown key(s) {", ".join(sorted(set(v) - kinds[kind]))} for kind {kind}'
    num = lambda x: isinstance(x, int) and not isinstance(x, bool) and x > 0   # noqa: E731
    if kind == 'memory-index':
        p = _paths(v.get('paths', [])) if isinstance(v.get('paths', []), list) else 'must be a list'
        return f'entry {k} ({name}): "paths": {p}' if p else None
    if not isinstance(v.get('path'), str) or not v['path'] or _path(v['path']):
        return f'entry {k} ({name}): "path" must be an absolute path or start with "~/"'
    if not num(v.get('maxBytes')):
        return f'entry {k} ({name}): "maxBytes" must be a number above 0'
    if kind == 'capped-notes':
        try:
            re.compile(v.get('noteStart', '^## '))
        except (re.error, TypeError):
            return f'entry {k} ({name}): "noteStart" must be a regular expression'
        if v.get('newest', 'last') not in ('first', 'last'):
            return f'entry {k} ({name}): "newest" must be "first" or "last"'
        if 'keepBytes' in v and not (num(v['keepBytes']) and v['keepBytes'] <= v['maxBytes']):
            return f'entry {k} ({name}): "keepBytes" must be a number above 0, at most maxBytes'
        if 'archiveDir' in v and (not isinstance(v['archiveDir'], str) or _path(v['archiveDir'])):
            return f'entry {k} ({name}): "archiveDir" must be an absolute path or start with "~/"'
        return None
    parts = v.get('parts')
    if not isinstance(parts, list) or not parts:
        return f'entry {k} ({name}): "parts" must be a list of at least one part'
    seen = set()
    for i, part in enumerate(parts):
        where = f'entry {k} ({name}) part {i}'
        if not isinstance(part, dict) or set(part) - {'name', 'heading', 'maxLines', 'sources'}:
            return f'{where} must be {{"name", "heading", "maxLines", "sources"}}'
        if not isinstance(part.get('name'), str) or not re.match(r'^[A-Za-z0-9_-]{1,40}$', part['name']) \
                or part['name'] in seen:
            return f'{where}: "name" must be a new name of letters, digits, _ and -'
        seen.add(part['name'])
        if not isinstance(part.get('heading', ''), str) or '\n' in part.get('heading', ''):
            return f'{where}: "heading" must be one line of text'
        if 'maxLines' in part and not num(part['maxLines']):
            return f'{where}: "maxLines" must be a number above 0'
        srcs = part.get('sources')
        if not isinstance(srcs, list) or not srcs:
            return f'{where}: "sources" must be a list of at least one source'
        for j, src in enumerate(srcs):
            p = _source_problem(src)
            if p:
                return f'{where} source {j}: {p}'
    return None


_SOURCE_KEYS = {'dir': {'type', 'path', 'glob', 'line', 'where', 'sort', 'freshFile', 'staleAfterMinutes'},
                'prs': {'type', 'repo', 'label', 'line', 'where', 'sort', 'limit', 'check'},
                'issues': {'type', 'repo', 'label', 'line', 'where', 'sort', 'limit'}}


def _source_problem(src):
    if not isinstance(src, dict) or src.get('type') not in _SOURCE_KEYS:
        return f'"type" must be one of {", ".join(_SOURCE_KEYS)}'
    if set(src) - _SOURCE_KEYS[src['type']]:
        return f'unknown key(s) {", ".join(sorted(set(src) - _SOURCE_KEYS[src["type"]]))}'
    if not isinstance(src.get('line'), str) or not src['line'] or '\n' in src['line']:
        return '"line" must be one line of text with {field} names'
    if src['type'] == 'dir':
        if not isinstance(src.get('path'), str) or not src['path'] or _path(src['path']):
            return '"path" must be an absolute path or start with "~/"'
        if 'freshFile' in src and (not isinstance(src['freshFile'], str) or _path(src['freshFile'])):
            return '"freshFile" must be an absolute path or start with "~/"'
        if 'staleAfterMinutes' in src and not (isinstance(src['staleAfterMinutes'], int)
                                               and not isinstance(src['staleAfterMinutes'], bool)
                                               and src['staleAfterMinutes'] > 0):
            return '"staleAfterMinutes" must be a number above 0'
        if not isinstance(src.get('glob', '*.json'), str):
            return '"glob" must be text'
    else:
        if not isinstance(src.get('repo'), str) or not re.match(r'^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$', src['repo']):
            return '"repo" must be owner/name'
        if not isinstance(src.get('label'), str) or not src['label']:
            return '"label" must be a label name'
        if 'limit' in src and not (isinstance(src['limit'], int) and not isinstance(src['limit'], bool)
                                   and 0 < src['limit'] <= 1000):
            return '"limit" must be a number from 1 to 1000'
        if not isinstance(src.get('check', ''), str):
            return '"check" must be a check name'
    w = src.get('where', {})
    if not isinstance(w, dict) or not all(isinstance(x, list) and all(isinstance(y, (str, int, bool)) for y in x)
                                          for x in w.values()):
        return '"where" must be {"field": [values]}'
    if not isinstance(src.get('sort', ''), str) or not re.match(r'^-?([A-Za-z_][A-Za-z0-9_.]*)?$', src.get('sort', '')):
        return '"sort" must be a field name, "-" before it for the largest first'
    return None


def _scripts(value):
    for k, v in enumerate(value):
        p = _row_problem(k, v)
        if p:
            return p
    return None


SPEC = {
    'actionsDisable': {
        'stateDir': (str, '~/.local/state/actions-disable-guard', _path),
        'refuseScripts': (list, [], _scripts),
        'strict': (bool, False, None),
        'notAdminRepos': (list, [], _exact_repos),   # agent-guards check warns while the agent login is admin there
    },
    'capacityPipe': {
        'commands': (list, ['t3-capacity'], _commands),
    },
    'memoryIndex': {
        'maxChars': (int, 6000, _positive),
        'maxLine': (int, 160, _positive),
        'stateDir': (str, '~/.cache/memory-index-guard', _path),
    },
    'bgGuard': {
        'skipSessionsFiles': (list, [], _paths),
        'maxBlocks': (int, 3, _positive),
        'stateDir': (str, '~/.local/state/bg-guard', _path),
    },
    'agentSlots': {
        'sessionsFile': (str, '', _path),
        'queue': (str, '', _path),
        't3ServerState': (str, '', _path),
        'readyHeading': (str, '## Ready', None),
        'maxAlive': (int, 10, _positive),
        'processName': (str, 'claude', lambda v: None if COMMAND_RE.match(v) else 'must be a process name'),
        'note': (str, '', None),
    },
    'leakGuard': {
        'patternsFile': (str, '/etc/fork-kit/leak-patterns', _path),
        'maxPushBytes': (int, 20_000_000, _positive),
        'privateRepos': (list, [], _exact_repos),
        'publicRepos': (list, [], _exact_repos),
        'repos': (list, [], _repos),   # retired: see RETIRED
    },
    'facts': {
        'dirs': (list, [], _paths),
        'staleDays': (int, 30, _positive),
        'parkedStaleDays': (int, 180, _non_negative),
        'maxRows': (int, 60, _positive),
        'indexLines': (int, 40, _positive),
        'indexChars': (int, 4000, _positive),
        'projects': (list, [], _projects),
        'records': (list, [], _records),
    },
    'pollLoop': {
        'enabled': (bool, True, None),
        'maxSleepSeconds': (int, 120, _positive),
        'loopSleepSeconds': (int, 5, _positive),
        'heavyWrappers': (list, [], lambda v: _commands(v) if v else None),
    },
    'readSize': {
        'enabled': (bool, True, None),
        'maxChars': (int, 20000, _positive),
    },
    'reviewGuard': {
        'enabled': (bool, True, None),
        'nightlyStateDir': (str, '~/.local/state/nightly-audit', _path),
        'reviewSkills': (list, ['skyrpg-review', 'code-review', 'review', 'security-review'], _words),
        'ownerAskedMaxDays': (int, 3, _positive),
    },
    'ruleGuard': {
        'off': (list, [], _rules),
        'upstreamRepos': (list, [], _repos),
        't3Names': (list, ['t3'], _commands),
        't3Binaries': (list, [], _paths),
        'issueLabels': (dict, {}, _issue_labels),
        'issueDuplicates': (list, [], _exact_repos),
        'directMergeRepos': (list, [], _exact_repos),   # retired: see RETIRED
        'issueCheckedRepos': (list, [], _issue_checked),
        'wideSearchRoots': (list, SEARCH_ROOTS, _search_roots),
        'sharedUnits': (list, SHARED_UNITS, _units),
        'liveDatabases': (list, [], _live_databases),
        'sharedImages': (list, [], _images),
        'heavyCommands': (list, HEAVY_COMMANDS, None),
        'testJobs': (bool, False, None),
        'testCommands': (list, TEST_COMMANDS, None),
        'testKind': (str, 'test', _kind),
        'testMb': (int, 768, _positive),
        'renderJobs': (bool, False, None),
        'renderCommands': (list, RENDER_COMMANDS, None),
        'renderKind': (str, 'render', _kind),
        'renderMb': (int, 6144, _positive),   # a measured 5.2 GB render, with the 15 % heavy adds to a peak
        'typecheckJobs': (bool, False, None),
        'typecheckCommands': (list, TYPECHECK_COMMANDS, None),
        'typecheckKind': (str, 'typecheck', _kind),
    },
    'issuesNamed': {
        'repos': (list, [], _issues_named),
        'visualRepos': (list, [], _exact_repos),   # a question about a look has its pictures (#3435)
    },
    'budgetedFiles': {
        'stateDir': (str, '~/.local/state/budgeted-files', _path),
        'minIntervalSeconds': (int, 120, _positive),
        'files': (list, [], None),
    },
    'overseerGuard': {
        'logOnly': (bool, True, None),      # true unless the file says false: a bad key only logs
        'callCapSeconds': (int, 30, _positive),
        'turnBudgetSeconds': (int, 120, _positive),
        'turnWallSeconds': (int, 600, _positive),
        'passTools': (list, [], _tools),
        'editDirs': (list, [], _paths),
        'refuseCommands': (list, [], _command_rows),
        'replyLogOnly': (bool, True, None),     # #2386 rules 3 and 4 at Stop; like logOnly, only false blocks
        'answerChars': (int, 300, _positive),
        'stateDir': (str, '~/.local/state/overseer-guard', _path),
        't3ServerState': (str, '', _path),   # Codex/Antigravity: overseer-threads.json beside it names the threads
    },
    'batchNudge': {
        'enabled': (bool, True, None),
        'afterTurns': (int, 3, _positive),
        'tailBytes': (int, 1048576, _positive),
        'readOnlyTools': (list, READ_ONLY_TOOLS, _tools),
        'readOnlyCommands': (list, READ_ONLY_COMMANDS, _words),
    },
}
HOOKS = tuple(SPEC)
# keys a hook no longer reads, still known so an old machine file loads without a problem on every call; self-check
# names them (leakGuard.repos listed the PUBLIC repos; leakGuard.privateRepos lists the private ones, #1738;
# ruleGuard.directMergeRepos went with rule-guard's prMerge rule, owner 12-19: agents merge by hand)
RETIRED = {'leakGuard': {'repos'}, 'ruleGuard': {'directMergeRepos'}}

# "harnessEnv": the Claude Code environment variables `agent-guards-install --settings` writes in the "env" of the
# managed settings drop-in, for every session on the machine (speed: smaller tool outputs, fewer compactions, a
# shorter wait on a stuck request). Each is in the Claude Code docs (code.claude.com/docs/en/env-vars). None: off
# (not written) unless the machine file gives a value.
HARNESS_ENV = {
    'BASH_MAX_OUTPUT_LENGTH': '12000',     # Claude Code's default 30000 characters
    # default 25000; a t3_thread_read page (at most 30000 bytes, about 7500 tokens) fits twice
    'MAX_MCP_OUTPUT_TOKENS': '15000',
    # default 600000. Not only the wait for the response headers: it also caps the first-byte watchdog of a large
    # request and bounds a whole non-streaming fallback answer, so not below 5 minutes
    'API_TIMEOUT_MS': '300000',
    # off: no kit, timer or CI step updates Claude Code, so turning the background updater off would keep a machine
    # on its version (security fixes too) until someone updates it by hand. A machine with its own update path
    # sets it to "1"
    'DISABLE_AUTOUPDATER': None,
}
# Variables T3 sets for each session it starts (the prompt-cache TTLs, the auto-compact window). Managed env wins
# over T3's per-launch env and T3 does not read managed settings, so one here would silently override T3's value
# (and T3 would show the wrong one): refused. FORCE_PROMPT_CACHING_5M overrides both TTLs.
T3_SETS = ('CLAUDE_CODE_PROMPT_CACHE_TTL', 'CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL', 'CLAUDE_CODE_AUTO_COMPACT_WINDOW',
           'FORCE_PROMPT_CACHING_5M')
ENV_NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,127}$')


def harness_env(section):
    """({name: value} for the drop-in's "env", [problems]) from a section's "harnessEnv": a list of rows
    {"name": "<VARIABLE>", "value": "<text>" | <whole number> | null}. A row's value replaces the default; null takes
    the variable out. Rows, not an object keyed by the name: the machine file refuses keys that look like a secret,
    and MAX_MCP_OUTPUT_TOKENS is one. A name that looks like a secret is still refused here (the drop-in is world
    readable), unless it is one of HARNESS_ENV, and so is one T3 sets per session (T3_SETS). A bad row, or a name
    given again, is left out and named; a
    "harnessEnv" that is not a list keeps the defaults. Never raises."""
    env = {k: v for k, v in HARNESS_ENV.items()}
    where, problems = f'{KIT}.harnessEnv', []
    rows = section.get('harnessEnv', []) if isinstance(section, dict) else []
    if not isinstance(rows, list):
        return {k: v for k, v in env.items() if v is not None}, [f'{where}: must be a list of {{"name": "<VARIABLE>", '
                                                                 '"value": "<text>"}} rows (built-in defaults used)']
    seen = set()
    for k, row in enumerate(rows):
        name = row.get('name') if isinstance(row, dict) else None
        value = row.get('value') if isinstance(row, dict) else None
        if not isinstance(row, dict) or set(row) - {'name', 'value'} or 'value' not in row \
                or not isinstance(name, str) or isinstance(value, bool) \
                or not (value is None or isinstance(value, (str, int))):
            problems.append(f'{where}: entry {k} must be {{"name": "<VARIABLE>", "value": "<text>" or null}} (that '
                            'entry is left out)')
        elif not ENV_NAME_RE.match(name):
            problems.append(f'{where}: entry {k}: "name" must be a variable name (letters, digits, _), not {name!r} '
                            '(that entry is left out)')
        elif name in seen:
            problems.append(f'{where}: entry {k}: {name!r} is given twice (that entry is left out)')
        elif name in T3_SETS:
            problems.append(f'{where}: entry {k}: {name!r} is not set here: T3 sets it per session, and managed env '
                            'would override T3\'s value without T3 knowing (that entry is left out)')
        elif machine_file.SECRET_KEY.search(name) and name not in HARNESS_ENV:
            problems.append(f'{where}: entry {k}: {name!r} looks like a secret, and the managed settings are readable '
                            'by every user (that entry is left out)')
        elif isinstance(value, str) and ('\0' in value or len(value) > 4096):
            problems.append(f'{where}: entry {k}: the value of {name!r} must be at most 4096 characters, without NUL '
                            '(that entry is left out)')
        else:
            seen.add(name)
            env[name] = None if value is None else str(value)
    return {k: v for k, v in env.items() if v is not None}, problems


def defaults(hook):
    return {k: copy.deepcopy(d) for k, (_t, d, _c) in SPEC[hook].items()}


def _row_problem(k, v):
    """The problem of one refuseScripts row, or None."""
    if not isinstance(v, dict) or set(v) - {'name', 'flag', 'why'} or not isinstance(v.get('name'), str) \
            or not isinstance(v.get('flag'), str) or not isinstance(v.get('why', ''), str):
        return f'entry {k} must be {{"name": "<file name>", "flag": "<flag>", "why": "<text>"}}'
    if not re.match(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$', v['name']) \
            or not re.sub(r'[^a-z0-9]', '', os.path.splitext(v['name'])[0].lower()):
        return f'entry {k}: "name" must be a plain file name, not {v["name"]!r}'
    if not re.match(r'^-{1,2}[A-Za-z0-9][A-Za-z0-9-]*$', v['flag']):
        return f'entry {k}: "flag" must be one option like --fix, not {v["flag"]!r}'
    return None


def _project_problem(k, v):
    """The problem of one facts.projects row, or None."""
    if not isinstance(v, dict) or set(v) - {'match', 'dirs', 'text', 'name', 'start', 'compact'} \
            or not isinstance(v.get('match'), str) or not isinstance(v.get('dirs', []), list) \
            or not isinstance(v.get('text', ''), str) or not isinstance(v.get('name', ''), str) \
            or not isinstance(v.get('compact', ''), str) or 'start' in v and not (
                isinstance(v['start'], list) and v['start'] and all(isinstance(a, str) and a for a in v['start'])):
        return (f'entry {k} must be {{"match": "<host/owner/repo or a folder>", "dirs": [<paths>], "text": "<text>", '
                '"name": "<its folder under the record repo\'s projects folder>", "start": ["<command>", "<arg>"], '
                '"compact": "<a text file>"}')
    if v.get('compact') and _path(v['compact']):
        return f'entry {k}: "compact" {v["compact"]!r} {_path(v["compact"])}'
    if v.get('name') and not _NAME_RE.match(v['name']):
        return f'entry {k}: "name" must be one folder name (letters, digits, . _ -), not {v["name"]!r}'
    m = v['match']
    if m.startswith('/') or m.startswith('~/'):
        if _path(m):
            return f'entry {k}: "match" {m!r} {_path(m)}'
    elif not re.match(r'^[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._/-]+$', m):
        return f'entry {k}: "match" must be a remote as host/owner/repo or a folder, not {m!r}'
    p = _paths(v.get('dirs', []))
    return f'entry {k}: "dirs": {p}' if p else None


_NAME_RE = re.compile(r'^(?!\.\.?$)[A-Za-z0-9._-]+$')


def _record_problem(k, v):
    """The problem of one facts.records row, or None."""
    if not isinstance(v, dict) or set(v) - {'path', 'projectsDir', 'shared'} or not isinstance(v.get('path'), str) \
            or not isinstance(v.get('projectsDir', 'projects'), str) or not isinstance(v.get('shared', []), list):
        return (f'entry {k} must be {{"path": "<the record repo\'s checkout>", "projectsDir": "projects", '
                '"shared": ["machines", "orch", "shared"]}')
    if not v['path'] or _path(v['path']):
        return f'entry {k}: "path" {v["path"]!r} {_path(v["path"]) or "must not be empty"}'
    for name in [v.get('projectsDir', 'projects')] + v.get('shared', []):
        if not isinstance(name, str) or not _NAME_RE.match(name):
            return (f'entry {k}: a folder of the record repo must be one folder name (letters, digits, . _ -), '
                    f'not {name!r}')
    return None


ROW_CHECKS = {'refuseScripts': _row_problem, 'projects': _project_problem, 'records': _record_problem,
              'heavyCommands': _heavy_problem, 'testCommands': _job_problem,
              'typecheckCommands': _job_problem, 'renderCommands': _job_problem,
              'refuseCommands': _command_row_problem, 'files': _budget_problem}


def _own(section, hook):
    """(settings, [problems]) of one hook from its own part of the section. Each key is checked on its own: a bad
    key keeps its built-in default (and is named), the others keep their values; a bad refuseScripts row is dropped
    (and named), the good rows stay. An unknown key of its own part (a typo, or a newer kit's key) is named and
    ignored."""
    out, problems = defaults(hook), []
    where = f'{KIT}.{hook}'
    part = section.get(hook, {})
    if not isinstance(part, dict):
        return out, [f'{where}: must be a JSON object (built-in defaults used)']
    for key, value in part.items():
        if key not in SPEC[hook]:
            problems.append(f'{where}: unknown key {key!r} (ignored; known: {", ".join(sorted(SPEC[hook]))})')
            continue
        if key in ROW_CHECKS and isinstance(value, list):
            rows = []
            for k, row in enumerate(value):
                p = ROW_CHECKS[key](k, row)
                if p:
                    problems.append(f'{where}.{key}: {p} (that entry is left out)')
                else:
                    rows.append(row)
            out[key] = rows
            continue
        try:
            out[key] = machine_file.fields({key: value}, {key: SPEC[hook][key]}, where)[key]
        except machine_file.MachineFileError as e:
            problems.append(f'{e} (built-in default used)')
    return out, problems


def _section():
    """(section or None, problem or None). Never raises."""
    try:
        return machine_file.read_section(KIT, MACHINE_PATH, OWNER_UID, optional=True), None
    except machine_file.MachineFileError as e:
        return None, str(e)
    except Exception as e:  # noqa: BLE001 - a guard keeps its defaults whatever the file holds
        return None, f'{type(e).__name__}: {e}'


def load(hook):
    """(settings of one hook with defaults filled in, problem text or None). Never raises. A hook reads only its
    own part: another hook's part, or a key no hook knows (a later kit's), never changes what it gets."""
    section, problem = _section()
    if section is None:
        return defaults(hook), problem
    try:
        out, problems = _own(section, hook)
    except Exception as e:  # noqa: BLE001
        return defaults(hook), f'{type(e).__name__}: {e}'
    return out, '; '.join(problems) or None


def load_all():
    """{hook: settings}, [problems]: for the self-check, which is strict: it also names keys no hook knows."""
    section, problem = _section()
    if section is None:
        return {h: defaults(h) for h in HOOKS}, [problem] if problem else []
    out, problems = {}, []
    for key in section:
        if key not in SPEC and key != 'harnessEnv':
            problems.append(f'{KIT}: unknown key {key!r} (ignored by every hook; known: {", ".join(HOOKS)})')
    for hook in HOOKS:
        out[hook], p = _own(section, hook)
        problems += p
    problems += harness_env(section)[1]
    return out, problems


def expand(path, home=None):
    """A configured path for this user: "~/x" under home (default: $HOME, as the hooks always did)."""
    if path.startswith('~/'):
        return os.path.join(home if home is not None else os.path.expanduser('~'), path[2:])
    return path


def problem_text(name, problem):
    """The one line that says a hook runs on (some of) its built-in defaults."""
    return (f'{name}: the machine file\'s "{KIT}" section cannot be used as written ({problem}); built-in defaults '
            'used for that part. Tell the owner; `agent-guards self-check` names every problem.')


def notice(name, problem, event, out=None):
    """The hook's answer `out` (a dict or None) with the config problem added where the agent and the owner see
    it: systemMessage (shown in the session), and for the events that take it, additionalContext (read by the
    agent); a block reason gets it appended. None when there is nothing to say."""
    if not problem:
        return out
    text = problem_text(name, problem)
    out = dict(out or {})
    out['systemMessage'] = (out['systemMessage'] + ' ' + text) if out.get('systemMessage') else text
    if out.get('decision') == 'block' and isinstance(out.get('reason'), str):
        out['reason'] += ' (' + text + ')'
    ev = (event or {}).get('hook_event_name') if isinstance(event, dict) else None
    if ev in ('PreToolUse', 'PostToolUse', 'UserPromptSubmit'):
        hso = dict(out.get('hookSpecificOutput') or {}, hookEventName=ev)
        hso['additionalContext'] = (hso['additionalContext'] + ' ' + text) if hso.get('additionalContext') else text
        out['hookSpecificOutput'] = hso
    return out


NOTICE_DIR = '~/.cache/agent-guards/notices'
NOTICE_DAYS = 7


def first_notice(text, event, home=None):
    """True the first time a session sees `text` (a speed hook's config notice), False after: a broken machine file
    costs the agent one notice per hook per session, not one on every call (#1151). A marker file per (session,
    text) in ~/.cache/agent-guards/notices, made with O_EXCL, so two calls at once still say it once; markers older
    than NOTICE_DAYS go when a new one is made. No session id, or a folder it cannot write: True (say it every
    time rather than never)."""
    sid = event.get('session_id') if isinstance(event, dict) else None
    if not isinstance(sid, str) or not sid:
        return True
    folder = expand(NOTICE_DIR, home)
    name = hashlib.sha256(f'{sid}\0{text}'.encode()).hexdigest()[:32]
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)   # a file there raises FileExistsError too: not "seen"
    except OSError:
        return True
    try:
        fd = os.open(os.path.join(folder, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    except OSError:
        return True
    os.close(fd)
    try:
        old = time.time() - NOTICE_DAYS * 86400
        for e in os.scandir(folder):
            if e.is_file(follow_symlinks=False) and e.stat(follow_symlinks=False).st_mtime < old:
                os.unlink(e.path)
    except OSError:
        pass
    return True


def warn(name, problem):
    """One line on stderr about a config problem (also in the hook's answer: notice); the hook goes on."""
    if problem:
        try:
            sys.stderr.write(problem_text(name, problem) + '\n')
        except Exception:  # noqa: BLE001
            pass
