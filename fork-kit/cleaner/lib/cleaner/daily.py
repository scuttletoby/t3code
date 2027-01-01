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

Any exit but 0, a machine file it cannot use included, also goes through the machine's alert channel
(fork-kit/common/alert.py, event `daily-failed`) with that last line (`alerting`): a timer that fails every day is
never only in the journal. So does a crash (a bug: an exception), which then goes on as before (a traceback, exit 1).
An alert that cannot be sent is one more line and changes no exit code: the run failed already, so the unit stays
failed. `fork-cleaner plan` checks first that this user can use the channel (`channel_problems`).

A run stops cleanly before the unit's time limit (#1784): after RUN_SECONDS it starts no new delete, ends the one
in progress and writes its run file, the status file, which says what it left (`stoppedEarly`), and then the report
(and the status file again, whole): a run the unit's limit kills in the report still says so. Such a run is not the
finished run: the next hourly start goes on, whatever the disk. Stopping early with deletes done is no failure; stopping
early with none done ends 1 and alerts, so a run that only ever runs out of time is seen.

One alert per failure: the timer starts it every hour, and a lasting failure (run mode refused while an old timer is
on, a low disk that keeps ending 1) would else alert every hour. `alerting` keeps the last alert it sent in outDir
(last-alert.json, written whole) and does not send the same text again until a day (rules.DAY, the timer's own
period) has passed; the names of the day's files (run-<day>.2.txt and so on) do not count. A changed failure is sent
at once, and a start that ends 0 removes the file (an hourly start with nothing to do is no success and keeps it).
A machine file that cannot be read names no outDir, so that failure alerts at every start until it is fixed.
"""
import calendar, errno, json, os, re, signal, subprocess, sys, tempfile, time

from . import compare as comparing, engine, report as reporting
from .facts import Facts, Unreadable, run_command
from .rules import DAY, SESSION_NAME

SYSTEMCTL = '/usr/bin/systemctl'
SCOPES = ('--user', '--system')
OFF_ENABLED = ('disabled', 'masked', 'masked-runtime')
OFF_ACTIVE = ('inactive', 'failed')
DATED = re.compile(r'^(?:plan|run|compare)-(\d{4}-\d\d-\d\d)(?:\.\d+)?\.txt$')
REPORT_FILE = 'report.log'
# The last whole run, for the gardener's cleaner-daily check (fork-kit/gardener/checks/cleaner-daily): when, its
# exit code, its last line and what it could not read. Replaced whole by each whole run; never trimmed.
STATUS_FILE = 'last.json'
CHECKPOINT_FILE = 'last-checkpoints.json'
STATUS_VERSION = 1      # `stoppedEarly` ({left, deleted}) is new and only there when it happened: readers of 1 go on
# The unit's TimeoutStartSec (systemd/fork-cleaner.service; a test holds the two equal), and the time a run may
# start deletes: half an hour below it, for the delete in progress, the report and the status file.
UNIT_TIMEOUT_SECONDS = 2 * 3600
RUN_SECONDS = UNIT_TIMEOUT_SECONDS - 30 * 60
# A run that has deleted nothing by RUN_SECONDS (a slow plan) may still start deletes until this, so it deletes
# something; ten minutes are left for the report and the status file (a delete the limit cuts: the journal).
FIRST_DELETE_SECONDS = UNIT_TIMEOUT_SECONDS - 10 * 60
# The last alert `alerting` sent (its text and when): the same text is not sent again within a DAY.
ALERT_FILE = 'last-alert.json'
DAY_FILE = re.compile(r'\b((?:plan|run|compare)-)\d{4}-\d\d-\d\d(?:\.\d+)?\.txt\b')  # the same failure, another file
NEW_ONLY = comparing.NEW_ONLY           # exit code 3
KIT, EVENT = 'cleaner', 'daily-failed'  # the alert channel's FORK_KIT_ALERT_KIT and FORK_KIT_ALERT_EVENT
# Scheduled healthy-disk whole run inside cleaner.daily.wholeRunWindow: at most 2 tries per window day (initial try
# plus one retry) before waiting for the next day.
MAX_WINDOW_TRIES = 2
# Machine job queue (fork-kit/heavy): used for scheduled healthy-disk whole runs when installed and configured here.
HEAVY_BIN = '/usr/local/libexec/heavy/current/bin/heavy'
HEAVY_CONFIG = '/etc/heavy/config.json'
HEAVY_KIND = 'server.cleaner'
HEAVY_MB = 512
HEAVY_WAIT_SECONDS = 300
HEAVY_BUSY = 76
QUEUED_ENV = 'FORK_CLEANER_QUEUED'


def channel_alert(text, run=run_command):
    """Send `text` through the machine file's alert channel: (sent, why). Never raises."""
    try:
        import alert as channel                 # fork-kit/common/alert.py, installed beside the kit
        from . import config
        section = channel.read(config.MACHINE_FILE, config.MACHINE_OWNER)
        if section is None:
            return False, 'no alert channel in the machine file (journal only)'
        done = run(section['command'], input=text, capture_output=True, text=True,
                   env=channel.environment(KIT, EVENT), timeout=section['timeoutSeconds'])
        return (True, '') if done.returncode == 0 else (False, f'the alert command exited {done.returncode}')
    except Exception as ex:     # noqa: BLE001 - an alert that cannot be sent is a line, never another failure
        return False, f'{type(ex).__name__}: {ex}'


