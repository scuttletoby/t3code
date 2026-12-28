"""The kit's machine facts: the "cleaner" section of the machine file (fork-kit/common/machine_file.py).

The code holds the rules and every refusal; the section holds only what differs per machine: which folders, which
repositories, how many days. It can make the cleaner keep more (mustKeep, longer waits) and can turn rules on, but
no key takes a refusal away, and the floors below cannot be lowered. An empty section means every rule does nothing.
KEY_KINDS says, for every key, which of these it is; a test fails for a key that is not in it.
"""
import fnmatch, glob, os, pwd, re, stat, tempfile

import machine_file

KIT = 'cleaner'
MACHINE_FILE = None  # tests only: read this file instead of the fixed path
MACHINE_OWNER = 0    # tests only: the uid that must own it (root)
HOME = None          # tests only: this home folder instead of the running user's own

# Never deleted, whatever a rule or the section says: the agent tools' homes whole (transcripts, sessions, their
# databases, settings and logins) and T3's data folders (its databases and logs; `dev` is a development build's).
# `~` is the home of the user the cleaner runs as; * and ? match within one path part.
AGENT_HOMES = (
    '~/.claude*', '~/.codex*',
    # other agent tools, where they keep sessions, history and logins
    '~/.gemini', '~/.qwen', '~/.cursor', '~/.config/Cursor', '~/.aider*', '~/.continue', '~/.copilot',
    '~/.config/github-copilot', '~/.codeium', '~/.kiro', '~/.amazon-q', '~/.config/amazon-q', '~/.local/share/amazon-q',
    '~/.config/opencode', '~/.local/share/opencode', '~/.local/state/opencode', '~/.config/crush',
    '~/.local/share/crush', '~/.config/goose', '~/.local/share/goose', '~/.config/amp', '~/.local/share/amp',
)
T3_DATA = ('~/.t3*/userdata', '~/.t3*/dev')
MUST_KEEP = AGENT_HOMES + T3_DATA
# The classes of the disk report (`fork-cleaner report`, report.py), in its order: the one list it sizes. Each name
# says what it measures. A rule's class ('rule:<name>') is what that rule looks at: the worktrees and clones of the
# listed repositories, the temp entries a pattern takes, and every Docker volume, named ones too (Docker measures
# them all; the rule takes only unused anonymous ones). A must-keep class is its group above, whole: the agent
# tools' home folders (transcripts, sessions, settings, caches) and T3's data. None is a class no rule takes yet.
# What is in none of them is "everything else". A new rule (rules.RULES) or must-keep group gets its class here
# (report.test.py fails until it does).
CLASSES = (
    ('worktrees', 'rule:worktrees'),
    ('all docker volumes', 'rule:docker'),
    ('temp', 'rule:tmp'),
    ('cold folders', 'rule:compress-cold'),
    ('dedupe folders', 'rule:dedupe'),
    ('agent scratch', 'rule:agent-scratch'),
    ('idle folders', 'rule:idle'),
    ('loose clones', 'rule:clones'),
    ('work folders', 'rule:work-folders'),
    ('update backups', 'rule:pack-backups'),
    ('checkpoint repos', 'rule:checkpoints'),
    ('agent tool homes', AGENT_HOMES),
    ('T3 data', T3_DATA),
    ('build caches', None),
)
# Never deleted wherever they are: a folder or file with one of these names, and anything that holds one.
MUST_KEEP_NAMES = ('repair-backups', '*log-archive*')
MIN_MERGED_HOURS = 24    # a worktree goes no sooner than this after its pull request merged
MIN_USED_HOURS = 24      # nor sooner than this after anything in it or its own git state last changed
MIN_DOCKER_DAYS = 7      # an unused anonymous volume goes no sooner than this after it was made
MIN_LOG_LINES = 10
MIN_COLD_DAYS = 7        # compress-cold: a file is compressed no sooner than this after it was last changed or read
MIN_KEEP_FREE_GB = 1     # compress-cold: the disk keeps at least this much free with a whole copy written
MIN_IDLE_DAYS = 7        # idle: an entry goes no sooner than this after anything in it last changed
MIN_CHECKPOINT_DAYS = 1  # checkpoints: settled/archived/superseded refs go no sooner than this
MAX_IDLE_DEPTH = 8       # idle: `holds` looks this many folders down at most
# Folders compress-cold never takes, whatever the section says, nor a folder inside one or holding one: Claude Code
# reads its transcripts as plain text (resume, usage scans), so they stay as they are (#468).
COMPRESS_NEVER = ('~/.claude*',)
# Folder names compress-cold never takes or enters (#468: the log archive stays as it is). `repair-backups`, the
# other must-keep name, may be compressed: #468 names it.
COMPRESS_NEVER_NAMES = ('*log-archive*',)
MIN_SCRATCH_DAYS = 3     # an agent session's scratch folder goes no sooner than this after anything in it changed
MIN_KEEP_FILE_BYTES = 64 * 1024     # keep first: files up to at least this size are copied before a delete
# Keep first (agentScratch.keepFirst): what is copied to the archive before a session's scratch folder goes. The
# default is chosen from a survey of real scratch folders: the small text reports an agent writes directly in its
# scratchpad, or one folder down (notes, results, verdicts), and not the clones and downloads deeper in it.
KEEP_FIRST_PATTERNS = ('scratchpad/*.md', 'scratchpad/*.json', 'scratchpad/*.txt', 'scratchpad/*.tsv',
                       'scratchpad/*.csv', 'scratchpad/*/*.md')
# The full output of an agent's background commands (`tasks/<id>.output`; a transcript holds only what the agent
# read back). Kept first up to maxFileBytes each; a larger one is not copied and does not hold the session, but the
# manifest names it with its size and sha256.
KEEP_FIRST_OUTPUTS = ('tasks/*.output',)
# Where agent tools keep a session's transcript, as folders of `<id>.jsonl` files and `<id>/` folders. Only their
# times are read. A link in the path is followed (a config folder that is a link), and every folder is used by its
# real path.
TRANSCRIPT_GLOBS = ('~/.claude*/projects/*',)
# Never an agent-scratch root: the shared temp folders themselves (every user's and every program's entries are
# directly in them). The root must be a folder of one user's own, such as /tmp/claude-<uid>. The user's own runtime
# folder (/run/user/<uid>, $XDG_RUNTIME_DIR) is refused too: every program of the user keeps its entries there.
SHARED_TEMP = ('/tmp', '/var/tmp', '/dev/shm', '/run/user', '/run/user/{uid}')
# The clones rule (rules.py): a loose clone goes no sooner than this after anything in it or its git state changed
# (usedHours), and no sooner than MIN_CLONE_FINISHED_HOURS after that once its branch is finished (finishedHours).
MIN_CLONE_USED_HOURS = 6
MIN_CLONE_FINISHED_HOURS = 1
# Where T3 keeps its threads and projects: a clone a live thread or project names as its workspace is never taken.
WORKSPACE_GLOBS = ('~/.t3*/userdata/state*.sqlite',)
# pack-backups (pack.py): the update tool's backup folders, by the start of their names.
BACKUP_PREFIXES = ('t3-copy-', 't3-switch-')
# Folders any tool rebuilds, so an ignored one does not keep a worktree. A repository adds its own (regenerable).
REGENERABLE = ('node_modules', '__pycache__', '.pytest_cache')

