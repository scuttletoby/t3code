"""`fork-cleaner daily`: what the kit's one timer runs (systemd/fork-cleaner.timer), set by `cleaner.daily`.

mode "compare" (the default): `plan` (nothing deleted), the report, and the compare with the old tools' dry runs.
mode "run": `run` (deletes), then the report. It refuses (exit code 2, nothing deleted) unless systemd shows every
timer named in `oldTimers` off: two cleaners must never both delete. A timer is asked in the user and the system
scope. It counts as on when it is enabled or active in either, when the service it starts is still running, and
when neither scope knows it (a misspelled name, or a timer of another user: off cannot be proven). systemd that
cannot answer refuses too. "compare" runs whatever the old timers do, because it deletes nothing.

Everything goes to `outDir`: plan-<day>.txt (or run-<day>.txt) and compare-<day>.txt, written whole or not at all and
kept `keepDays` days (a second run the same day writes plan-<day>.2.txt and so on, never over the first), and
report.log, which the report appends its line to before it moves its mark (report.py). Only files of those names are
ever removed from the folder. The old tools' logs and state are never read or changed.

Exit codes (the unit's status): 0 done; 1 something failed (a step could not read something, a file could not be
written or trimmed, the report failed); 2 refused (run mode with an old timer on, or the plan refused); 3 compare
mode only: everything worked and the compare found paths only fork-cleaner would delete ("new only", each a bug until
explained). A 1 hides a 3: a real failure is never shown as "new only". The last line says the same in words.
"""
import calendar, errno, json, os, re, socket, subprocess, tempfile, time

from . import compare as comparing, engine, report as reporting
from .facts import Facts, Unreadable

SYSTEMCTL = '/usr/bin/systemctl'
SCOPES = ('--user', '--system')
OFF_ENABLED = ('disabled', 'masked', 'masked-runtime')
OFF_ACTIVE = ('inactive', 'failed')
DATED = re.compile(r'^(?:plan|run|compare)-(\d{4}-\d\d-\d\d)(?:\.\d+)?\.txt$')
REPORT_FILE = 'report.log'
# The last whole run, for the gardener's cleaner-daily check (fork-kit/gardener/checks/cleaner-daily): when, its
# exit code, its last line and what it could not read. Replaced whole by each whole run; never trimmed.
STATUS_FILE = 'last.json'
STATUS_VERSION = 1
ALERT_EVENT = 'daily-failed'
ALERT_EVERY = 20 * 3600     # the same exit code again is sent once in this many seconds (the hourly low-disk runs)
NEW_ONLY = comparing.NEW_ONLY           # exit code 3


def _ask(run, systemctl, scope, *question):
    """One line systemd answers; raises Unreadable when it gives none."""
    shown = f'systemctl {scope} {" ".join(question)}'
    try:
        done = run([systemctl, scope, *question], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                   timeout=60)
    except (OSError, subprocess.SubprocessError) as ex:
        raise Unreadable(f'{shown}: {ex}') from None
    answer = done.stdout.strip()
    if not answer or '\n' in answer:
        raise Unreadable(f'{shown}: no answer (exit {done.returncode}: {done.stderr.strip()[:120]})')
    return answer


def unit_state(unit, run=subprocess.run, systemctl=SYSTEMCTL):
    """{scope: (is-enabled, is-active, service it starts, that service's is-active)} for each scope that knows the
    timer; {} when neither does. Raises Unreadable when systemd does not answer."""
    states = {}
    for scope in SCOPES:
        enabled = _ask(run, systemctl, scope, 'is-enabled', unit)
        if enabled == 'not-found':
            continue
        active = _ask(run, systemctl, scope, 'is-active', unit)
        service = _ask(run, systemctl, scope, 'show', '-p', 'Unit', '--value', unit)
        states[scope] = (enabled, active, service, _ask(run, systemctl, scope, 'is-active', service))
    return states