def channel_problems(read=None, problems=None):
    """Why this user cannot use the machine file's alert channel, as lines; [] when it can or there is none (no
    channel is journal only, which `daily` says). Never raises."""
    try:
        import alert as channel                 # fork-kit/common/alert.py, installed beside the kit
        from . import config
        section = (read or channel.read)(config.MACHINE_FILE or None, config.MACHINE_OWNER)
        return [] if section is None else (problems or channel.user_problems)(section)
    except Exception as ex:     # noqa: BLE001 - a broken section or an old install is a problem to name
        return [f'{type(ex).__name__}: {ex}']


class Memory:
    """Where `alerting` keeps the last alert it sent: `folder`, the cleaner's outDir (set by `daily` once the machine
    file is read; None before), and `ran`: False when an hourly start had nothing to do (no success: it clears
    nothing)."""

    def __init__(self):
        self.folder, self.ran = None, True


def alerting(job, say=print, send=channel_alert, memory=None, now=time.time):
    """Runs job(say), the whole daily command, and returns its exit code. Any code but 0 also goes to the alert
    channel, with the last line the job said, unless `memory` (a Memory) holds the same alert sent less than a DAY
    ago. A crash alerts too and is raised again: the alert never changes how the run ends."""
    lines = []

    def tell(text):
        lines.append(text)
        say(text)

    def alert(text):
        last = _last_alert(memory)
        if last is not None and _same(last['text']) == _same(text) and 0 <= now() - last['at'] < DAY:
            say(f'fork-cleaner daily: alert not sent again: the same one went at {_stamp(last["at"])} (it goes '
                'again when the failure changes, or a day after)')
            return
        try:
            sent, why = send(text)
        except Exception as ex:     # noqa: BLE001 - never hides the run's own result
            sent, why = False, f'{type(ex).__name__}: {ex}'
        if not sent:
            say(f'fork-cleaner daily: alert not sent: {why}')
            return
        _remember(memory, {'version': STATUS_VERSION, 'text': text, 'at': now()}, say)
    try:
        code = job(tell)
    except Exception as ex:
        alert(f'fork-cleaner daily crashed: {type(ex).__name__}: {ex}')
        raise
    if code != 0:
        alert(f'fork-cleaner daily exit {code}: {lines[-1] if lines else "it said nothing"}')
    elif memory is not None and memory.ran:
        _remember(memory, None, say)        # it works again: the next failure is news
    return code


def _same(text):
    return DAY_FILE.sub(r'\1<day>.txt', text)