UNIT_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9@._:-]*\.timer$')
# `fork-cleaner daily` (daily.py): 'compare' plans, reports and compares and never deletes; 'run' deletes.
DAILY_MODES = ('compare', 'run')
TIME_RE = re.compile(r'^(?:[01]\d|2[0-3]):[0-5]\d$')
GITHUB_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$')


def _at_least(floor):
    return lambda value: None if value >= floor else f'must be a whole number >= {floor}'


def _path(value):
    """A path is absolute or starts with ~/ and has no . or .. part."""
    if not isinstance(value, str):
        return f'must be a path (not {value!r})'
    rest = value[2:] if value.startswith('~/') else value[1:] if value.startswith('/') else None
    if rest is None:
        return f'must be an absolute path or start with ~/ (not {value!r})'
    parts = rest.split('/')
    if not rest or any(p in ('', '.', '..') for p in parts[:-1]) or parts[-1] in ('.', '..'):
        return f'must name a folder or file, without . or .. (not {value!r})'
    return None


def _paths(value):
    return next((problem for problem in map(_path, value) if problem), None)


def _name_glob(value):
    return isinstance(value, str) and value not in ('', '.', '..') and '/' not in value and '\0' not in value


def _names(value):
    """Literal names only: a pattern such as * would make every ignored file build output and so take the
    "ignored files" refusal away."""
    bad = [v for v in value if not _name_glob(v) or any(c in v for c in '*?[]\\')]
    return f'every entry must be a plain name, without / or a wildcard (not {bad[0]!r})' if bad else None


def _name_globs(value):
    bad = [v for v in value if not _name_glob(v)]
    return f'every entry must be a name pattern without / (not {bad[0]!r})' if bad else None


def _patterns(value):
    for pattern, days in value.items():
        if not _name_glob(pattern):
            return f'{pattern!r} must be a name pattern without /'
        if type(days) is not int or days < 1:
            return f'{pattern!r}: days must be a whole number >= 1 (not {days!r})'
    return None


def _globs(value):
    bad = [v for v in value if not isinstance(v, str) or not v or '\0' in v]
    return f'every entry must be a branch name pattern (not {bad[0]!r})' if bad else None


def _unit(value):
    bad = [v for v in value if not (isinstance(v, str) and UNIT_NAME.match(v))]
    return f'every entry must be a timer unit name such as old-cleaner.timer (not {bad[0]!r})' if bad else None


def _mode(value):
    return None if value in DAILY_MODES else f'must be one of {", ".join(DAILY_MODES)} (not {value!r})'


def _window(value):
    if not value:
        return None
    parts = value.split('-')
    if len(parts) != 2 or not all(TIME_RE.match(p) for p in parts) or parts[0] == parts[1]:
        return 'must be "HH:MM-HH:MM" in UTC (two different 24-hour times; may cross midnight), or "" for off'
    return None


def _globs_rel(value):
    """Relative path patterns: parts split by /, * and ? within one part; no empty, . or .. part. At least one:
    an empty list would turn keep first off, and no key may take that away."""
    if not value:
        return 'must name at least one pattern (keep first cannot be turned off)'
    for v in value:
        if not isinstance(v, str) or not v or v.startswith('/') or '\0' in v:
            return f'every entry must be a relative path pattern such as scratchpad/*.md (not {v!r})'
        if any(part in ('', '.', '..') for part in v.split('/')):
            return f'every entry must name files without an empty, . or .. part (not {v!r})'
    return None


def _globs_abs(value):
    """Folder patterns, absolute or from ~/, * and ? within one part. At least one."""
    if not value:
        return 'must name at least one folder pattern'
    return next((problem for problem in map(_path, value) if problem), None)


def _root_glob(value):
    """A folder pattern: a path (_path) whose parts may hold * and ? (within that one part), no [ ] or \\."""
    problem = _path(value)
    if problem is None and any(c in value for c in '[]\\'):
        problem = f'may hold * and ? as wildcards, not [ ] or \\ (not {value!r})'
    return problem


def _between(low, high):
    return lambda value: None if low <= value <= high else f'must be a whole number from {low} to {high}'
def _prefixes(value):
    """Literal name starts (no wildcard, no /), at least 3 characters: a prefix such as '' or 't' would make every
    folder there a backup."""
    bad = [v for v in value if not (isinstance(v, str) and len(v) >= 3 and _name_glob(v) and not any(c in v for c in '*?[]\\'))]
    return f'every entry must be the plain start of a name, 3 or more characters, no / or wildcard (not {bad[0]!r})' if bad else None


def _github(value):
    return None if GITHUB_NAME.match(value) else f'must be owner/name (not {value!r})'