def old_timers_on(cfg, run=subprocess.run, systemctl=SYSTEMCTL):
    """The old timers that are on, or that no scope knows, as 'unit (why)'. Raises Unreadable."""
    on = []
    for unit in cfg.old_timers:
        states = unit_state(unit, run, systemctl)
        if not states:
            on.append(f'{unit} (not found in the user or the system scope: off cannot be proven; remove it from '
                      'oldTimers once the old tool is gone)')
        for scope, (enabled, active, service, running) in states.items():
            if enabled not in OFF_ENABLED or active not in OFF_ACTIVE:
                on.append(f'{unit} ({scope[2:]}: {enabled}, {active})')
            elif running not in OFF_ACTIVE:
                on.append(f'{unit} ({scope[2:]}: its {service} is {running})')
    return on


def write_whole(path, lines):
    """Writes the file whole under `path`, or under <name>.2.txt, .3.txt ... when that name is taken: never over a
    file already there. Returns the path it wrote."""
    fd, new = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.' + os.path.basename(path) + '.')
    stem = path[:-len('.txt')]
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', errors='surrogateescape') as f:
            f.writelines(line + '\n' for line in lines)
        for n in range(1, 1000):
            name = path if n == 1 else f'{stem}.{n}.txt'
            try:
                os.link(new, name)                  # fails when the name is taken: nothing is replaced
            except FileExistsError:
                continue
            return name
        raise OSError(errno.EEXIST, 'a thousand files of this day already')
    finally:
        try:
            os.unlink(new)
        except OSError:
            pass


def trim(cfg, at):
    """Removes this command's own dated files older than keepDays at the time `at`. Returns the names it could not
    remove."""
    cut = time.strftime('%Y-%m-%d', time.gmtime(at - cfg.daily_keep_days * 86400))
    failed = []
    for name in sorted(os.listdir(cfg.daily_dir)):
        found = DATED.match(name)
        if found and found.group(1) < cut:
            try:
                os.unlink(os.path.join(cfg.daily_dir, name))     # a name in the folder: unlink never follows a link
            except FileNotFoundError:
                pass
            except OSError as ex:
                failed.append(f'{name} ({ex.strerror})')
    return failed


def ran_today(cfg, today):
    """The plan or run file of `today` already in outDir (the day's full run happened), or None."""
    try:
        names = sorted(os.listdir(cfg.daily_dir))
    except FileNotFoundError:
        return None
    for name in names:
        found = DATED.match(name)
        if found and found.group(1) == today and not name.startswith('compare-'):
            return os.path.join(cfg.daily_dir, name)
    return None


def free_gb(path):
    """GB this user may still write on the filesystem of `path` (statvfs f_bavail, as t3-capacity reads it)."""
    vfs = os.statvfs(path)
    return vfs.f_bavail * vfs.f_frsize / 1024 ** 3


def read_status(cfg):
    """The last run's status file (STATUS_FILE), or {} when there is none or it cannot be read as one."""
    try:
        with open(os.path.join(cfg.daily_dir, STATUS_FILE), encoding='utf-8') as f:
            status = json.load(f)
    except (OSError, ValueError):
        return {}
    return status if isinstance(status, dict) and status.get('version') == STATUS_VERSION else {}