def _last_alert(memory):
    """{'text', 'at'} of the last alert sent, or None (none, no outDir yet, or a file it cannot use: then it sends)."""
    if memory is None or memory.folder is None:
        return None
    try:
        with open(os.path.join(memory.folder, ALERT_FILE), encoding='utf-8') as f:
            last = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(last, dict) or not isinstance(last.get('text'), str) \
            or not isinstance(last.get('at'), (int, float)) or isinstance(last.get('at'), bool):
        return None
    return last


def _remember(memory, last, say):
    """Writes the alert just sent (whole), or removes the file when `last` is None. A file it cannot write is a
    line: the next start then sends again."""
    if memory is None or memory.folder is None:
        return
    try:
        if last is None:
            os.unlink(os.path.join(memory.folder, ALERT_FILE))
        else:
            write_json(memory.folder, ALERT_FILE, last)
    except FileNotFoundError:
        pass
    except OSError as ex:
        say(f'fork-cleaner daily: could not keep {ALERT_FILE} in {memory.folder} ({ex.strerror}): the next start '
            'alerts again')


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


def unit_state(unit, run=run_command, systemctl=SYSTEMCTL):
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


def old_timers_on(cfg, run=run_command, systemctl=SYSTEMCTL):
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
    cut = time.strftime('%Y-%m-%d', time.gmtime(at - cfg.daily_keep_days * DAY))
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


def free_gb(path):
    """GB this user may still write on the filesystem of `path` (statvfs f_bavail, as t3-capacity reads it)."""
    vfs = os.statvfs(path)
    return vfs.f_bavail * vfs.f_frsize / 1024 ** 3


