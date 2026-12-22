"""T3's own count of running agents (`server.agentSlots`, the machine line `wait_list` shows), for programs on the
same machine. The one reader: fork-kit/agent-guards' and fork-kit/heavy's `agent-slots` hooks both call `read`, so
they cannot disagree (#849).

The server writes `agent-slots.json` beside the home's `server-runtime.json` at start and every 20 s
(apps/server/src/fork/agentSlotsCountFile.ts): {"version": 1, "pid", "writtenAt", "slots": {"used", "max"}}.
`slots` is null while slots are off or the count cannot be read; `max` is null with no machine limit.

Which T3: the runtime file a hook's setting names, else this machine's own T3 home (`$T3CODE_HOME`, which T3 gives
the agents it starts, else ~/.t3, the server's default), so no machine file has to name it (#849 S3, #2376: no
per-machine paths). With no setting and no server-runtime.json there, T3 is not on this machine: `read_named` says
nothing and the hooks count processes.

The count is used only for the pid in server-runtime.json and while under 90 s old. A link or a pipe is never
read, and nothing is read past 64 KiB. Standard library only; it never raises.
Tests: fork-kit/agent-guards/tests/agent-slots.test.py, fork-kit/heavy/tests/facts.test.py (AgentSlots).
"""
import datetime, json, os, stat

COUNT_FILE = 'agent-slots.json'     # beside server-runtime.json (agentSlotsCountFile.ts AGENT_SLOTS_COUNT_FILE)
STALE_SECONDS = 90                  # the server writes it every 20 s
MAX_BYTES = 65536


def _read_json(path):
    """A small plain file's JSON: no link, no waiting on a pipe; raises OSError or ValueError."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('not a plain file')
        data = os.read(fd, MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_BYTES:
        raise ValueError('too big')
    return json.loads(data)


def _count(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def default_runtime(env=None):
    """This machine's T3 home's userdata/server-runtime.json: $T3CODE_HOME, else ~/.t3 (the server's default)."""
    env = os.environ if env is None else env
    home = env.get('T3CODE_HOME') or os.path.join(os.path.expanduser('~'), '.t3')
    return os.path.join(home, 'userdata', 'server-runtime.json')


def read_named(named, now=None, env=None):
    """`read` of the runtime file `named` names, else of this machine's T3 home (`default_runtime`). None: nothing
    named and no server-runtime.json there (no T3 on this machine, nothing to say). Never raises."""
    if named:
        return read(named, now)
    try:
        runtime = default_runtime(env)
        if not os.path.lexists(runtime):
            return None
    except Exception:   # noqa: BLE001 - no home to resolve: no T3 here
        return None
    return read(runtime, now)


def read(runtime, now=None):
    """T3's slot gate's count as {'used', 'max'} (max None: no machine limit), or why it is not read (a str).
    runtime: the home's userdata/server-runtime.json. now: an aware datetime (default: now)."""
    try:
        return _read(runtime, now)
    except Exception as e:   # noqa: BLE001 - a reader that cannot read is a reason, never a traceback
        return f'cannot read T3\'s slot count ({type(e).__name__})'


def _read(runtime, now):
    try:
        pid = _read_json(runtime).get('pid')
    except FileNotFoundError:
        return 'T3 is not running (no server-runtime.json)'
    except (OSError, ValueError, AttributeError):
        return f'cannot read {runtime}'
    path = os.path.join(os.path.dirname(runtime), COUNT_FILE)
    try:
        data = _read_json(path)
    except FileNotFoundError:
        return f'T3 wrote no {COUNT_FILE} (a build without it?)'
    except (OSError, ValueError):
        return f'cannot read {path}'
    if not isinstance(data, dict) or data.get('version') != 1:
        return f'{COUNT_FILE} is not a version this hook reads'
    if not _count(pid) or data.get('pid') != pid:
        return f'{COUNT_FILE} is from another T3 process'
    try:
        written = datetime.datetime.fromisoformat(str(data.get('writtenAt')).replace('Z', '+00:00'))
        age = ((now or datetime.datetime.now(datetime.timezone.utc)) - written).total_seconds()
    except (TypeError, ValueError):
        return f'{COUNT_FILE} has no time it was written'
    if not -30 <= age <= STALE_SECONDS:
        return f'{COUNT_FILE} is stale ({round(age)} s old)'
    slots = data.get('slots')
    if slots is None:
        return 'T3\'s agent slots are off, or it could not count them'
    if not isinstance(slots, dict) or not _count(slots.get('used')) \
            or not (slots.get('max') is None or (_count(slots['max']) and slots['max'] > 0)):
        return f'{COUNT_FILE} holds no count this hook reads'
    return {'used': slots['used'], 'max': slots['max']}