SPEC = {
    'logFile': (str, '~/.local/state/fork-cleaner/cleaner.log', _path),
    'logLines': (int, 5000, _at_least(MIN_LOG_LINES)),
    'mustKeep': (list, (), _paths),             # more paths that are never deleted; nothing takes one off the list
    'worktrees': (dict, {}, None),
    'docker': (dict, {}, None),
    'tmp': (dict, {}, None),
    'agentScratch': (dict, {}, None),
    'daily': (dict, {}, None),
    'compressCold': (dict, {}, None),
    'dedupe': (dict, {}, None),
    'report': (dict, {}, None),
    'idle': (dict, {}, None),
    'clones': (dict, {}, None),
    'workFolders': (list, (), None),
    'backups': (dict, {}, None),
    'checkpoints': (dict, {}, None),
}
# `fork-cleaner report` (report.py, #982): under warnFreeGB free on the home folder's disk the line ends with a LOW DISK
# warning naming the largest folders in the home folder. 0 turns the warning off.
REPORT_SPEC = {
    'warnFreeGB': (int, 60, _at_least(0)),
}
WORKTREES_SPEC = {
    'repos': (list, (), None),
    'mergedHours': (int, MIN_MERGED_HOURS, _at_least(MIN_MERGED_HOURS)),
    'usedHours': (int, MIN_USED_HOURS, _at_least(MIN_USED_HOURS)),
}
REPO_SPEC = {
    'root': (str, machine_file.REQUIRED, _path),        # the folder the clones and worktrees are directly in
    'github': (str, machine_file.REQUIRED, _github),    # owner/name: only folders whose origin is this repository
    'regenerable': (list, (), _names),                  # names of ignored build output, on top of REGENERABLE
    'branches': (list, (), _globs),                     # branch name patterns a worktree must be on; none: any
    'mergedBranches': (bool, False, None),              # also delete merged local branches `branches` names (#519)
    'pushedToDefault': (bool, False, None),             # no PR needed once the default branch holds it (#855)
    'clones': (list, (), _paths),                       # more full clones of it, outside root: only their merged branches go
}
DOCKER_SPEC = {
    'enabled': (bool, False, None),
    'days': (int, MIN_DOCKER_DAYS, _at_least(MIN_DOCKER_DAYS)),
}
TMP_SPEC = {
    'root': (str, '/tmp', _path),
    'patterns': (dict, {}, _patterns),                  # name pattern -> days without a change; the first match counts
    'tests': (dict, {}, None),
    'maxEntries': (int, 1000, _at_least(1)),            # deletes, kept and report-only entries per plan or run, each
}
# The folders tests leave in the temp folder (#1604): taken after `patterns`, and only reported until `enforce` is on.
TMP_TESTS_SPEC = {
    'prefixes': (list, (), _names),                     # plain name starts, never a wildcard
    'days': (int, 2, _at_least(1)),
    'enforce': (bool, False, None),
}
# The agent-scratch rule (rules.py): the scratch folders agent sessions leave in the temp folder, `<root>/<project>/
# <session id>`. Off unless enabled. `{uid}` in root is the user's id (Claude Code's own folder is /tmp/claude-<uid>).
SCRATCH_SPEC = {
    'enabled': (bool, False, None),
    'root': (str, '/tmp/claude-{uid}', _path),
    'days': (int, MIN_SCRATCH_DAYS, _at_least(MIN_SCRATCH_DAYS)),
    'transcripts': (list, TRANSCRIPT_GLOBS, _globs_abs),    # where the sessions' transcripts are (their times only)
    'keepFirst': (dict, {}, None),
}
# What is copied out of a session's folder before it is deleted, and where to (rules.keep_first).
KEEP_FIRST_SPEC = {
    'archive': (str, '~/.local/state/fork-cleaner/kept', _path),
    'patterns': (list, KEEP_FIRST_PATTERNS, _globs_rel),     # relative to the session folder; never empty
    'outputs': (list, KEEP_FIRST_OUTPUTS, _globs_rel),       # command output: a larger one is only named
    'maxFileBytes': (int, 256 * 1024, _at_least(MIN_KEEP_FILE_BYTES)),  # a larger file is not a small report
    'maxSessionBytes': (int, 8 * 1024 * 1024, _at_least(0)),  # more than this to keep first: the session stays whole
}
# `fork-cleaner daily`, what the timer runs (daily.py). Without the section it plans, reports and compares.
DAILY_SPEC = {
    'mode': (str, 'compare', _mode),
    'oldTimers': (list, (), _unit),                     # the timers of the tools it replaces: `run` refuses while one is on
    'outDir': (str, '~/.local/state/fork-cleaner/daily', _path),
    'keepDays': (int, 30, _at_least(1)),                # its dated plan and compare files are kept this long
    'compare': (list, (), None),                        # the old tools' dry runs (compare.py), each a COMPARE_SPEC
    # The timer starts it every hour; after the day's whole run it runs again (mode run only) while the disk of
    # lowFreePath has less than lowFreeGB free. 50 = twice t3-capacity's disk floor (heavy.disk.floorGb, 25). 0: once a day.
    'lowFreeGB': (int, 50, _at_least(0)),
    'lowFreePath': (str, '~/', lambda value: None if value == '~/' else _path(value)),   # ~/: the home folder
    # Optional UTC window ("HH:MM-HH:MM", may cross midnight; "" off) for one whole run per UTC day on a healthy disk.
    'wholeRunWindow': (str, '', _window),
}
# `compress-cold` (compress.py): files in these folders nobody changed or read for `days` are replaced by a checked
# zstd copy. Without folders the rule does nothing.
COMPRESS_SPEC = {
    'folders': (list, (), None),                        # each a FOLDER_SPEC
    'keepFreeGB': (int, 5, _at_least(MIN_KEEP_FREE_GB)),   # GB the disk keeps free with a whole copy written
}
FOLDER_SPEC = {
    'path': (str, machine_file.REQUIRED, _path),        # the folder; files at any depth in it are looked at
    'days': (int, machine_file.REQUIRED, _at_least(MIN_COLD_DAYS)),     # days without a change (or a read: compressCold)
    # On an overlay, bindfs or union filesystem (guard.LAYERED), or below one: the folders behind it (an upper or
    # lower folder, a bindfs source, and the folders above them) are not shown, so the folder is kept unless this
    # says its owner has checked that no git folder or KEEP file is there (#624).
    'layered': (bool, False, None),
}
# `dedupe` (dedupe.py, #486): files with the same bytes in these folders, none changed for its folder's `days`,
# become hard links of one of them. Each folder is a FOLDER_SPEC. Without folders the rule does nothing.
DEDUPE_SPEC = {
    'folders': (list, (), None),
    # More name patterns never linked, on top of dedupe.IN_PLACE. Missing (an older machine file) is not `[]`: with
    # folders named, the rule then links nothing (dedupe.plan_dedupe), so an upgrade never links a kind an older
    # cleaner refused.
    'writtenInPlace': (list, None, _name_globs),
}
COMPARE_SPEC = {
    'name': (str, machine_file.REQUIRED, None),
    'command': (list, machine_file.REQUIRED, None),     # argv; the first is an absolute path; run without a shell
    'pattern': (str, machine_file.REQUIRED, None),      # a regular expression whose one group is a path it would delete
}
# `idle` (idle.py): the direct entries of these folders that nothing changed in for `days`. Without folders the
# rule does nothing.
IDLE_SPEC = {
    'folders': (list, (), None),                        # each an IDLE_FOLDER_SPEC
}
# Idle folders every machine has, after the machine file's (#2387): the run folders fork-precheck (agent-guards) keeps
# after a failure, so a fix can rerun only what failed; without this they would grow without end. One that clashes
# with the machine file (in a must-keep path, another rule's folder) is left out: a built-in entry only keeps more.
IDLE_BUILT_IN = ({'root': '~/.local/state/fork-precheck/runs', 'names': ['run-*'], 'days': 7},)
IDLE_FOLDER_SPEC = {
    'root': (str, machine_file.REQUIRED, _root_glob),   # the folders, * and ? within one part; their direct entries
    'names': (list, ('*',), _name_globs),               # name patterns of the entries looked at (never a hidden one)
    'holds': (list, (), _names),                        # literal names; an entry must be a folder holding one
    'depth': (int, 3, _between(1, MAX_IDLE_DEPTH)),     # how many folders down `holds` looks (1: directly in it)
    'days': (int, machine_file.REQUIRED, _at_least(MIN_IDLE_DAYS)),
    'keepNewest': (int, 0, _at_least(0)),               # the newest this many entries it takes always stay
}
# The clones rule (rules.py): loose clones directly in each root, of any GitHub repository, go when nothing in
# them is only here and either their branch is finished (its pull request merged or closed, or its remote branch is
# gone) and finishedHours passed, or nothing changed in them for usedHours. Without roots the rule does nothing.
CLONES_SPEC = {
    'roots': (list, (), None),                          # each a CLONE_ROOT_SPEC
    'usedHours': (int, 24, _at_least(MIN_CLONE_USED_HOURS)),
    'finishedHours': (int, 2, _at_least(MIN_CLONE_FINISHED_HOURS)),
    'workspaces': (list, (), _globs_abs),    # more databases naming workspaces; T3's own (WORKSPACE_GLOBS) always
}
WORK_FOLDER_SPEC = {
    'root': (str, machine_file.REQUIRED, _path),
    'approved': (list, (), _names),
    'keep': (list, (), _name_globs),
    'move': (list, (), _names),
    'regenerable': (list, (), _names),
}
CLONE_ROOT_SPEC = {
    'root': (str, machine_file.REQUIRED, _path),        # the folder the clones are directly in
    'regenerable': (list, (), _names),                  # names of ignored build output, on top of REGENERABLE
}
# pack-backups (pack.py): in `folder`, the newest `keep` backups of each prefix stay as they are; each older backup
# folder is packed into <name>.tar.zst, read back, and only then removed. No archive is ever deleted. Without a
# folder the rule does nothing.
BACKUPS_SPEC = {
    'folder': (str, '', lambda value: None if value == '' else _path(value)),
    'keep': (int, 2, _at_least(1)),
    'prefixes': (list, BACKUP_PREFIXES, lambda value: _prefixes(value)),
}
# checkpoints (checkpoints.py): prune T3 checkpoint refs (`refs/t3/...`) of deleted, settled/archived, and
# superseded live provider-thread sessions in listed git repositories, always keeping refs a live thread can restore.
CHECKPOINTS_SPEC = {
    'repos': (list, (), _paths),
    'days': (int, 7, _at_least(MIN_CHECKPOINT_DAYS)),
    'supersededDays': (int, 7, _at_least(MIN_CHECKPOINT_DAYS)),
    'workspaces': (list, (), _globs_abs),    # more T3 databases to consult; WORKSPACE_GLOBS always included
}
SOURCE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')