def write_json(folder, name, data):
    """Writes the file whole (a new file renamed over the old one): a reader never sees half of one."""
    fd, new = tempfile.mkstemp(dir=folder, prefix='.' + name + '.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write('\n')
        os.replace(new, os.path.join(folder, name))
    except BaseException:
        try:
            os.unlink(new)
        except OSError:
            pass
        raise


def _minutes(hhmm):
    h, m = hhmm.split(':')
    return int(h) * 60 + int(m)


def window_day(window, at, *, continuation=False):
    """The UTC start date ('YYYY-MM-DD') of the active window instance when `at` (epoch seconds) falls inside
    `window` ('HH:MM-HH:MM' UTC, half-open [start, end), may cross midnight), else None (off or outside).
    For a scheduled continuation, an overnight window owns the gap until the next start too."""
    if not window:
        return None
    start, end = (_minutes(part) for part in window.split('-'))
    tm = time.gmtime(at)
    minute = tm.tm_hour * 60 + tm.tm_min
    length = (end - start) % (24 * 60)
    pos = (minute - start) % (24 * 60)
    if pos >= length and not (continuation and start > end):
        return None
    return time.strftime('%Y-%m-%d', time.gmtime(int(at) - pos * 60 - tm.tm_sec))


def _parse_stamp(text):
    """Epoch seconds of an ISO UTC timestamp ('YYYY-MM-DDTHH:MM:SSZ'), or None."""
    if not isinstance(text, str):
        return None
    try:
        return calendar.timegm(time.strptime(text, '%Y-%m-%dT%H:%M:%SZ'))
    except ValueError:
        return None


def _status_day(status, window=''):
    """The window day (or UTC date) recorded in `status`, falling back to `at` for status files written before
    `day` existed; None when unreadable."""
    day = status.get('day')
    if isinstance(day, str) and day:
        return day
    ts = _parse_stamp(status.get('at'))
    if ts is None:
        return None
    return window_day(window, ts) or time.strftime('%Y-%m-%d', time.gmtime(ts))


def _whole_state(cfg, wday, status=None):
    """(done, failed_tries) for window day `wday` from the status file (`last.json`). Missing, empty or unreadable
    status returns (False, 0), so the window runs once."""
    if status is None:
        status = read_status(cfg)
    if not status:
        return False, 0
    if status.get('doneDay') == wday:
        return True, 0
    if _status_day(status, cfg.whole_run_window) != wday:
        return False, 0
    if status.get('mode') != 'run' or isinstance(status.get('stoppedEarly'), dict):
        return False, 0
    code = status.get('exit')
    if code == 0:
        return True, 0
    if isinstance(code, int) and not isinstance(code, bool):
        raw = status.get('failedTries')
        return False, raw if type(raw) is int and raw >= 0 else 1
    return False, 0


def heavy_configured(heavy_bin=HEAVY_BIN, heavy_config=HEAVY_CONFIG):
    """True when the machine's job queue (fork-kit/heavy) is installed and configured here."""
    return (bool(heavy_bin) and os.path.isfile(heavy_bin) and os.access(heavy_bin, os.X_OK)
            and bool(heavy_config) and os.path.isfile(heavy_config))


def queue_run(say, memory=None, *, heavy_bin=HEAVY_BIN, heavy_config=HEAVY_CONFIG,
              cleaner_bin=None, run=subprocess.run, env=None):
    """Runs `fork-cleaner daily --hourly` through the machine's heavy job queue when configured and not already in a
    heavy scope. Returns the exit code, or None when heavy is not configured or already active (caller runs
    directly). Exit 76 with heavy's wait-timeout message means the machine was busy: returns 0 without alerting or
    consuming a try, so the next hourly start tries again."""
    cur_env = os.environ if env is None else env
    if cur_env.get('HEAVY_SCOPE') or cur_env.get(QUEUED_ENV):
        return None
    if not heavy_configured(heavy_bin, heavy_config):
        return None
    bin_path = cleaner_bin or os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), 'bin', 'fork-cleaner'
    )
    cmd = [heavy_bin, '--kind', HEAVY_KIND, '--mb', str(HEAVY_MB), '--wait', str(HEAVY_WAIT_SECONDS),
           '--', sys.executable, '-I', '-B', bin_path, 'daily', '--hourly']
    try:
        done = run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env={**cur_env, QUEUED_ENV: '1'})
    except OSError as ex:
        say(f'fork-cleaner daily: could not start {heavy_bin} ({ex.strerror}): nothing done')
        return 1
    stdout_lines = done.stdout.splitlines() if done.stdout else []
    stderr_lines = done.stderr.splitlines() if done.stderr else []
    if done.returncode == HEAVY_BUSY and any('heavy: gave up after waiting' in line for line in stderr_lines):
        say(f'fork-cleaner daily: machine busy ({heavy_bin} gave up waiting after {HEAVY_WAIT_SECONDS}s): '
            'will try again at the next start')
        if memory is not None:
            memory.ran = False
        return 0
    # Emit stderr before stdout so the cleaner's final summary line stays last for `alerting`.
    for line in stderr_lines:
        say(line)
    for line in stdout_lines:
        say(line)
    if done.returncode == 0 and memory is not None and any(line.endswith(': nothing to do') for line in stdout_lines):
        memory.ran = False
    return done.returncode


def _continuation(status, window, at):
    """Pending deletes, owning day and queue origin, or None once the stop has expired."""
    early = status.get('stoppedEarly')
    if not isinstance(early, dict) or not early:
        return None
    today = _stamp(at)[:10]
    day = _status_day(status, window)
    scheduled = status.get('scheduled')
    if window and scheduled is None:
        # Older retries rewrote day with the retry date outside the window. A manual stop there
        # looks identical. Queue either and avoid crediting a window that had not started yet.
        scheduled = True
        retry = _parse_stamp(status.get('at'))
        if retry is not None and day == _stamp(retry)[:10]:
            day = window_day(window, retry, continuation=True) or day
    owner = window_day(window, at, continuation=scheduled)
    if window and (owner or scheduled):
        return (early, day, scheduled) if day == (owner or today) else None
    if str(status.get('at', '')).startswith(today + 'T'):
        return early, day if window else today, False
    return None


def read_status(cfg, name=STATUS_FILE):
    """The status file as a dict; {} when there is none or it cannot be read."""
    try:
        with open(os.path.join(cfg.daily_dir, name), encoding='utf-8') as f:
            status = json.load(f)
    except (OSError, ValueError):
        return {}
    return status if isinstance(status, dict) else {}


