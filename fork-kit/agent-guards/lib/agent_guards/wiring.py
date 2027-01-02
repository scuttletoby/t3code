"""agent_guards.wiring: the settings entries of the kit's hooks.

Each hook is one command in Claude Code's settings, at the installed path (/usr/local/bin/<hook>). The command
first checks that the hook file is there, so a missing hook fails the way its kind must, and says so on stderr:

  actions-disable-guard  fails CLOSED: exit 2 (every Bash and Monitor command is refused until the hook is back),
                         also when the hook process itself fails (`|| exit 2`) and when the file is empty (an
                         empty Python file would answer nothing, which lets the call run). It answers itself within half of
                         its timeout; should Claude Code still cut it off there, the entry's
                         "onFailure": "block" refuses the call (without it a timed-out hook lets the call run).
  leak-guard             fails CLOSED the same way: a personal detail posted to a public repo cannot be taken
                         back (an edit keeps its history).
  usage-guard            fails CLOSED the same way: child agent starts (native Agent/Task and T3 MCP start tools) are
                         refused if the hook is missing or crashes. Users without ~/.config/usage-guard/config.json
                         pass silently (the hook is inactive until configured).
  overseer-guard         runs only in a session T3 marked an overseer (GATES: every other session exits at once);
                         there it fails OPEN like the hooks below: it limits an overseer's turn, it is not a
                         security guard, and refusing every call (replies and delegate_task too) because python3 is
                         gone, the guard crashed or it timed out would stop the overseer altogether.
  capacity-pipe-guard,   fail OPEN: exit 1, which Claude Code shows as a hook error and then runs the call. These
  memory-index-guard,    guard mistakes, not attacks; refusing every call because a helper is gone would stop all
  bg-guard, agent-slots, work on the machine.
  facts-hook, poll-loop-guard,
  read-size-guard,
  batch-nudge, rule-guard,
  budgeted-files-guard, review-guard,
  issues-named-guard

actions-disable-guard, capacity-pipe-guard, leak-guard, memory-index-guard and rule-guard run on every Bash call, so their entries start
the hook through agent-guards-fast (FAST) when that file is there: it passes what the hook surely passes and runs the
hook file on the same event for everything else, from bytecode the installer wrote (agent_guards.fast). Without it
the entry runs the hook file as before. Python starts with -S (no site: the hooks use the standard library only).

The same entries go in the managed settings drop-in the installer writes (--settings, with the machine's
"harnessEnv" as its "env": config.harness_env) or, by hand, in any settings
file (`agent-guards hooks`). Monitor runs shell text like Bash, so every hook that reads a command reads it for
Monitor too, except poll-loop-guard: an until-condition in a Monitor is the right way to wait for a file, so it
is wired for Bash only. Claude Code still runs the Bash entries for a Monitor call, with tool_name "Bash", so
poll-loop-guard tells a Monitor apart by its tool_use_id in the transcript and lets its local waits through.
leak-guard has a second entry for the fork's own MCP tools that post to GitHub (leak.POST_TOOLS_MATCHER), and rule-guard
one for the tool that makes an issue (issuedup.TOOL_MATCHER, #1769) and one for the tools that start or schedule a child
(loadGate, #2387). issues-named-guard has one for the tool that makes an issue too, and one at Stop (#3435).
"""
import json

from agent_guards.issuedup import TOOL_MATCHER as CREATE_ISSUE_MATCHER
from agent_guards.leak import POST_TOOLS_MATCHER

BIN = '/usr/local/bin'
# the tools that start a child agent or a review (review-guard)
REVIEW_START_MATCHER = r'^(Agent|Task|Skill|mcp__.+__(delegate_task|lens_start|t3_thread_launch|create_threads))$'
# the tools that start a child agent (usage-guard: native Agent/Task + T3 MCP start tools)
USAGE_GUARD_MATCHER = r'^(Agent|Task|mcp__.+__(delegate_task|t3_thread_launch|create_threads))$'
# the tools whose brief starts a child now or on a schedule (rule-guard loadGate, #2387)
LOAD_GATE_MATCHER = r'^(Agent|Task|mcp__.+__(delegate_task|t3_thread_launch|create_threads|schedule_task))$'
# T3's tools that write a pull request body (issues-named-guard, #2484)
PR_BODY_MATCHER = r'^mcp__.+__pull_request_(create|update)$'
DROP_IN_NAME = 'agent-guards.json'
MANAGED_DIR = '/etc/claude-code'                  # Claude Code's managed settings folder on Linux
DROP_IN = f'{MANAGED_DIR}/managed-settings.d/{DROP_IN_NAME}'