# What each key can do. 'keeps more': it can only make the cleaner keep more. 'picks': it names what a rule looks
# at or turns a rule on; every candidate still passes every refusal. 'floor': a number that cannot go below its
# floor. 'own file': the cleaner's own log (it must be a new file or the cleaner's, never a must-keep path).
# 'report only': read by `fork-cleaner report` alone, which deletes nothing.
# 'loosens': it takes a refusal away for what it names. `regenerable` does, only for literal names it lists (never
# a wildcard and never a credential-looking name), and `layered`, only the layered-filesystem refusal for the one
# folder it is set on (every other check, the markers above it it can see among them, still holds). 'compare only': read by `fork-cleaner compare`
# alone, which runs another tool's dry run and reads its output; it decides no delete. The compressCold keys pick
# folders, also in must-keep paths: that rule deletes no content (it keeps every file, as a copy read back and
# checked before the original goes), and every other refusal still holds there (compress.py).
KEY_KINDS = {
    'logFile': 'own file', 'logLines': 'floor', 'mustKeep': 'keeps more', 'worktrees': 'picks', 'docker': 'picks',
    'tmp': 'picks', 'worktrees.repos': 'picks', 'worktrees.mergedHours': 'floor', 'repos.root': 'picks',
    'repos.github': 'picks', 'repos.regenerable': 'loosens', 'docker.enabled': 'picks', 'docker.days': 'floor',
    'tmp.root': 'picks', 'tmp.patterns': 'picks', 'worktrees.usedHours': 'floor', 'repos.branches': 'picks',
    'tmp.tests': 'picks', 'tmp.maxEntries': 'picks', 'tests.prefixes': 'picks', 'tests.days': 'floor',
    'tests.enforce': 'picks',
    'repos.mergedBranches': 'picks', 'repos.clones': 'picks',
    # pushedToDefault takes `no merged PR` away, only for a branch whose HEAD GitHub's default branch holds right now
    # (#855); every other refusal, `used under N h ago` among them, still holds.
    'repos.pushedToDefault': 'loosens',
    'daily': 'picks', 'daily.mode': 'picks', 'daily.oldTimers': 'keeps more', 'daily.outDir': 'own file',
    'daily.keepDays': 'floor', 'daily.compare': 'compare only',
    # how often, not what: a run more takes nothing a run once a day would not (every check is made again).
    'daily.lowFreeGB': 'picks', 'daily.lowFreePath': 'picks', 'daily.wholeRunWindow': 'picks',
    'compare.name': 'compare only',
    'compare.command': 'compare only', 'compare.pattern': 'compare only',
    'compressCold': 'picks', 'compressCold.folders': 'picks', 'compressCold.keepFreeGB': 'floor',
    'folders.path': 'picks', 'folders.days': 'floor', 'folders.layered': 'loosens',
    # dedupe deletes no content either (every name keeps its bytes and metadata); its folders never are or hold a
    # must-keep path, and every refusal holds in them (dedupe.py). writtenInPlace picks too: its patterns keep more,
    # but missing it links nothing and `[]` turns linking on.
    'dedupe': 'picks', 'dedupe.folders': 'picks', 'dedupe.writtenInPlace': 'picks',
    # agentScratch: on, its folder and its days pick what it looks at. keepFirst only adds a copy before a delete:
    # more patterns copy more; maxFileBytes has a floor; a session with more than maxSessionBytes to copy stays
    # whole, so the cap picks which sessions the rule may take at all (every refusal still holds for them). The
# transcript folders pick where a session's transcript is looked for; a folder pattern that matches nothing keeps
# every session ("could not read"), so a wrong entry keeps more, but leaving a real folder out would not.
    'agentScratch': 'picks', 'agentScratch.enabled': 'picks', 'agentScratch.root': 'picks',
    'agentScratch.days': 'floor', 'agentScratch.keepFirst': 'picks', 'agentScratch.transcripts': 'picks',
    'keepFirst.archive': 'own file', 'keepFirst.patterns': 'keeps more', 'keepFirst.outputs': 'keeps more',
    'keepFirst.maxFileBytes': 'floor', 'keepFirst.maxSessionBytes': 'picks',
    # report: read by `fork-cleaner report` alone, which deletes nothing; it says when to warn of a low disk (#982).
    'report': 'report only', 'report.warnFreeGB': 'report only',
    # idle: its folders, names and depth pick what it looks at; `holds` and keepNewest only keep more (an entry must
    # hold a name; the newest stay); every refusal holds for each entry, and inside a git work tree an entry goes
    # only when git has no file in it that is not ignored (idle.py).
    'idle': 'picks', 'idle.folders': 'picks', 'idleFolder.root': 'picks', 'idleFolder.names': 'picks',
    'idleFolder.holds': 'keeps more', 'idleFolder.depth': 'picks', 'idleFolder.days': 'floor',
    'idleFolder.keepNewest': 'keeps more',
    # clones: the roots pick what it looks at; the hours have floors. The workspace databases pick where a live
    # thread's workspace is looked for: a pattern that matches nothing protects no workspace (as without T3), but
    # every other refusal still holds.
    'clones': 'picks', 'clones.roots': 'picks', 'clones.usedHours': 'floor', 'clones.finishedHours': 'floor',
    'clones.workspaces': 'keeps more', 'roots.root': 'picks',
    # backups: the folder and the prefixes pick what it looks at; keep has a floor. It deletes no content (every
    # folder is packed and read back before it goes; no archive is deleted).
    'backups': 'picks', 'backups.folder': 'picks', 'backups.keep': 'floor', 'backups.prefixes': 'picks',
    'roots.regenerable': 'loosens',
    'workFolders': 'picks', 'workFolder.root': 'picks', 'workFolder.approved': 'picks',
    'workFolder.keep': 'keeps more', 'workFolder.move': 'keeps more', 'workFolder.regenerable': 'loosens',
    # checkpoints: repos picks which git repositories to prune; days/supersededDays have floors; workspaces adds
    # more T3 databases (every matched DB's live threads are kept).
    'checkpoints': 'picks', 'checkpoints.repos': 'picks', 'checkpoints.days': 'floor',
    'checkpoints.supersededDays': 'floor', 'checkpoints.workspaces': 'keeps more',
}