def write_status(cfg, status):
    """Writes the status file whole (a new file renamed over the old one): a reader never sees half of one."""
    fd, new = tempfile.mkstemp(dir=cfg.daily_dir, prefix='.' + STATUS_FILE + '.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(status, f, indent=1, sort_keys=True)
            f.write('\n')
        os.replace(new, os.path.join(cfg.daily_dir, STATUS_FILE))
    except BaseException:
        try:
            os.unlink(new)
        except OSError:
            pass
        raise


def channel_alert(text, run=subprocess.run):
    """Sends `text` through the machine file's alert channel (fork-kit/common/alert.py). (sent, why); never raises:
    an alert that cannot be sent is said in the journal and the status file, where the gardener's cleaner-daily
    check reads it."""
    try:
        import alert as alert_channel                   # fork-kit/common/alert.py, copied beside the kit
        from . import config
        path = config.MACHINE_FILE or None
        section = alert_channel.read(path, config.MACHINE_OWNER)
        if section is None:
            return False, 'no alert channel in the machine file (the gardener\'s cleaner-daily check reports it)'
        done = run(section['command'], input=text, capture_output=True, text=True,
                   env=alert_channel.environment('cleaner', ALERT_EVENT), timeout=section['timeoutSeconds'])
        return (True, 'sent') if done.returncode == 0 else (False, f'alert command exit {done.returncode}')
    except Exception as ex:     # noqa: BLE001 - an alert that cannot be sent is said, never fatal
        return False, f'alert not sent: {type(ex).__name__}: {ex}'


def daily(cfg, say=print, facts=Facts, run=subprocess.run, systemctl=SYSTEMCTL, report=reporting.report, now=time.time,
          alert=channel_alert, free=free_gb, hourly=False):
    """Returns the exit code (the module's text): 0 done (or nothing to do), 1 failed, 2 refused, 3 compare found
    "new only". `hourly` (the timer starts it every hour): the first start of a UTC day runs whole; a later one the
    same day only in run mode and with less than lowFreeGB free (else it says so and does nothing). By hand it
    always runs whole. A whole run writes the status file; one that ends 1 or 2 also sends an alert (ALERT_EVERY)."""
    at = now()
    today = time.strftime('%Y-%m-%d', time.gmtime(at))
    done_today = ran_today(cfg, today) if hourly else None
    if done_today is not None:
        try:
            left = free(cfg.low_free_path)
        except OSError as ex:
            left, why = None, f'cannot read the free space of {cfg.low_free_path} ({ex.strerror}): runs again'
        else:
            why = f'{left:.0f} GB free on {cfg.low_free_path}, under {cfg.low_free_gb} GB (lowFreeGB): runs again'
        if cfg.daily_mode != 'run' or (left is not None and left >= cfg.low_free_gb):
            say(f'fork-cleaner daily: ran today already ({done_today}); '
                + ('compare mode deletes nothing, so it does not run again' if cfg.daily_mode != 'run' else
                   f'{left:.0f} GB free on {cfg.low_free_path} is not under {cfg.low_free_gb} GB (lowFreeGB)')
                + ': nothing to do')
            return 0
        say(f'fork-cleaner daily: ran today already ({done_today}); {why}')
    lines = []

    def tell(line):
        lines.append(line)
        say(line)

    crash = None
    try:
        final = _daily(cfg, tell, facts, run, systemctl, report, at, today)
    except Exception as ex:         # a bug: the status says "failed" now (not "late" 30 h later); then the journal
        crash, final = ex, 1
        tell(f'fork-cleaner daily: crashed ({type(ex).__name__}): see journalctl --user -u fork-cleaner')
    final = _finish(cfg, say, run, alert, at, lines, final)
    if crash is not None:
        raise crash                 # its traceback goes to the journal, and the unit fails
    return final


def _finish(cfg, say, run, alert, at, lines, final):
    """Writes the status file of a whole run and sends the alert of one that ended 1 or 2."""
    status = {'version': STATUS_VERSION, 'at': _stamp(at), 'mode': cfg.daily_mode, 'exit': final,
              'summary': lines[-1] if lines else '', 'unread': [l for l in lines if l.startswith('  ')][:40]}
    before = read_status(cfg)
    if final in (1, 2):
        again = (before.get('exit') == final and before.get('alertedAt')
                 and at - _seconds(before['alertedAt']) < ALERT_EVERY)
        if again:
            status['alertedAt'], status['alert'] = before['alertedAt'], 'sent before; not again within the hour limit'
        else:
            text = (f'fork-cleaner daily on {socket.gethostname()} ended with exit {final}.\n' + '\n'.join(lines[-30:])
                    + '\nMore: journalctl --user -u fork-cleaner; fork-cleaner plan\n')
            sent, why = alert(text, run)
            status['alert'] = why
            if sent:
                status['alertedAt'] = _stamp(at)
            say(f'fork-cleaner daily: alert: {why}')
    try:
        os.makedirs(cfg.daily_dir, mode=0o700, exist_ok=True)
        write_status(cfg, status)
    except OSError as ex:
        say(f'fork-cleaner daily: could not write its status file in {cfg.daily_dir} ({ex.strerror})')
        final = 1 if final in (0, NEW_ONLY) else final
    return final


def _stamp(seconds):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))