HOOKS = ('actions-disable-guard', 'capacity-pipe-guard', 'memory-index-guard', 'bg-guard', 'agent-slots',
         'facts-hook', 'poll-loop-guard', 'read-size-guard', 'batch-nudge',
         'leak-guard', 'rule-guard', 'overseer-guard', 'budgeted-files-guard', 'review-guard', 'usage-guard',
         'issues-named-guard')
CLOSED = {'actions-disable-guard', 'leak-guard', 'usage-guard'}   # a missing or failed hook refuses
# a gated hook runs only in a session whose environment carries its marker (overseer-guard: T3's server sets it)
GATES = {'overseer-guard': ('T3CODE_THREAD_ROLE', 'overseer')}
# set by fork-kit/provider-hooks when Codex or Antigravity runs a hook: a gated hook then runs and looks up the role
# itself (overseer-guard: T3's overseer-threads.json), since those CLIs carry no per-thread marker on their process
PROVIDER_ENV = 'PROVIDER_HOOKS'
FAST = 'agent-guards-fast'                       # the fast path (bin/agent-guards-fast), linked beside the hooks
FAST_HOOKS = ('actions-disable-guard', 'capacity-pipe-guard', 'leak-guard', 'memory-index-guard',
              'rule-guard')   # run on every Bash call
WHAT_IS_LOST = {
    'actions-disable-guard': 'every Bash and Monitor command is refused until it is back',
    'capacity-pipe-guard': 'hook skipped, commands are NOT checked',
    'memory-index-guard': 'hook skipped, the memory index is NOT checked',
    'bg-guard': 'hook skipped, background commands are NOT checked',
    'agent-slots': 'hook skipped, agent slots are NOT counted',
    'facts-hook': 'hook skipped, the state tables are NOT shown',
    'poll-loop-guard': 'hook skipped, wait loops and self-kills are NOT checked',
    'read-size-guard': 'hook skipped, Read sizes are NOT checked',
    'batch-nudge': 'hook skipped, no batching hint',
    'leak-guard': 'every Bash and Monitor command and GitHub post tool call is refused until it is back',
    'rule-guard': 'hook skipped, the written-rule patterns are NOT checked',
    'overseer-guard': 'hook skipped, an overseer\'s turn is NOT limited',
    'budgeted-files-guard': 'hook skipped, the budgeted files are NOT checked',
    'review-guard': 'hook skipped, daytime review starts are NOT refused',
    'usage-guard': 'every child agent start is refused until it is back',
    'issues-named-guard': 'hook skipped, pull request bodies are checked only by CI, pictures of visual questions NOT',
}
# No hook's work is cut off because a machine is slow (#1891). Claude Code needs a number, so it is one that no working
# hook reaches: CLOSED_SECONDS for the hooks that refuse when they are cut off, OPEN_SECONDS for the ones that are
# skipped then. The hooks themselves answer in well under a second and ask the network only with a short limit each.
CLOSED_SECONDS, OPEN_SECONDS = 600, 60
# The entry tells a closed hook its own timeout, so the hook's budget fits the entry it runs under: a session started
# before an install keeps its old, shorter entry without this variable, and the hook then keeps its old budget.
SECONDS_ENV = 'AGENT_GUARDS_HOOK_SECONDS'
# (event, matcher or None, [hook]): one settings entry each, in this order
ENTRIES = (
    ('PreToolUse', 'Write|Edit|MultiEdit|Bash|Monitor', ['memory-index-guard']),   # Bash: rule notes (#2385)
    ('PreToolUse', 'Write|Edit|MultiEdit|Bash|Monitor', ['budgeted-files-guard']),
    ('PreToolUse', 'Bash|Monitor', ['actions-disable-guard']),
    ('PreToolUse', 'Bash|Monitor', ['capacity-pipe-guard']),
    ('PreToolUse', 'Bash', ['poll-loop-guard']),
    ('PreToolUse', 'Read', ['read-size-guard']),
    ('PreToolUse', 'Bash|Monitor', ['leak-guard']),   # a big push is read whole (leak-guard BUDGET)
    ('PreToolUse', POST_TOOLS_MATCHER, ['leak-guard']),   # the fork's GitHub post tools (MCP)
    ('PreToolUse', 'Bash|Monitor|Read|Grep', ['rule-guard']),   # Read, Grep: secretRead (#870)
    ('PreToolUse', CREATE_ISSUE_MATCHER, ['rule-guard']),   # issueDuplicates (#1769)
    ('PreToolUse', LOAD_GATE_MATCHER, ['rule-guard']),    # loadGate: the briefs of child starts (#2387)
    ('PreToolUse', 'Bash|Monitor', ['issues-named-guard']),   # `gh pr create|edit` with a body (#2484)
    ('PreToolUse', PR_BODY_MATCHER, ['issues-named-guard']),
    ('PreToolUse', CREATE_ISSUE_MATCHER, ['issues-named-guard']),   # a visual question has its picture (#3435)
    ('PreToolUse', REVIEW_START_MATCHER, ['review-guard']),   # daytime review starts (owner 12-19)
    ('PreToolUse', USAGE_GUARD_MATCHER, ['usage-guard']),     # usage limits + reserve mode (Agent|Task + T3 MCP)
    ('PreToolUse', None, ['overseer-guard']),
    ('PostToolUse', 'Write|Edit|MultiEdit|Bash|Monitor', ['memory-index-guard']),
    ('PostToolUse', 'Read|Grep|Glob|LS|NotebookRead|Bash', ['batch-nudge']),
    ('PostToolUse', 'Write|Edit|MultiEdit|Bash|Monitor', ['budgeted-files-guard']),
    ('PostToolUse', None, ['overseer-guard']),
    ('PostToolUseFailure', None, ['overseer-guard']),
    ('PostToolUseFailure', 'Write|Edit|MultiEdit|Bash|Monitor', ['budgeted-files-guard']),
    ('PermissionDenied', 'Write|Edit|MultiEdit|Bash|Monitor', ['budgeted-files-guard']),
    ('PostToolBatch', None, ['budgeted-files-guard']),
    ('UserPromptSubmit', None, ['agent-slots', 'overseer-guard']),
    ('Stop', None, ['agent-slots', 'bg-guard', 'overseer-guard']),
    ('Stop', None, ['budgeted-files-guard']),
    ('Stop', None, ['issues-named-guard']),   # a reply that links a visual question shows its picture (#3435)
    ('SessionEnd', None, ['budgeted-files-guard']),
    ('SessionStart', None, ['facts-hook', 'budgeted-files-guard']),
    ('SessionStart', None, ['overseer-guard']),   # its own entry: provider-hooks carries it (Antigravity's role note)
    ('PreCompact', None, ['facts-hook']),
)