def write_status(cfg, status):
    """Writes the status file whole."""
    write_json(cfg.daily_dir, STATUS_FILE, status)


TEMP_ENTRIES = 64
TEMP_SECONDS = 300


class TempLimit(Exception):
    """The backstop for a single unusually long tree walk or deletion."""


def temp_batch(cfg, facts, say, budget):
    def expired(signum, frame):
        raise TempLimit()

    # The normal budget stops between trees. Even one tree cannot take over the hourly service.
    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.alarm(2 * TEMP_SECONDS)
        return engine.execute(cfg, facts, True, say=say, budget=budget, temp_only=True)
    except TempLimit:
        say('fork-cleaner daily: temp batch reached its hard limit, will retry from the journal')
        return 1
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def temp_due(cfg):
    """Stop counting at the limit. One scratch session can hold a whole checkout."""
    if cfg.tmp_patterns or cfg.tmp_tests:
        try:
            with os.scandir(cfg.tmp_root) as entries:
                for n, _ in enumerate(entries, 1):
                    if n >= TEMP_ENTRIES:
                        return True
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:
            return True  # let the rule report it
        if os.path.exists(cfg.tmp_start_file) or read_status(cfg, 'temp-batch.json').get('pending'):
            return True
    if cfg.scratch_enabled:
        try:
            with os.scandir(cfg.scratch_root) as projects:
                for project in projects:
                    if project.is_dir(follow_symlinks=False):
                        with os.scandir(project.path) as entries:
                            if any(SESSION_NAME.match(entry.name) for entry in entries):
                                return True
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:
            return True
    return False