def _seconds(stamp):
    try:
        return float(calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ')))
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _daily(cfg, say, facts, run, systemctl, report, at, today):
    mode = cfg.daily_mode
    if mode == 'run':
        try:
            on = old_timers_on(cfg, run, systemctl)
        except Unreadable as ex:
            say(f'fork-cleaner daily: refuses to delete: cannot tell whether the old timers are on ({ex})')
            return 2
        if on:
            say(f'fork-cleaner daily: refuses to delete while an old timer is on: {", ".join(on)}. Disable it '
                '(systemctl --user or --system disable --now <timer>, and wait for its service to end) or set '
                'cleaner.daily.mode to "compare"')
            return 2
    try:
        os.makedirs(cfg.daily_dir, mode=0o700, exist_ok=True)
    except OSError as ex:
        say(f'fork-cleaner daily: cannot make {cfg.daily_dir} ({ex.strerror}): nothing done')
        return 1
    if mode == 'compare' and cfg.old_timers:
        try:
            on = old_timers_on(cfg, run, systemctl)
            say(f'fork-cleaner daily (compare, deletes nothing): old timers on: {", ".join(on) or "none"}')
        except Unreadable as ex:
            say(f'fork-cleaner daily (compare, deletes nothing): cannot tell whether the old timers are on ({ex})')
    codes, done = [], []

    lines = []
    code = engine.execute(cfg, facts(cfg), mode == 'run', say=lines.append)
    codes.append(code)
    step = 'run' if mode == 'run' else 'plan'
    path = os.path.join(cfg.daily_dir, f'{step}-{today}.txt')
    try:
        path = write_whole(path, lines)
        done.append(f'{step} exit {code} ({path})')
    except OSError as ex:
        codes.append(1)
        done.append(f'{step} exit {code} (could not write {path}: {ex.strerror})')
    if code == 2:
        say(f'fork-cleaner daily ({mode}): ' + '; '.join(done))
        for line in lines[-3:]:
            say(line)
        return 2
    for line in comparing.unread(lines):     # what made the step's exit code 1, path by path (engine.py)
        say(f'fork-cleaner daily ({step}): {line[len("exit 1: "):]}' if line.startswith('exit 1: ') else line)

    code = report(cfg, say, out=os.path.join(cfg.daily_dir, REPORT_FILE))
    codes.append(code)
    done.append(f'report exit {code}')

    if mode == 'compare' and cfg.sources:
        out = []
        code = comparing.compare(cfg, None, out.append, run, plan_lines=lines)
        codes.append(code)
        path = os.path.join(cfg.daily_dir, f'compare-{today}.txt')
        try:
            path = write_whole(path, out)
            done.append(f'compare exit {code} ({path})')
        except OSError as ex:
            codes.append(1)
            done.append(f'compare exit {code} (could not write {path}: {ex.strerror})')
        for line in out:
            if not line.startswith('  '):
                say(line)
    try:
        failed = trim(cfg, at)
    except OSError as ex:
        failed = [f'{cfg.daily_dir} ({ex.strerror})']
    if failed:
        codes.append(1)
        done.append('could not remove old files: ' + ', '.join(failed))
    # A failure (1) wins over "new only" (3): exit 3 always means every step worked.
    final = 1 if any(c not in (0, NEW_ONLY) for c in codes) else NEW_ONLY if NEW_ONLY in codes else 0
    words = {0: 'done', 1: 'something failed', NEW_ONLY: 'done, the compare found new only paths'}[final]
    say(f'fork-cleaner daily ({mode}): ' + '; '.join(done) + f'; exit {final}: {words}')
    return final