def seconds(hook):
    return CLOSED_SECONDS if hook in CLOSED else OPEN_SECONDS


def command(hook, bin_dir=BIN, python='/usr/bin/python3'):
    """The shell command of one hook's settings entry."""
    path = f'{bin_dir}/{hook}'
    gate = GATES.get(hook)
    # a gated hook: nothing to do (exit 0, no Python) unless the session carries its marker
    # (or when provider-hooks runs it for Codex or Antigravity: the hook then finds the role itself)
    only = f'[ "${gate[0]}" = {gate[1]} ] || [ -n "${PROVIDER_ENV}" ] || exit 0; ' if gate else ''
    # f: the fast path when it is there and not empty (an older install, a missing or empty file: the hook as before)
    fast, run = ((f'f={bin_dir}/{FAST}; [ -r "$f" ] && [ -s "$f" ] || f=; ', f'{python} -IBS ${{f:+"$f"}} "$g"')
                 if hook in FAST_HOOKS else ('', f'{python} -IB "$g"'))
    if hook in CLOSED:
        run = f'{SECONDS_ENV}={CLOSED_SECONDS} {run}'
        # exit 2 is the guard's own refusal (its message says why); any other non-zero code is a failure, refused too
        return (f'g={path}; {only}[ -r "$g" ] && [ -s "$g" ] || {{ echo "{hook}: $g is missing or empty: {WHAT_IS_LOST[hook]}" >&2; exit 2; }}; '
                f'{fast}{run} || {{ c=$?; [ "$c" = 2 ] || echo "{hook}: the guard failed (exit $c): the command is refused" >&2; '
                'exit 2; }')
    return (f'g={path}; {only}[ -r "$g" ] || {{ echo "{hook}: $g is missing: {WHAT_IS_LOST[hook]}" >&2; exit 1; }}; '
            f'{fast}exec {run}')