def daily(cfg, say=print, facts=Facts, run=run_command, systemctl=SYSTEMCTL, report=reporting.report, now=time.time,
          free=free_gb, hourly=False, memory=None, budget=None, queue=None):
    """Returns the exit code (the module's text): 0 done (or nothing to do), 1 failed, 2 refused, 3 compare found
    "new only". `hourly` (the timer starts it every hour): in run mode it runs whole with less than lowFreeGB free,
    to resume a whole run that stopped early, or once per UTC day inside `cleaner.daily.wholeRunWindow` on a healthy
    disk (with at most one retry that day on failure, and through the machine's heavy job queue when configured). On
    other healthy-disk starts it can run a daily checkpoint pass or a bounded temp batch. By hand it always runs
    whole. A whole run writes the status file (a crash too, before it is raised again). The alert of a run that does
    not end 0 is sent by `alerting`, around this, once per failure: `memory` (alerting's) gets outDir.
    `budget`: how long it may start deletes (an engine.Budget; RUN_SECONDS from now when not given)."""
    supplied = budget
    budget = engine.Budget(RUN_SECONDS, first=FIRST_DELETE_SECONDS) if budget is None else budget
    if memory is not None:
        memory.folder = cfg.daily_dir
    at = now()
    today = time.strftime('%Y-%m-%d', time.gmtime(at))
    wday = window_day(cfg.whole_run_window, at)
    status = read_status(cfg)
    pending = _continuation(status, cfg.whole_run_window, at) if cfg.daily_mode == 'run' else None
    early, run_day, scheduled = pending or (None, wday or today, False)
    if hourly:
        try:
            left = free(cfg.low_free_path)
        except OSError as ex:
            left, why = None, f'cannot read the free space of {cfg.low_free_path} ({ex.strerror}): runs'
        else:
            why = f'{left:.0f} GB free on {cfg.low_free_path}, under {cfg.low_free_gb} GB (lowFreeGB): runs'
        if cfg.daily_mode != 'run' or (left is not None and left >= cfg.low_free_gb):
            scheduled_note = None
            if not early and cfg.daily_mode == 'run' and wday is not None:
                done, tries = _whole_state(cfg, wday, status=status)
                if not done and tries < MAX_WINDOW_TRIES:
                    scheduled = True
                    scheduled_note = (f'inside wholeRunWindow {cfg.whole_run_window} UTC '
                                      f'({wday}, {left:.0f} GB free): runs whole'
                                      + (f' (retry {tries + 1} of {MAX_WINDOW_TRIES})' if tries else ''))
                elif not done:
                    scheduled_note = f'whole run for {wday} already failed {tries} times (not trying again today)'
            if scheduled and queue is not None:
                queued = queue(say, memory)
                if queued is not None:
                    return queued
            if not scheduled and not early:
                if cfg.daily_mode == 'run' and cfg.checkpoint_repos and read_status(cfg, CHECKPOINT_FILE).get('day') != today:
                    return _daily(cfg, say, facts, run, systemctl, report, at, today, budget, checkpoints_only=True)
                if cfg.daily_mode == 'run' and temp_due(cfg):
                    return _daily(cfg, say, facts, run, systemctl, report, at, today,
                                  supplied or engine.Budget(TEMP_SECONDS), temp_only=True)
                if scheduled_note:
                    say(f'fork-cleaner daily: hourly start, {scheduled_note}: nothing to do')
                else:
                    say('fork-cleaner daily: hourly start, the low-disk safety net; '
                        + ('compare mode deletes nothing, so only a start by hand runs it' if cfg.daily_mode != 'run' else
                           f'{left:.0f} GB free on {cfg.low_free_path} is not under {cfg.low_free_gb} GB (lowFreeGB)')
                        + ': nothing to do')
                if memory is not None:
                    memory.ran = False      # no success: the last alert stays
                return 0
            if scheduled_note:
                say(f'fork-cleaner daily: hourly start, {scheduled_note}')
        else:
            say(f'fork-cleaner daily: hourly start, the low-disk safety net; {why}')
        if early:
            say(f'fork-cleaner daily: the last run stopped early ({early.get("left")} left): goes on')
    lines = []

    def tell(line):
        lines.append(line)
        say(line)

    crash = None
    try:
        final = _daily(cfg, tell, facts, run, systemctl, report, at, today, budget,
                       run_day=run_day, scheduled=scheduled)
    except Exception as ex:         # a bug: the status says "failed" now (not "late" 30 h later); then the journal
        crash, final = ex, 1
        tell(f'fork-cleaner daily: crashed ({type(ex).__name__}): see journalctl --user -u fork-cleaner')
    final = _finish(cfg, say, at, lines, final, budget, run_day=run_day, scheduled=scheduled)
    if crash is not None:
        raise crash                 # its traceback goes to the journal, and the unit fails
    return final


def _finish(cfg, say, at, lines, final, budget, run_day=None, scheduled=False):
    """Writes the status file of a whole run, for the gardener's cleaner-daily check. A run mode start that did not
    get through its list (refused: lock busy, an old timer on; failed or crashed before or while deleting) keeps
    what the pending run left (`stoppedEarly`), so the next hourly start still goes on."""
    today = time.strftime('%Y-%m-%d', time.gmtime(at))
    day = run_day or today
    before_status = read_status(cfg)
    status = {
        'version': STATUS_VERSION,
        'at': _stamp(at),
        'mode': cfg.daily_mode,
        'exit': final,
        'summary': lines[-1] if lines else '',
        'unread': [l for l in lines if l.startswith('  ')][:40],
    }
    if budget.left:
        status['stoppedEarly'] = {'left': budget.left, 'deleted': budget.deleted}
        status['scheduled'] = scheduled
    elif not budget.finished and cfg.daily_mode == 'run':
        # Another run may have updated the status while we were trying to start.
        pending = _continuation(before_status, cfg.whole_run_window, at)
        if pending:
            status['stoppedEarly'], day, status['scheduled'] = pending
    status['day'] = day
    if cfg.daily_mode == 'run':
        prior_done, prior_tries = _whole_state(cfg, day, status=before_status)
        if (final == 0 and not status.get('stoppedEarly')) or prior_done:
            status['doneDay'] = day
        elif not status.get('stoppedEarly') and final != 0:
            status['failedTries'] = prior_tries + 1
    try:
        os.makedirs(cfg.daily_dir, mode=0o700, exist_ok=True)
        write_status(cfg, status)
    except OSError as ex:
        say(f'fork-cleaner daily: could not write its status file in {cfg.daily_dir} ({ex.strerror})')
        final = 1 if final in (0, NEW_ONLY) else final
    return final


