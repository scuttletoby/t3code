"""agent_guards.jobrules: the job rules of ruleGuard (testJobs, typecheckJobs, renderJobs) and the machine they are for
(#3444). Such a rule sends a command to `heavy --kind ..`, so it only makes sense where `heavy` runs jobs. A `heavy` on
PATH does not say that: a Mac's per-user install answers `heavy facts` and capacity only. So heavy itself is asked.

Also here: the job rules a machine file leaves out (self-check), and the keys one machine file has and another lacks
(`agent-guards compare`). Nothing here writes anything.
"""
import json, os, re, shutil, subprocess, sys

from . import config

JOBS = ('testJobs', 'typecheckJobs', 'renderJobs')
EXAMPLE = os.path.join(os.path.dirname(config.machine_file.__file__), 'machine.example.json')
SYSTEMD = '/run/systemd/system'   # there while systemd runs the machine (sd_booted)
ASK_SECONDS = 15


def runs_jobs(heavy=None, for_agents=False):
    """(True, '') when `heavy` (a path, '' for none; None: looked up) runs jobs for this user, (False, why) when it does
    not, (None, why) when it cannot be asked and nothing about the machine says no: a heavy from before `heavy
    reservation`, or root asking for the agents' user (for_agents: self-check and the installer; heavy's jobs belong to
    a user). That question fails wherever a job would be refused: no systemd user manager, no slice, no cgroup. No
    answer in ASK_SECONDS is a no: a job would not start either."""
    if heavy is None:
        heavy = shutil.which('heavy', path=os.environ.get('PATH', os.defpath) + os.pathsep + '/usr/local/bin')
    if not heavy:
        return False, 'there is no `heavy` on PATH'
    why = 'asked as root'
    if not (for_agents and hasattr(os, 'geteuid') and os.geteuid() == 0):
        try:
            r = subprocess.run([heavy, 'reservation', '--json'], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=ASK_SECONDS)
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            return False, f'`heavy reservation` gave no answer: {type(e).__name__}'
        try:
            if r.returncode == 0 and isinstance(json.loads(r.stdout)['inHeavy'], bool):
                return True, ''
        except (ValueError, KeyError, TypeError):
            pass
        if r.returncode != 127:
            said = (r.stderr.strip().splitlines() or ['no reason given'])[-1]
            said = said.removeprefix('heavy: ').removeprefix('reservation: ')[:200]
            return False, f'`heavy reservation` says: {said}'
        why = 'this `heavy` is older than `heavy reservation`'
    if not sys.platform.startswith('linux') or not os.path.isdir(SYSTEMD):
        return False, 'heavy jobs need Linux with systemd'
    return None, why


def refusal(rules, answer):
    """The one sentence that refuses job rules that are on where heavy runs no jobs, or None."""
    if not rules or answer[0] is not False:
        return None
    return (f'{", ".join("ruleGuard." + r for r in rules)} cannot be on here, because `heavy` runs no jobs on this '
            f'machine ({answer[1]}): set it to false in the machine file')


def turned_on(settings):
    return [r for r in JOBS if settings.get(r)]


def undecided(part):
    """The job rules that are on in the kit's example and not in `part`, a machine file's own ruleGuard (None: it has
    none). true and false are both a decision. Raises OSError or ValueError when the example cannot be read."""
    with open(EXAMPLE, encoding='utf-8') as f:
        example = json.load(f)['agent-guards']['ruleGuard']
    part = part if isinstance(part, dict) else {}
    return [r for r in JOBS if example.get(r) and r not in part]


def self_check():
    """([problems], [notes]) of the job rules of this machine's file."""
    section, problem = config._section()
    if problem:      # named by the self-check already; what the file decided is not known
        return [], []
    section = section or {}
    rules = turned_on(config.load('ruleGuard')[0])
    try:
        left_out = undecided(section.get('ruleGuard'))
    except (OSError, ValueError, KeyError) as e:
        return [f'the kit\'s example machine file {EXAMPLE} cannot be read ({type(e).__name__}): install again'], []
    if not rules and not left_out:
        return [], []
    answer = runs_jobs(for_agents=True)
    if answer[0] is False:
        refused = refusal(rules, answer)
        return [refused] if refused else [], [f'job rules: off, `heavy` runs no jobs here ({answer[1]})']
    notes = [] if answer[0] else [f'job rules: cannot tell whether `heavy` runs jobs here ({answer[1]}); run the '
                                  'self-check as the agents\' user']
    return [f'ruleGuard.{r} is not in the machine file, so that rule is off and nobody decided it: set it to true or '
            'false (true: agents run such a command only as a heavy job)' for r in left_out], notes


# A host fact: a number, a path, a URL or an address. Anything else counts as a rule, so a doubtful key is shown as one.
FACT = re.compile(r'(file:)?(~?/|[A-Za-z]:[\\/])|[a-z][a-z0-9+.-]*://|\d+(\.\d+){3}(/\d+)?(:\d+)?\Z|[0-9a-f]*:[0-9a-f:]*:')


def host_fact(value):
    if isinstance(value, list):
        return bool(value) and all(map(host_fact, value))
    if isinstance(value, dict):
        return bool(value) and all(map(host_fact, value.values()))
    return (isinstance(value, (int, float)) and not isinstance(value, bool)) or (
        isinstance(value, str) and bool(FACT.match(value)))


def lacks(have, other, where=''):
    """[(key, whether it is a host fact)] of every key in `have` that `other` does not have; lists are one value."""
    out = []
    for key, value in have.items():
        name = f'{where}{key}'
        if isinstance(value, dict) and value and (key not in other or isinstance(other[key], dict)):
            out += lacks(value, other.get(key, {}), name + '.')
        elif key not in other:
            out.append((name, host_fact(value)))
    return out


def compare(path, say=print):
    """Say which rules this machine's file and the one at `path` do not share, host facts apart. 1: this machine lacks
    a rule the other has; 2: a file cannot be read. Names only, no values: a value can be private."""
    mf = config.machine_file
    try:
        mine = mf.read_file(config.MACHINE_PATH, config.OWNER_UID, optional=True)
        with open(path, encoding='utf-8') as f:
            theirs = json.load(f, object_pairs_hook=mf._no_duplicates)
        if not isinstance(theirs, dict):
            raise ValueError('not a JSON object')
    except (mf.MachineFileError, OSError, ValueError, RecursionError) as e:
        say(f'cannot compare with {path}: {e}')
        return 2
    if mine.data is None:
        say(f'{mine.path} is not there: everything in {path} is missing here')
    here, there = lacks(theirs, mine.data or {}), lacks(mine.data or {}, theirs)
    for title, rows, fact in (('Rules missing here', here, False), (f'Rules missing in {path}', there, False),
                              ('Host facts missing here', here, True), (f'Host facts missing in {path}', there, True)):
        say(f'{title}:')
        for name in [n for n, f in rows if f == fact] or ['none']:
            say(f'  {name}')
    return 1 if any(not f for _n, f in here) else 0