def hooks(bin_dir=BIN, python='/usr/bin/python3'):
    """The "hooks" object of a settings file with every hook of the kit."""
    out = {}
    for event, matcher, items in ENTRIES:
        entry = {'matcher': matcher} if matcher else {}
        entry['hooks'] = [dict({'type': 'command', 'command': command(h, bin_dir, python), 'timeout': seconds(h)},
                               **({'onFailure': 'block'} if h in CLOSED else {})) for h in items]
        out.setdefault(event, []).append(entry)
    return out


def drop_in_text(bin_dir=BIN, env=None):
    """The drop-in: the hooks, and the "env" (config.harness_env) when it has a variable."""
    return json.dumps(dict({'hooks': hooks(bin_dir)}, **({'env': dict(env)} if env else {})), indent=2) + '\n'


def other_env(drop_in):
    """[(path, [names])]: the env variables managed-settings.json and the other managed-settings.d/*.json files set
    (the folders of `drop_in`, a real path). Claude Code merges those with the drop-in key by key, the later file
    winning, so the kit leaves such a variable to them. A file that cannot be read or parsed is skipped."""
    import glob, os
    folder = os.path.dirname(drop_in)
    out = []
    for f in [os.path.join(os.path.dirname(folder), 'managed-settings.json')] + \
            sorted(glob.glob(os.path.join(folder, '*.json'))):
        if os.path.abspath(f) == os.path.abspath(drop_in):
            continue
        try:
            with open(f, encoding='utf-8') as fh:
                env = json.load(fh).get('env')
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(env, dict) and env:
            out.append((f, sorted(env)))
    return out


def env_for(env, drop_in):
    """(the drop-in's env: `env` less what other managed files set, [(path, [names left to it])])."""
    env, left = dict(env), []
    for f, names in other_env(drop_in):
        taken = [n for n in names if n in env]
        if taken:
            left.append((f, taken))
            for n in taken:
                del env[n]
    return env, left


def env_ok(env):
    """An "env" this kit may write: an object of variable names to text."""
    import re
    return isinstance(env, dict) and all(isinstance(k, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k)
                                         and isinstance(v, str) for k, v in env.items())


def commands_in(settings):
    """[(event, matcher, command)] of every command hook in a settings object."""
    out = []
    for event, entries in ((settings or {}).get('hooks') or {}).items():
        for e in entries if isinstance(entries, list) else []:
            for h in (e.get('hooks') or []) if isinstance(e, dict) else []:
                if isinstance(h, dict) and isinstance(h.get('command'), str):
                    out.append((event, e.get('matcher'), h['command']))
    return out


def matches(matcher, tool):
    """Whether a settings entry's matcher takes this tool, as Claude Code reads it: none, "" or "*" take every tool;
    letters, digits, _ and | only are an exact list; anything else is a regular expression."""
    import re
    if tool is None or matcher in (None, '', '*'):
        return True
    if re.fullmatch(r'[A-Za-z0-9_|]+', matcher):
        return tool in matcher.split('|')
    try:
        return re.search(matcher, tool) is not None
    except re.error:
        return False


def find(settings, hook, event, tool=None):
    """The command of `hook` for `event` in a settings object (the first one naming it, in an entry whose matcher
    takes `tool` when one is given), or None. A name is found as a whole word of a path (`/x/bg-guard`,
    `bg-guard;`), not inside another name."""
    import re
    pat = re.compile(r'(^|[/\s="\'])' + re.escape(hook) + r'($|[\s;"\'])')
    for ev, matcher, cmd in commands_in(settings):
        if ev == event and pat.search(cmd) and matches(matcher, tool):
            return cmd
    return None


def ours(settings):
    """True for a settings object this kit wrote: "hooks", every command one of the kit's hooks, and maybe an "env"
    of text values (a drop-in of an earlier release has no "env")."""
    if not isinstance(settings, dict) or 'hooks' not in settings or set(settings) - {'hooks', 'env'} \
            or ('env' in settings and not env_ok(settings['env'])):
        return False
    import re
    cmds = commands_in(settings)
    kit = re.compile(r'^g=' + re.escape(BIN) + r'/(' + '|'.join(re.escape(h) for h in HOOKS) + r'); ')
    return bool(cmds) and all(kit.match(c) for _e, _m, c in cmds)
