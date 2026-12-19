"""Whether the machine's time daemons match its role (fork-kit/clock/README.md, Roles). `run(argv)` returns
(exit code, stdout); tests pass their own."""
import subprocess

from . import chrony

# (name, units): chrony's unit is chrony.service on Debian and Ubuntu (alias chronyd.service), chronyd.service
# elsewhere
DAEMONS = (('systemd-timesyncd', ('systemd-timesyncd.service',)), ('chrony', ('chrony.service', 'chronyd.service')),
           ('ntpd', ('ntp.service', 'ntpsec.service', 'ntpd.service')), ('openntpd', ('openntpd.service',)))


def run(argv, timeout=20):
    env = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return 127, f'{type(ex).__name__}: {ex}'
    return done.returncode, done.stdout


def running(run):
    """The time daemons that run now."""
    found = []
    for name, units in DAEMONS:
        for unit in units:
            code, out = run(['systemctl', 'is-active', unit])
            if out.strip() in ('active', 'activating', 'reloading', 'deactivating'):
                found.append(name)
                break
    return found


def chrony_state(run):
    """(leap status or None, the selected refclock line or None, network sources)."""
    leap = None
    code, out = run(['chronyc', '-n', 'tracking'])
    for line in out.splitlines() if code == 0 else []:
        name, _, value = line.partition(':')
        if name.strip() == 'Leap status':
            leap = value.strip()
    selected, network = None, []
    code, out = run(['chronyc', '-n', 'sources'])
    for line in out.splitlines() if code == 0 else []:
        mode, state = line[:1], line[1:2]
        if mode == '#' and state == '*':
            selected = line.split()[1] if len(line.split()) > 1 else '?'
        elif mode in ('^', '=') and len(line.split()) > 1:
            network.append(line.split()[1])
    return leap, selected, network


def read_cmdline(pid):
    """A process's arguments ([] when it is gone or unreadable)."""
    try:
        with open(f'/proc/{pid}/cmdline', 'rb') as f:
            return [a.decode('utf-8', 'replace') for a in f.read().split(b'\0') if a]
    except OSError:
        return []


def chronyd_args(run, read):
    """The running chronyd's arguments, from its unit's main process ([] when none)."""
    for unit in dict(DAEMONS)['chrony']:
        code, out = run(['systemctl', 'show', '-p', 'MainPID', '--value', unit])
        if code == 0 and out.strip().isdigit() and int(out.strip()) > 0:
            return read(int(out.strip()))
    return []


def check(role, platform, run=run, read=read_cmdline):
    """(what this check saw, [(reason, text)]) for the role on this platform. The reason is a fixed id, so a
    problem whose text changes (a pool's addresses) stays one episode."""
    if not platform.startswith('linux'):
        if role != 'system':
            return f'role {role}', [('linux-only', f'role {role} is for Linux only (macOS keeps its own time '
                                                   'service: role system)')]
        return 'system (the OS time service)', []
    daemons = running(run)
    if role == 'follower':
        return ('follower: ' + (f'running {", ".join(daemons)}' if daemons else 'no time daemon running'),
                [(f'runs:{d}', f'{d} runs: this machine is a follower, its clock has one owner elsewhere (run '
                               'clock-install again)') for d in daemons])
    if role == 'owner':
        problems = [(f'beside:{d}', f'{d} runs beside chrony: two owners of one clock (run clock-install again)')
                    for d in daemons if d != 'chrony']
        if 'chrony' not in daemons:
            return 'owner: chrony not running', problems + [('chrony-stopped',
                                                             'chrony is not running (run clock-install again)')]
        if not chrony.runs_kit_settings(chronyd_args(run, read)):
            problems.append(('chrony-args', f'chronyd does not run with -f {chrony.CONF} (or runs with -x, leaving '
                                            'the clock alone): run clock-install again'))
        leap, selected, network = chrony_state(run)
        if leap != 'Normal':
            problems.append(('chrony-unsynced', f'chrony is not synchronised (leap status {leap or "unreadable"})'))
        if not selected or not selected.startswith('PHC'):
            problems.append(('chrony-no-phc', 'chrony has not selected the host clock (PHC refclock)'))
        if network:
            problems.append(('chrony-network', f'chrony has network sources ({", ".join(network)}): the host must '
                                               'be the only source (run clock-install again)'))
        return f'owner: chrony leap {leap or "?"}, selected {selected or "none"}', problems
    code, out = run(['timedatectl', 'show', '-p', 'NTPSynchronized', '--value'])
    synced = out.strip()
    seen = f'system: NTPSynchronized={synced or "?"}' + (f', {", ".join(daemons)}' if daemons else '')
    return seen, ([] if synced == 'yes' else [('unsynced', 'no time sync is on (timedatectl: NTPSynchronized is '
                                                           'not yes)')])