def _early_status(cfg, say, at, budget, code, done, unread, run_day=None, scheduled=False):
    """Writes the status of a run that stopped early before its report, which walks every class's sizes: if the unit's
    time limit kills the run there, the next hourly start still goes on. `_finish` replaces it at the end."""
    day = run_day or time.strftime('%Y-%m-%d', time.gmtime(at))
    try:
        write_status(cfg, {'version': STATUS_VERSION, 'at': _stamp(at), 'day': day, 'mode': cfg.daily_mode,
                           'exit': code, 'scheduled': scheduled,
                           'summary': f'fork-cleaner daily ({cfg.daily_mode}): {done}; the report has not ended',
                           'unread': [l for l in unread if l.startswith('  ')][:40],
                           'stoppedEarly': {'left': budget.left, 'deleted': budget.deleted}})
    except OSError as ex:       # `_finish` tries again, and fails the run when it cannot
        say(f'fork-cleaner daily: could not write its status file before the report ({ex.strerror})')


def _stamp(seconds):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))


def _daily(cfg, say, facts, run, systemctl, report, at, today, budget, *, checkpoints_only=False, temp_only=False,
           run_day=None, scheduled=False):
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
    if temp_only:
        say('fork-cleaner daily: tmp and agent-scratch only')
        return temp_batch(cfg, facts(cfg), say, budget)
    if checkpoints_only:
        say('fork-cleaner daily: checkpoint retention only')
        code = engine.execute(cfg, facts(cfg), True, say=say, budget=budget, checkpoints_only=True, day=today)
        return code or int(bool(budget.left))
    if mode == 'compare' and cfg.old_timers:
        try:
            on = old_timers_on(cfg, run, systemctl)
            say(f'fork-cleaner daily (compare, deletes nothing): old timers on: {", ".join(on) or "none"}')
        except Unreadable as ex:
            say(f'fork-cleaner daily (compare, deletes nothing): cannot tell whether the old timers are on ({ex})')
    codes, done = [], []

    lines = []
    code = engine.execute(cfg, facts(cfg), mode == 'run', day=today, say=lines.append, budget=budget)
    codes.append(code)
    step = 'run' if mode == 'run' else 'plan'
    path = os.path.join(cfg.daily_dir, f'{step}-{today}.txt')
    try:
        path = write_whole(path, lines)
        done.append(f'{step} exit {code} ({path})')
    except OSError as ex:
        codes.append(1)
        done.append(f'{step} exit {code} (could not write {path}: {ex.strerror})')
    if budget.left:
        # Work done is no failure: the next start goes on. None done is: it only ran out of time.
        done.append(f'stopped early ({budget.left} left for the next start, {budget.deleted} deleted)')
        if not budget.deleted:
            codes.append(1)
            done.append('nothing deleted before the time ran out')
    if code == 2:
        say(f'fork-cleaner daily ({mode}): ' + '; '.join(done))
        for line in lines[-3:]:
            say(line)
        return 2
    for line in comparing.unread(lines):     # what made the step's exit code 1, path by path (engine.py)
        say(f'fork-cleaner daily ({step}): {line[len("exit 1: "):]}' if line.startswith('exit 1: ') else line)
    later = comparing.unread(lines, comparing.LATER)        # not in the status file's `unread`: no failure
    if later:
        done.append(later[0].split(',')[0])
        for line in later:
            say(f'fork-cleaner daily ({step}): {line.strip()}')

    if budget.left:
        _early_status(cfg, say, at, budget, 1 if any(codes) else 0, '; '.join(done), comparing.unread(lines),
                      run_day=run_day, scheduled=scheduled)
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