def _holds(folder, path):
    """True when `folder` is `path` or a folder above it."""
    return folder == '/' or path == folder or path.startswith(folder + '/')


def _transcript_overlap(root, globs):
    """The transcript folder (pattern, or a folder it matches now) that the agent-scratch root is, is inside or
    holds, by its path and by its real path; None when there is none. Agent logs are never deleted (README)."""
    real = os.path.realpath(root)
    for pattern in globs:
        want = pattern.strip('/').split('/')
        for path in (root, real):
            have = path.strip('/').split('/')
            if all(fnmatch.fnmatchcase(a, b) for a, b in zip(have, want)):
                return pattern
        for folder in sorted(glob.glob(pattern)):
            folder = os.path.realpath(folder)
            if os.path.isdir(folder) and (_holds(real, folder) or _holds(folder, real)):
                return folder
    return None


def must_keep_match(patterns, path):
    """The must-keep pattern `path` is equal to, inside of or a folder above; None when there is none."""
    parts = tuple(path.split('/')[1:])
    for pattern in patterns:
        if all(fnmatch.fnmatchcase(part, glob) for part, glob in zip(parts, pattern)):
            return pattern
    return None


class Repo:
    def __init__(self, root, github, regenerable, branches=(), merged_branches=False, pushed_to_default=False,
                 clones=()):
        self.root, self.github, self.regenerable, self.branches = root, github, regenerable, branches
        self.merged_branches, self.pushed_to_default = merged_branches, pushed_to_default
        self.clones = clones    # full clones outside root whose merged branches go; the clones themselves never do


class CloneRoot:
    """One folder of loose clones (the clones rule); `regenerable` as a Repo's."""

    def __init__(self, root, regenerable):
        self.root, self.regenerable = root, regenerable


class WorkRoot(CloneRoot):
    def __init__(self, root, keep=(), move=(), regenerable=(), approved=()):
        super().__init__(root, regenerable)
        self.keep, self.move, self.approved = tuple(keep), tuple(move), frozenset(approved)


class ColdFolder:
    """One folder of compress-cold: its files untouched for `days` are compressed."""

    def __init__(self, path, days, layered=False):
        self.path, self.days, self.layered = path, days, layered


class IdleFolder:
    """One folder entry of the idle rule: `text` as written, `roots` the folders it matched when the config was
    read."""

    def __init__(self, text, roots, names, holds, depth, days, keep):
        self.text, self.roots, self.names, self.holds = text, roots, names, holds
        self.depth, self.days, self.keep = depth, days, keep


class Source:
    """One old tool's dry run for `fork-cleaner compare`."""

    def __init__(self, name, command, pattern):
        self.name, self.command, self.pattern = name, command, pattern


def _source(entry, at):
    values = machine_file.fields(entry, COMPARE_SPEC, at)
    if not SOURCE_NAME.match(values['name']):
        raise machine_file.MachineFileError(f'{at}.name: must be a short name of letters, digits, . _ - (not {values["name"]!r})')
    command = values['command']
    if not command or not all(isinstance(arg, str) and arg and '\0' not in arg for arg in command):
        raise machine_file.MachineFileError(f'{at}.command: must be a list of non-empty strings (the program and its arguments)')
    if not command[0].startswith('/'):
        raise machine_file.MachineFileError(f'{at}.command: the program must be an absolute path (not {command[0]!r})')
    try:
        pattern = re.compile(values['pattern'])
    except re.error as ex:
        raise machine_file.MachineFileError(f'{at}.pattern: not a regular expression ({ex})') from None
    if pattern.groups != 1:
        raise machine_file.MachineFileError(f'{at}.pattern: must have exactly one group, the path (has {pattern.groups})')
    return Source(values['name'], tuple(command), pattern)


def check_daily(section, where=KIT):
    """Validates the cleaner.daily section without touching the running user's home or uid, so the installer can
    refuse a bad daily setting (such as wholeRunWindow) as root."""
    daily = machine_file.fields({'daily': section['daily']} if 'daily' in section else {},
                                {'daily': (dict, {}, None)}, where)['daily']
    return machine_file.fields(daily, DAILY_SPEC, f'{where}.daily')


