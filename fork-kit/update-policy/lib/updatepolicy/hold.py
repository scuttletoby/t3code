"""The hold: while a restart is pending, the machine's own CI runners (`runners`) take no new jobs from holdMinutes
before the quiet window. Runners that take jobs back to back are free for a second or two between them, which a look
every retryMinutes never meets, so without the hold a machine with CI at night never restarts.

GitHub's runner has no "finish this job, then stop". So `run` (update-policy-hold.service, started by the tick) waits
for the moment a runner has no job (no Runner.Worker process in its unit) and stops the unit then: a running job is
never cut off, and the looks see the machine idle once the last one ended. A runner that never gets to that moment
stays up, and the machine stays busy.

The hold always ends by itself:

- `wanted` is false when the window is over, nothing is pending any more, or the restart was tried and did not come:
  `run` asks it every BEAT seconds and ends;
- however `run` ends (killed too), systemd runs `release` after it (ExecStopPost=), which starts what was stopped;
- a release that failed is done again by each tick (`keep`);
- the record of what was stopped is in /run and the units are stopped, never disabled: after a boot they are up.

Only runners the hold itself stopped are started again.
"""
import datetime, json, os, time

from updatepolicy import idle, settings as settings_mod, tick, window

RECORD = '/run/update-policy/hold.json'
UNIT = 'update-policy-hold.service'
BEAT = 20       # seconds between two looks at the clock, the state and the units
POLL = 0.2      # seconds between two looks for the end of a job: the next one starts 1 to 2 s later


def due(now, s, state, pending, booted, boot):
    """Pure: are the runners held at `now`?"""
    if not s['runners'] or pending is None or s['role'] not in settings_mod.RESTARTS:
        return False
    w = window.current(now, s) or window.following(now, s)
    if now < w.start - datetime.timedelta(minutes=s['holdMinutes']):
        return False
    if booted < w.start and state.get('restartWindow') != w.id:
        return True
    # tried in this window: held on only while the restart asked for may still come
    asked = tick.parse(state.get('restartAt'))
    return bool(asked and state.get('restartBoot') == boot and state.get('restartMissed') != state.get('restartAt')
                and asked <= now < asked + tick.MISSED_AFTER)


def wanted(m, read_settings):
    """The settings while the runners are to be held, else None (a machine file that cannot be used holds nothing)."""
    pending = m.pending()
    if pending is None:
        return None
    try:
        s = read_settings()
    except settings_mod.MachineFileError:
        return None
    if not s['runners']:
        return None
    return s if due(m.now(), s, m.read_state(), pending, m.booted(), m.boot_id()) else None


def held(host):
    """The runners the hold stopped: [] without a record, None when it cannot be read."""
    try:
        with open(host.p(RECORD), encoding='utf-8') as f:
            runners = json.load(f)['runners']
        return None if settings_mod.runners_problem(runners) else runners
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError):
        return None


def record(host, runners):
    path = host.p(RECORD)
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'runners': runners}, f)
    os.replace(tmp, path)


def shutting_down(host):
    """A runner started now would take a job only to be cut off."""
    return host.run(['systemctl', 'is-system-running'], timeout=20)[1].strip() == 'stopping'


def run(host, m, read_settings, sleep=time.sleep):
    """Stops each runner between two jobs, until the hold is over. It never starts one: `release` does."""
    stopped = held(host) or []
    jobs, beat, said = {}, None, set()
    while True:
        if beat is None or m.monotonic() >= beat:
            s = wanted(m, read_settings)
            if s is None:
                return 0
            jobs, beat = {}, m.monotonic() + BEAT
            for r in s['runners']:
                try:
                    group = None if r in stopped else idle.runner_group(host, r)
                except idle.CannotTell as e:
                    if str(e) not in said:
                        m.log('err', f'hold: {e}')
                    said.add(str(e))
                    continue
                if group:
                    jobs[idle.runner_name(r)] = [r, group, None]
        for name, job in list(jobs.items()):
            r, group, pid = job
            try:
                if pid and idle.is_runner_job(host, pid):
                    continue
                job[2] = idle.runner_job(host, group)
                if job[2]:
                    continue
                record(host, stopped + [r])         # first: a stop cut off half-way is still released
                idle.runner_systemctl(host, r, 'stop')
            except idle.CannotTell as e:
                m.log('err', f'hold: {name} is not stopped: {e}')
            else:
                stopped.append(r)
                m.log('notice', f'hold: stopped {name} between two jobs; it takes jobs again after the restart or '
                                'the quiet window')
            del jobs[name]
        sleep(POLL if jobs else BEAT)


def release(host, m, read_settings):
    """Starts the runners the hold stopped: 0, or 1 when one did not start (the record keeps it for the next tick)."""
    if not os.path.lexists(host.p(RECORD)):
        return 0
    if shutting_down(host):
        m.log('info', 'hold: the machine is going down; the runners start with the next boot')
        return 0
    runners = held(host)
    if runners is None:
        try:
            runners = read_settings()['runners']
        except settings_mod.MachineFileError as e:
            m.log('err', f'hold: neither {RECORD} nor the machine file says which runners to start: {e}')
            return 1
        m.log('warning', f'hold: {RECORD} cannot be read: starting every runner of the machine file')
    left = []
    for r in runners:
        try:
            idle.runner_systemctl(host, r, 'start')
            m.log('notice', f'hold: {idle.runner_name(r)} takes jobs again')
        except idle.CannotTell as e:
            left.append(r)
            m.log('err', f'hold: {idle.runner_name(r)} is not started: {e}')
    if left:
        record(host, left)
        return 1
    os.unlink(host.p(RECORD))
    return 0


def keep(host, m, read_settings):
    """After each tick: the hold service runs while the hold is wanted, and nothing stays held when it is not."""
    s = wanted(m, read_settings)
    if (s is None and not os.path.lexists(host.p(RECORD))) or shutting_down(host):
        return 0
    if s is None:
        host.run(['systemctl', 'stop', UNIT], timeout=120)
        return release(host, m, read_settings)
    code, _out, err = host.run(['systemctl', 'start', '--no-block', UNIT], timeout=20)
    if code != 0:
        m.log('err', f'hold: {UNIT} does not start: {err.strip() or f"exit {code}"}')
        return 1
    return 0
