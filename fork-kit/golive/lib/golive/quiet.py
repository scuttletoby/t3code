"""`t3-golive quiet` and bin/t3-golive-quiet (its no-argument form, for golive.quietCommand and the fork setting
automaticUpdatesQuietCommand): is the live T3 busy?

Busy means a thread with a running, queued or waiting turn, a pending approval or question, a background task, or
a running terminal command, as the live server's own activity probe counts them (`<live t3> __fork-report
--base-dir <home> --activity`, fork setting server.activityProbe). Processes are not counted, so T3's own launcher
and monitor never hold the window. Tasks delegated to another machine do not either: a restart does not stop them,
and the next start brings their results to their parents (a live build older than that still counts them). The
busy line names the threads that hold the window and what they run, so a wait that cannot end is seen at once. The threads in golive.alwaysOnThreads (an orchestrator that is always on) do
not hold it with their turns; their open background work (even while their turn runs) and every terminal command
still do.

Read only: it never opens the database and never runs a `t3` from PATH, only the live server's own binary (found
from its process, as check finds it). Fails closed: anything it cannot ask or read is "cannot tell".
Exit 0 quiet, 1 busy, 2 cannot tell (counts as not quiet). The first line says which, and why.
"""
import json, re, subprocess, tempfile

from golive import live, osadapter

# The service lookup and the reading together stay under coldcopy.QUIET_TIMEOUT (30 s), the kit's own wait for this
# command, so that wait does not kill it first (if it did, the answer would still be not quiet, only without a reason).
SERVICE_TIMEOUT = 4
TIMEOUT = 25
LINE_MAX = 300


def ask(binary, home, always_on):
    """(exit code, first line) of the live build's activity reading."""
    argv = [binary, '__fork-report', '--base-dir', home, '--activity']
    if always_on:
        argv += ['--always-on-threads', ','.join(always_on)]
    try:
        with tempfile.TemporaryDirectory(prefix='golive-quiet-') as empty_home:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL,
                               cwd=empty_home, errors='replace',
                               env={'HOME': empty_home, 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
    except (OSError, subprocess.TimeoutExpired) as e:
        return 2, f'cannot tell: the live build\'s activity reading failed: {e}'
    start = re.search(r'^\{', p.stdout, re.M)  # log lines before the JSON are tolerated
    try:
        reading, _ = json.JSONDecoder().raw_decode(p.stdout[start.start():]) if start else (None, 0)
    except ValueError:
        reading = None
    if not isinstance(reading, dict) or not isinstance(reading.get('quiet'), bool):
        hint = (' (a live build older than alwaysOnThreads support refuses --always-on-threads)'
                if always_on else '')
        return 2, (f'cannot tell: the live build gave no activity reading (exit {p.returncode}){hint}: '
                   f'{p.stderr.strip()[-200:]}')
    reason = str(reading.get('reason', ''))
    # At most LINE_MAX, from the start: copy and follow keep the last LINE_MAX characters of what this prints.
    if reading['quiet'] and p.returncode == 0:
        return 0, f'quiet: {reason}'[:LINE_MAX]
    return 1, f'busy ({reading.get("state")}): {reason}'[:LINE_MAX]


def main(cfg, adapter, out):
    try:
        svc = adapter.service(timeout=SERVICE_TIMEOUT)
        server = live.live_server(cfg.home, svc['mainPid'] if svc['active'] else None)
    except (osadapter.AdapterError, live.NotLive) as e:
        code, line = 2, f'cannot tell: {e}'
    else:
        code, line = ask(server['binary'], cfg.home, cfg.always_on_threads)
    print(line, file=out)
    return code