class Config:
    def __init__(self, section, where=KIT, home=None):
        values = machine_file.fields(section, SPEC, where)
        self.home = os.path.realpath(home or HOME or pwd.getpwuid(os.getuid()).pw_dir)
        self.log_lines = values['logLines']
        self.idle_roots = frozenset()       # set once its section is read (_idle): roots() holds them
        self.warn_free_gb = machine_file.fields(values['report'], REPORT_SPEC, f'{where}.report')['warnFreeGB']
        self.must_keep_text = MUST_KEEP + tuple(values['mustKeep'])
        # A path written through a symbolic link is kept as written and as the link resolves: both forms count.
        forms = []
        for text in self.must_keep_text:
            for form in (self._expand(text), os.path.realpath(self._expand(text))):
                if tuple(form.split('/')[1:]) not in forms:
                    forms.append(tuple(form.split('/')[1:]))
        self.must_keep = tuple(forms)
        self.must_keep_names = MUST_KEEP_NAMES
        log = self._expand(values['logFile'])       # its folder resolved; the file itself is never reached by a link
        self.log_file = os.path.join(os.path.realpath(os.path.dirname(log)), os.path.basename(log))
        self.lock_file = self.log_file + '.lock'
        self.journal_file = self.log_file + '.deleting'     # deletes started and not ended (engine.py)
        self.report_file = self.log_file + '.reported'      # the last line of the log the last report counted
        self.report_lock_file = self.report_file + '.lock'  # one report at a time (report.py)
        self.dedupe_cache = self.log_file + '.dedupe'           # what dedupe read and linked (dedupe.Cache)
        self.dedupe_own = self.log_file + '.dedupe-own'         # its own links since that was written
        self.tmp_start_file = self.log_file + '.tmp-start'      # where the tmp rule's next run goes on (rules.py)
        for own in (self.log_file, self.lock_file, self.journal_file, self.report_file, self.report_lock_file,
                    self.dedupe_cache, self.dedupe_own, self.tmp_start_file):
            kept = must_keep_match(self.must_keep, own)
            if kept is not None or any(fnmatch.fnmatchcase(part.lower(), glob) for part in own.split('/') for glob in MUST_KEEP_NAMES):
                raise machine_file.MachineFileError(f'{where}.logFile: {values["logFile"]} is in a must-keep path, '
                                                    'and the cleaner trims its log')

        tmp = machine_file.fields(values['tmp'], TMP_SPEC, f'{where}.tmp')
        tests = machine_file.fields(tmp['tests'], TMP_TESTS_SPEC, f'{where}.tmp.tests')
        self.tmp_patterns = tuple(tmp['patterns'].items())
        self.tmp_tests = tuple((prefix + '*', tests['days']) for prefix in tests['prefixes'])
        self.tmp_tests_enforce, self.tmp_max_entries = tests['enforce'], tmp['maxEntries']
        # Without a pattern the rule does nothing and its folder is no root, so the folder is not judged either.
        self.tmp_root = (self._root(tmp['root'], f'{where}.tmp.root') if self.tmp_patterns or self.tmp_tests
                         else self._expand(tmp['root']))

        scratch = machine_file.fields(values['agentScratch'], SCRATCH_SPEC, f'{where}.agentScratch')
        keep = machine_file.fields(scratch['keepFirst'], KEEP_FIRST_SPEC, f'{where}.agentScratch.keepFirst')
        self.scratch_enabled, self.scratch_days = scratch['enabled'], scratch['days']
        root_text = scratch['root'].replace('{uid}', str(os.getuid()))
        if '{' in root_text or '}' in root_text:
            raise machine_file.MachineFileError(f'{where}.agentScratch.root: only {{uid}} may stand in braces')
        # Off, the rule looks at nothing and its folder is no root, so the folder is not judged either.
        self.scratch_root = (self._scratch_root(root_text, f'{where}.agentScratch.root') if self.scratch_enabled
                             else self._expand(root_text))
        self.transcript_globs = tuple(self._expand(g) for g in scratch['transcripts'])
        if self.scratch_enabled:
            held = _transcript_overlap(self.scratch_root, self.transcript_globs)
            if held is not None:
                raise machine_file.MachineFileError(f'{where}.agentScratch.root: {root_text} overlaps the transcript '
                                                    f'folder {held}: agent logs are never deleted')
        self.keep_patterns = tuple(tuple(p.split('/')) for p in keep['patterns'])
        self.keep_outputs = tuple(tuple(p.split('/')) for p in keep['outputs'])
        self.keep_max_file, self.keep_max_session = keep['maxFileBytes'], keep['maxSessionBytes']
        archive = self._expand(keep['archive'])
        self.keep_archive = os.path.join(os.path.realpath(os.path.dirname(archive)), os.path.basename(archive))
        if _holds(self.keep_archive, self.home):
            raise machine_file.MachineFileError(f'{where}.agentScratch.keepFirst.archive: {keep["archive"]} is the '
                                                'home folder or holds it')

        docker = machine_file.fields(values['docker'], DOCKER_SPEC, f'{where}.docker')
        self.docker_enabled, self.docker_days = docker['enabled'], docker['days']

        worktrees = machine_file.fields(values['worktrees'], WORKTREES_SPEC, f'{where}.worktrees')
        self.merged_hours = worktrees['mergedHours']
        self.used_hours = worktrees['usedHours']
        self.repos = []
        for i, entry in enumerate(worktrees['repos']):
            at = f'{where}.worktrees.repos[{i}]'
            repo = machine_file.fields(entry, REPO_SPEC, at)
            if repo['mergedBranches'] and not repo['branches']:
                raise machine_file.MachineFileError(f'{at}.mergedBranches: needs branches: only a branch a pattern '
                                                    'names is ever deleted')
            root = self._root(repo['root'], f'{at}.root')
            clones = []
            for text in repo['clones']:
                if not repo['mergedBranches']:
                    raise machine_file.MachineFileError(f'{at}.clones: needs mergedBranches: only the merged branches '
                                                        'of these clones are ever deleted')
                clone = self._expand(text)
                if _holds(clone, self.home):
                    raise machine_file.MachineFileError(f'{at}.clones: {text} is the home folder or holds it')
                if os.path.dirname(clone) == root:
                    raise machine_file.MachineFileError(f'{at}.clones: {text} is directly in root, where every clone '
                                                        'is looked at already')
                if clone not in clones:
                    clones.append(clone)
            self.repos.append(Repo(root, repo['github'], REGENERABLE + tuple(repo['regenerable']),
                                   tuple(repo['branches']), repo['mergedBranches'], repo['pushedToDefault'],
                                   tuple(clones)))

        clones = machine_file.fields(values['clones'], CLONES_SPEC, f'{where}.clones')
        self.clone_used_hours, self.clone_finished_hours = clones['usedHours'], clones['finishedHours']
        self.clone_workspaces = tuple(dict.fromkeys(self._expand(g) for g in (*WORKSPACE_GLOBS, *clones['workspaces'])))
        self.clone_roots = []
        for i, entry in enumerate(clones['roots']):
            at = f'{where}.clones.roots[{i}]'
            croot = machine_file.fields(entry, CLONE_ROOT_SPEC, at)
            path = self._root(croot['root'], f'{at}.root')
            # One rule per folder: two would judge the same entries by different checks.
            others = [repo.root for repo in self.repos] + ([self.tmp_root] if self.tmp_patterns or self.tmp_tests else []) \
                + [other.root for other in self.clone_roots]
            clash = next((o for o in others if _holds(o, path) or _holds(path, o)), None)
            if clash is not None:
                raise machine_file.MachineFileError(f'{at}.root: {croot["root"]} is, holds or is inside {clash}, a '
                                                    'folder another rule (or another entry) deletes from')
            self.clone_roots.append(CloneRoot(path, REGENERABLE + tuple(croot['regenerable'])))

        backups = machine_file.fields(values['backups'], BACKUPS_SPEC, f'{where}.backups')
        self.backup_keep, self.backup_prefixes = backups['keep'], tuple(backups['prefixes'])
        self.backup_folder = self._root(backups['folder'], f'{where}.backups.folder') if backups['folder'] else ''
        if self.backup_folder:
            held = must_keep_match(self.must_keep, self.backup_folder)
            if held is not None:
                raise machine_file.MachineFileError(f'{where}.backups.folder: {backups["folder"]} is in or holds the '
                                                    f'must-keep path /{"/".join(held)}')
            for other in [repo.root for repo in self.repos] + ([self.tmp_root] if self.tmp_patterns or self.tmp_tests else []) \
                    + [c.root for c in self.clone_roots]:
                if _holds(other, self.backup_folder) or _holds(self.backup_folder, other):
                    raise machine_file.MachineFileError(f'{where}.backups.folder: {backups["folder"]} is, holds or is '
                                                        f'inside {other}, a folder another rule deletes from')

        self.work_roots = []
        for i, entry in enumerate(values['workFolders']):
            at = f'{where}.workFolders[{i}]'
            work = machine_file.fields(entry, WORK_FOLDER_SPEC, at)
            path = self._root(work['root'], f'{at}.root')
            others = self.roots() | ({self.scratch_root} if self.scratch_enabled else set())
            if os.path.realpath(path) != path or any(_holds(other, path) or _holds(path, other) for other in others):
                raise machine_file.MachineFileError(f'{at}.root: {path} uses a link or overlaps another rule')
            self.work_roots.append(WorkRoot(path, work['keep'], work['move'], tuple(work['regenerable']), work['approved']))

        checkpoints = machine_file.fields(values['checkpoints'], CHECKPOINTS_SPEC, f'{where}.checkpoints')
        self.checkpoint_days = checkpoints['days']
        self.checkpoint_superseded_days = checkpoints['supersededDays']
        self.checkpoint_workspaces = tuple(dict.fromkeys(
            self._expand(g) for g in (*WORKSPACE_GLOBS, *checkpoints['workspaces'])
        ))
        checkpoint_repos = []
        for text in checkpoints['repos']:
            repo = self._expand(text)
            if _holds(repo, self.home):
                raise machine_file.MachineFileError(f'{where}.checkpoints.repos: {text} is the home folder or holds it')
            if repo not in checkpoint_repos:
                checkpoint_repos.append(repo)
        self.checkpoint_repos = tuple(checkpoint_repos)

        daily = check_daily(values, where)
        self.daily_mode, self.old_timers, self.daily_keep_days = daily['mode'], tuple(daily['oldTimers']), daily['keepDays']
        self.low_free_gb, self.low_free_path = daily['lowFreeGB'], self._expand(daily['lowFreePath'])
        self.whole_run_window = daily['wholeRunWindow']
        out = self._expand(daily['outDir'])
        self.daily_dir = os.path.join(os.path.realpath(os.path.dirname(out)), os.path.basename(out))
        self.sources = tuple(_source(entry, f'{where}.daily.compare[{i}]') for i, entry in enumerate(daily['compare']))
        names = [source.name for source in self.sources]
        if len(set(names)) != len(names):
            raise machine_file.MachineFileError(f'{where}.daily.compare: two sources have the same name')
        held = must_keep_match(self.must_keep, self.daily_dir)
        if held is not None or any(fnmatch.fnmatchcase(part.lower(), glob) for part in self.daily_dir.split('/') for glob in MUST_KEEP_NAMES):
            raise machine_file.MachineFileError(f'{where}.daily.outDir: {daily["outDir"]} is in a must-keep path, '
                                                'and the cleaner trims its files')
        if _holds(self.daily_dir, self.home):
            raise machine_file.MachineFileError(f'{where}.daily.outDir: {daily["outDir"]} is the home folder or holds it')

        self.idle_folders = self._idle(values['idle'], f'{where}.idle')
        try:
            self.idle_folders += self._idle({'folders': list(IDLE_BUILT_IN)}, 'built-in idle', self.idle_folders)
        except machine_file.MachineFileError:   # it clashes with the machine file: left out (it may only keep more)
            pass
        self.idle_roots = frozenset(root for folder in self.idle_folders for root in folder.roots)

        # The archive is written only while the rule is on: then it may not be where the cleaner deletes or
        # compresses either.
        archive = (('agentScratch.keepFirst.archive', keep['archive'], self.keep_archive),) if self.scratch_enabled else ()
        self.cold_folders = self._cold(values['compressCold'], f'{where}.compressCold', values['logFile'], daily['outDir'],
                                       archive)
        self.dedupe_folders = self._dedupe(values['dedupe'], f'{where}.dedupe', values['logFile'], daily['outDir'],
                                           archive)

        for root in self.roots() | ({self.scratch_root} if self.scratch_enabled else set()):
            for key, text, own in (('logFile', values['logFile'], self.log_file),
                                   ('daily.outDir', daily['outDir'], self.daily_dir)) + archive:
                if _holds(root, own) or _holds(own, root):
                    raise machine_file.MachineFileError(f'{where}.{key}: {text} is inside {root}, a folder '
                                                        'the cleaner deletes from')

    def _idle(self, section, where, prior=()):
        """The folders of the idle rule, each pattern matched now. A folder it matches is never the home folder or
        above it, never in or holding a must-keep path or name, never another rule's folder or one holding it, and
        never in or holding another folder of this rule (the cleaner's own files and compress-cold and dedupe are
        kept apart from it with every rule's folders, below). `prior`: this rule's folders read before these."""
        values = machine_file.fields(section, IDLE_SPEC, where)
        others = set(self.roots()) | ({self.scratch_root} if self.scratch_enabled else set())
        folders, seen = [], sorted({root for folder in prior for root in folder.roots})
        for i, entry in enumerate(values['folders']):
            at = f'{where}.folders[{i}]'
            v = machine_file.fields(entry, IDLE_FOLDER_SPEC, at)
            if not v['names']:
                raise machine_file.MachineFileError(f'{at}.names: must name at least one pattern')
            roots = []
            for found in sorted(glob.glob(self._expand(v['root']))):
                place = os.path.normpath(found)
                if not os.path.isdir(place):
                    continue
                if _holds(place, self.home):
                    raise machine_file.MachineFileError(f'{at}.root: {v["root"]} matches {place}, the home folder or '
                                                        'a folder above it')
                for form in (place, os.path.realpath(place)):
                    held = must_keep_match(self.must_keep, form)
                    if held is not None:
                        raise machine_file.MachineFileError(f'{at}.root: {v["root"]} matches {place}, which is in or '
                                                            f'holds the must-keep path /{"/".join(held)}')
                    if any(matches(part.lower(), MUST_KEEP_NAMES) for part in form.split('/')):
                        raise machine_file.MachineFileError(f'{at}.root: {v["root"]} matches {place}, which is or is in '
                                                            f'a must-keep name ({", ".join(MUST_KEEP_NAMES)})')
                if any(_holds(work.root, os.path.realpath(place)) for work in self.work_roots):
                    raise machine_file.MachineFileError(f'{at}.root: {place} is inside a work folder root')
                for other in others:
                    if _holds(place, other):
                        raise machine_file.MachineFileError(f'{at}.root: {v["root"]} matches {place}, which is or holds '
                                                            f'{other}, a folder another rule deletes from')
                if self.scratch_enabled and _holds(self.scratch_root, place):
                    raise machine_file.MachineFileError(f'{at}.root: {v["root"]} matches {place}, which is in the '
                                                        'agent-scratch root (that rule judges agent sessions)')
                for other in seen:      # the same folder in two entries is fine: each takes its own names
                    if other != place and (_holds(place, other) or _holds(other, place)):
                        raise machine_file.MachineFileError(f'{at}.root: {v["root"]} matches {place}, which holds or is '
                                                            f'in {other}, another folder of this rule')
                roots.append(place)
            seen += [place for place in roots if place not in seen]
            folders.append(IdleFolder(v['root'], frozenset(roots), tuple(v['names']), tuple(v['holds']), v['depth'],
                                      v['days'], v['keepNewest']))
        return tuple(folders)

    def _cold(self, section, where, log_text, out_text, archive=()):
        """The folders of compress-cold. A folder may be inside a must-keep path (the rule keeps every file's
        content), but never one of them whole or a folder above one (`~/.codex` holds logins and settings; name
        `~/.codex/sessions`), never in or above COMPRESS_NEVER, the cleaner's own files or a folder another rule
        deletes from, and never in or above another of its folders."""
        values = machine_file.fields(section, COMPRESS_SPEC, where)
        self.keep_free = values['keepFreeGB'] * 1024 ** 3
        folders = []
        never = self._never()
        for i, entry in enumerate(values['folders']):
            at = f'{where}.folders[{i}]'
            folder = machine_file.fields(entry, FOLDER_SPEC, at)
            path, text = self._expand(folder['path']), folder['path']
            parts = tuple(path.split('/')[1:])
            if _holds(path, self.home):
                raise machine_file.MachineFileError(f'{at}.path: {text} is the home folder or holds it')
            real = os.path.realpath(path)
            if must_keep_match(never, path) is not None or must_keep_match(never, real) is not None:
                raise machine_file.MachineFileError(f'{at}.path: {text} is in, or holds, a folder this rule never '
                                                    f'takes ({", ".join(COMPRESS_NEVER)}, also where a link to one '
                                                    'leads: read as plain text)')
            if any(matches(part.lower(), COMPRESS_NEVER_NAMES) for form in (path, real) for part in form.split('/')):
                raise machine_file.MachineFileError(f'{at}.path: {text} is or is in a log archive '
                                                    f'({", ".join(COMPRESS_NEVER_NAMES)}): it stays as it is (#468)')
            held = [p for p in self.must_keep if must_keep_match((p,), path) is not None and len(parts) <= len(p)]
            if held:
                raise machine_file.MachineFileError(f'{at}.path: {text} is or holds the must-keep path /{"/".join(held[0])}: '
                                                    'name a folder inside it (its settings and logins stay as they are)')
            self._apart(path, text, at, log_text, out_text, archive)
            for other in folders:
                if _holds(path, other.path) or _holds(other.path, path):
                    raise machine_file.MachineFileError(f'{at}.path: {text} holds or is inside {other.path}, '
                                                        'another of its folders')
            folders.append(ColdFolder(path, folder['days'], folder['layered']))
        return tuple(folders)

    def _dedupe(self, section, where, log_text, out_text, archive=()):
        """The folders of dedupe. Never the home folder or above it, never in, holding or reached through a link
        to a must-keep path or name (the same guard as every rule: dedupe changes how files are stored), never in or
        above the cleaner's own files, a folder another rule deletes from or compresses in, or another of its own."""
        values = machine_file.fields(section, DEDUPE_SPEC, where)
        listed = values['writtenInPlace']
        self.dedupe_in_place = None if listed is None else tuple(v.lower() for v in listed)
        folders = []
        for i, entry in enumerate(values['folders']):
            at = f'{where}.folders[{i}]'
            folder = machine_file.fields(entry, FOLDER_SPEC, at)
            path, text = self._expand(folder['path']), folder['path']
            if _holds(path, self.home):
                raise machine_file.MachineFileError(f'{at}.path: {text} is the home folder or holds it')
            real = os.path.realpath(path)
            for form in (path, real):
                held = must_keep_match(self.must_keep, form)
                if held is not None:
                    raise machine_file.MachineFileError(f'{at}.path: {text} is in or holds the must-keep path '
                                                        f'/{"/".join(held)}')
                if any(matches(part.lower(), MUST_KEEP_NAMES) for part in form.split('/')):
                    raise machine_file.MachineFileError(f'{at}.path: {text} is or is in a must-keep name '
                                                        f'({", ".join(MUST_KEEP_NAMES)})')
            self._apart(path, text, at, log_text, out_text, archive)
            for other in self.cold_folders:
                if _holds(path, other.path) or _holds(other.path, path):
                    raise machine_file.MachineFileError(f'{at}.path: {text} holds or is inside {other.path}, a '
                                                        'folder of compressCold')
            for other in folders:
                if _holds(path, other.path) or _holds(other.path, path):
                    raise machine_file.MachineFileError(f'{at}.path: {text} holds or is inside {other.path}, '
                                                        'another of its folders')
            folders.append(ColdFolder(path, folder['days'], folder['layered']))
        return tuple(folders)

    def _apart(self, path, text, at, log_text, out_text, archive):
        """A folder of compress-cold or dedupe is never in or above the cleaner's own files (`archive`: the
        keep-first archive of agent-scratch while that rule is on) or a folder another rule deletes from."""
        for key, own_text, own in (('logFile', log_text, self.log_file), ('daily.outDir', out_text, self.daily_dir)) + archive:
            if _holds(path, own) or _holds(own, path):
                raise machine_file.MachineFileError(f'{at}.path: {text} holds or is inside {key} {own_text}')
        for root in self.roots() | ({self.scratch_root} if self.scratch_enabled else set()):
            if _holds(path, root) or _holds(root, path):
                raise machine_file.MachineFileError(f'{at}.path: {text} holds or is inside {root}, a folder '
                                                    'another rule deletes from')

    def _never(self):
        """COMPRESS_NEVER as must-keep patterns: each as written, with its literal folder resolved, and where each
        entry it matches now leads (`~/.claude` may be a link to a folder elsewhere: that folder is never taken
        either)."""
        forms = []
        for text in COMPRESS_NEVER:
            expanded = self._expand(text)
            parent, last = os.path.split(expanded)
            found = sorted(glob.glob(os.path.join(glob.escape(parent), last)))
            for form in [expanded, os.path.join(os.path.realpath(parent), last)] + [os.path.realpath(f) for f in found]:
                if tuple(form.split('/')[1:]) not in forms:
                    forms.append(tuple(form.split('/')[1:]))
        return forms

    def _expand(self, text):
        return os.path.normpath(os.path.join(self.home, text[2:]) if text.startswith('~/') else text)

    def _root(self, text, where):
        """A folder whose direct entries a rule may delete: never / or the home folder or a folder above it."""
        root = self._expand(text)
        if _holds(root, self.home):
            raise machine_file.MachineFileError(f'{where}: {text} is the home folder or holds it')
        return root

    def _scratch_root(self, text, where):
        """The agent-scratch root: one user's own folder of project folders. Never a shared temp folder itself
        (/tmp: every program's entries are directly in it), never / or home or above it, and, when it is there, a
        real folder (not a link) that this user owns."""
        root = self._root(text, where)
        runtime = (os.environ.get('XDG_RUNTIME_DIR') or '/run/user/{uid}',)
        shared = {os.path.normpath(t.replace('{uid}', str(os.getuid())))
                  for t in SHARED_TEMP + runtime + (tempfile.gettempdir(),) if t.startswith('/')}
        if root in shared or os.path.realpath(root) in shared:
            raise machine_file.MachineFileError(f'{where}: {text} is a shared temp folder; name the folder of one '
                                                'user in it (such as /tmp/claude-{uid})')
        try:
            st = os.lstat(root)
        except FileNotFoundError:
            return root
        except OSError as ex:
            raise machine_file.MachineFileError(f'{where}: {text}: {ex.strerror}') from None
        if not stat.S_ISDIR(st.st_mode):
            raise machine_file.MachineFileError(f'{where}: {text} is a link or not a folder')
        if st.st_uid != os.getuid():
            raise machine_file.MachineFileError(f'{where}: {text} is owned by uid {st.st_uid}, not by this user')
        return root

    def roots(self):
        """The folders whose direct entries may be deleted at all, besides the session folders of agent scratch
        (session_parent). Nothing else is ever a candidate."""
        roots = {repo.root for repo in self.repos} | {croot.root for croot in self.clone_roots}
        if self.tmp_patterns or self.tmp_tests:
            roots.add(self.tmp_root)
        if self.backup_folder:
            roots.add(self.backup_folder)
        roots.update(work.root for work in self.work_roots)
        return frozenset(roots | self.idle_roots)

    def session_parent(self, folder):
        """True when `folder` is a project folder directly in the agent-scratch root (the rule is on): its direct
        entries, the session folders, may go. The root itself is not one: a project folder never goes."""
        return self.scratch_enabled and folder != self.scratch_root and os.path.dirname(folder) == self.scratch_root


def matches(name, globs):
    return any(fnmatch.fnmatchcase(name, glob) for glob in globs)


def load():
    """The config, or MachineFileError naming the file and what is wrong."""
    path = MACHINE_FILE or machine_file.default_path()
    return Config(machine_file.read_section(KIT, path, MACHINE_OWNER), f'{path}: {KIT}')
