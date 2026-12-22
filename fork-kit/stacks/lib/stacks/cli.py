"""stacks.cli: the `stacks` command (fork-kit/stacks/README.md). Host facts come from the machine file's "stacks"
section; the stack's name, compose file and port offsets come from the caller.

Exit codes: 0 done, 2 refused or failed (the reason on stderr), 75 the stack is busy (held by another command).
`busy` answers by free/v1 (fork-kit/common/FREE.md): 0 free, 75 busy, also when it cannot tell (never free then).
"""
import argparse, json, os, re, secrets, sys

_kit = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
_common = os.path.join(_kit, 'common')
sys.path.insert(0, _common if os.path.isfile(os.path.join(_common, 'machine_file.py'))
                else os.path.join(os.path.dirname(_kit), 'common'))
import machine_file  # noqa: E402

from stacks.core import Stacks, now  # noqa: E402
from stacks.docker import StackBusy, StackError, run_child  # noqa: E402

KIT = 'stacks'
MACHINE_PATH = None   # tests only; shipped commands read the fixed path
OWNER_UID = 0         # tests only
TOKEN_ENV, NAME_ENV = 'STACKS_HOLD_TOKEN', 'STACKS_HOLD_NAME'
EX_BUSY = 75


def _abs(v):
    return None if os.path.isabs(v) and '..' not in v.split('/') else 'must be an absolute path without ..'


def _prefix(v):
    return None if re.match(r'^[a-z0-9][a-z0-9_-]{0,31}$', v) else 'must be 1-32 of a-z, 0-9, _ and -'


def _range(lo, hi):
    return lambda v: None if lo <= v <= hi else f'must be {lo} to {hi}'


def host_facts(section, where='stacks'):
    s = machine_file.fields(section, {
        'stateRoot': (str, machine_file.REQUIRED, _abs),
        'prefix': (str, 'stack-', _prefix),
        'portBase': (int, machine_file.REQUIRED, _range(1024, 65535)),
        'block': (int, machine_file.REQUIRED, _range(1, 1000)),
        'maxStacks': (int, machine_file.REQUIRED, _range(1, 1000)),
    }, where)
    if s['portBase'] + s['block'] * s['maxStacks'] - 1 > 65535:
        raise machine_file.MachineFileError(f'{where}: portBase + block * maxStacks goes past port 65535')
    return s


def from_machine_file(optional=False, **kw):
    """Stacks on this host's facts (the machine file's "stacks" section); kw goes to Stacks (docker, free, ...).
    optional: None when the machine file or its "stacks" section is not there (this host runs no stacks)."""
    section = machine_file.read_section(KIT, MACHINE_PATH, OWNER_UID, optional=optional)
    if section is None:
        return None
    s = host_facts(section)
    return Stacks(s['stateRoot'], s['prefix'], s['portBase'], s['block'], s['maxStacks'], **kw)


def _under(st, name, owner):
    """The parent's hold when this command runs under `stacks hold <name> -- ...`, else a hold of its own."""
    token = os.environ.get(TOKEN_ENV)
    if token and os.environ.get(NAME_ENV) == name:
        return st.join(name, token)
    return st.hold(name, owner)


def _offsets(pairs):
    out = {}
    for p in pairs:
        key, _, off = p.partition('=')
        if not key or not off.isdigit() or key in out:
            raise StackError(f'--port {p!r}: give KEY=OFFSET once per key, OFFSET a whole number')
        out[key] = int(off)
    if not out:
        raise StackError('acquire needs at least one --port KEY=OFFSET')
    return out


def _print_list(rows):
    for r in rows:
        lease = r['lease'] or {}
        ports = ' '.join(f'{k}={v}' for k, v in sorted((lease.get('ports') or {}).items()))
        state = f'held by {(r["heldBy"] or {}).get("owner") or "?"}' if r['busy'] else \
            f'stale: {r["stale"]}' if r['stale'] else 'running'
        print(f'{r["name"]}\t{r["project"]}\tslot {lease.get("slot", "-")}\t{ports or "-"}\t{state}')


def _busy(st, as_json):
    """free/v1: busy while a stack is held or runs (Stacks.in_use). Anything it cannot read is busy, "cannot tell"."""
    try:
        st = st or from_machine_file(optional=True)
        rows = st.in_use() if st else []
        reason = '; '.join(f'stack {n} {why}' for n, why in rows[:3]) + (f'; {len(rows) - 3} more' if rows[3:] else '')
    except (StackError, machine_file.MachineFileError, OSError) as e:
        reason = f'cannot tell: {e}'
    reason = ' '.join(reason.split())[:300]
    answer = {'v': 1, 'free': not reason, 'at': now(), **({'reason': reason} if reason else {})}
    print(json.dumps(answer) if as_json else reason or 'free')
    return EX_BUSY if reason else 0


def main(argv, stacks=None):
    ap = argparse.ArgumentParser(prog='stacks', description='Named compose stacks, port leases and holds.')
    sub = ap.add_subparsers(dest='verb', required=True)
    p = sub.add_parser('list', help='every stack and orphan, with busy and stale marks')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('get', help="a stack's lease (JSON), or nothing when it has none")
    p.add_argument('name')
    p = sub.add_parser('acquire', help='the lease of a stack: the same one again, or a free port block (JSON)')
    p.add_argument('name')
    p.add_argument('--port', action='append', default=[], metavar='KEY=OFFSET')
    p.add_argument('--owner')
    for verb, what in (('teardown', 'containers, volumes and networks of a stack gone; the lease stays'),
                       ('release', 'teardown, then the lease gone')):
        p = sub.add_parser(verb, help=what)
        p.add_argument('name')
        p.add_argument('--stop-seconds', type=int, default=180)
        p.add_argument('--owner')
    p = sub.add_parser('busy', help='is a stack held or running here? exit 0 no, 75 yes (a free/v1 object with --json)')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('hold', help='run a command holding the stack; stacks commands it runs act under the hold')
    p.add_argument('name')
    p.add_argument('--owner')
    cmd = argv[argv.index('--') + 1:] if '--' in argv else []
    a = ap.parse_args(argv[:argv.index('--')] if '--' in argv else argv)
    if a.verb == 'busy':
        return _busy(stacks, a.json)
    try:
        st = stacks or from_machine_file()
        if a.verb == 'list':
            rows = st.list()
            print(json.dumps(rows, indent=1)) if a.json else _print_list(rows)
        elif a.verb == 'get':
            lease = st.get(a.name)
            if lease:
                print(json.dumps(lease, indent=1))
        elif a.verb == 'acquire':
            offsets = _offsets(a.port)
            with _under(st, a.name, a.owner):
                print(json.dumps(st.acquire(a.name, offsets, owner=a.owner), indent=1))
        elif a.verb in ('teardown', 'release'):
            with _under(st, a.name, a.owner):
                getattr(st, a.verb)(a.name, a.stop_seconds)
        elif a.verb == 'hold':
            if not cmd:
                raise StackError('hold needs a command: stacks hold NAME -- COMMAND ...')
            token = secrets.token_hex(16)
            with st.hold(a.name, a.owner, token=token):
                code = run_child(cmd, env=dict(os.environ, **{TOKEN_ENV: token, NAME_ENV: a.name})).returncode
            return 128 - code if code < 0 else code
        return 0
    except StackBusy as e:
        print(f'stacks: {e}', file=sys.stderr)
        return EX_BUSY
    except (StackError, machine_file.MachineFileError, OSError) as e:
        print(f'stacks: {e}', file=sys.stderr)
        return 2
