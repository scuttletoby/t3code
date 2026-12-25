"""The host pause (#2627 S3): `t3-golive pause` stops new starts on this machine with its own `preHooks` (the jobs
that start agents), `t3-golive resume` starts them again with its `postHooks`. While the pause is on, the marker
`<stateDir>/paused.json` is there. It goes only once every post hook ran ok: after `resume`, or after the post hooks of
a golive run (a switch, copy or back runs the same hooks around its stop, and its pre hooks write the marker too).

A thread that must wait for the end of the pause registers a T3 file wait on the marker (`until: "gone"`) and ends
its turn. A T3 wait is not background work, so the quiet check does not count it, and it is kept across a restart of
T3; a shell loop that waits is background work and holds the very switch it waits for.

The marker and the hooks share `<stateDir>/pause.lock` (an flock, gone with its holder), so the marker always says
what the last hook run left. Neither command takes the run lock: a rollout that waits for its quiet point holds it,
and the pause is what lets that wait end. The hooks change only the machine's own jobs, never the T3 home.
"""
import fcntl
import json
import os
import time
from contextlib import contextmanager

MARKER = 'paused.json'
LOCK = 'pause.lock'


def marker_path(state_dir):
    return os.path.join(state_dir, MARKER)


def wait_line(state_dir):
    """The T3 wait a thread registers to wake when the pause ends (met at once when it is not on)."""
    spec = {'kind': 'file', 'file': {'path': marker_path(state_dir), 'until': 'gone'}}
    return f'wait_for {json.dumps(spec)}'


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def hooks_lock(state_dir):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(state_dir, LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # held at most for one hook run (the kit kills a hook at HOOK_TIMEOUT)
        yield
    finally:
        os.close(fd)


def mark(state_dir, by, reason):
    """The pause is on; a pause set again keeps the first marker (its time and reason). Durable before any hook."""
    path = marker_path(state_dir)
    if os.path.lexists(path):
        return
    tmp = f'{path}.tmp.{os.getpid()}'
    with open(tmp, 'w') as f:
        json.dump({'by': by, 'since': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'reason': reason}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(state_dir)


def unmark(state_dir):
    try:
        os.unlink(marker_path(state_dir))
    except FileNotFoundError:
        return
    _fsync_dir(state_dir)


def run_post_hooks(state_dir, paths, run_one):
    """Every post hook, then the end of the pause when each ran ok. Details of each run, in order."""
    with hooks_lock(state_dir):
        results = [run_one(p) for p in paths]
        if all(ok for ok, _ in results):
            unmark(state_dir)
    return [detail for _, detail in results]


def _in_a_run(state_dir):
    """Why `resume` must wait: the last golive run paused the jobs for its stop and has not resumed them (its own
    post hooks, or its guard, do that), or the journal cannot be read. None when it may resume."""
    from golive import journal
    try:
        runs, _ = journal.read(state_dir)
    except (journal.Damaged, OSError) as e:
        return f'the journal cannot be read ({e}), so a golive run may be between its pause and its resume'
    last = runs[-1] if runs else None
    if last is None or last['end'] is not None or last['settled']:
        return None
    steps = {(s['step'], s['phase']) for s in last['steps']}
    if ('pre-hooks', 'started') in steps and ('post-hooks', 'done') not in steps:
        return (f'{journal.describe(last)}; it paused the jobs for its stop, and its own post hooks (or its guard) '
                'end the pause')
    return None


def main(command, cfg, run_one, reason=None, out=None, err=None):
    """`t3-golive pause --reason <why>` or `t3-golive resume`. Exit 0 ok, 1 a hook failed or resume must wait."""
    def say(line, to=None):
        print(line, file=to or out, flush=True)

    if command == 'pause':
        if not cfg.pre_hooks:
            say('t3-golive pause: the machine file has no golive.preHooks: nothing here pauses new starts', err)
            return 1
        with hooks_lock(cfg.state_dir):
            mark(cfg.state_dir, 't3-golive pause', reason)
            results = [run_one(p) for p in cfg.pre_hooks]
        for _, detail in results:
            say(detail)
        if not all(ok for ok, _ in results):
            say('t3-golive pause: a pre hook failed: some jobs may be paused. The pause stays on until '
                '`t3-golive resume` ends ok', err)
            return 1
        say(f'paused new starts ({reason}). It ends with `t3-golive resume` or the post hooks of a golive run. '
            f'To wake a thread at its end, without a shell loop that would hold the switch: {wait_line(cfg.state_dir)}')
        return 0
    why = _in_a_run(cfg.state_dir)
    if why is not None:
        say(f't3-golive resume: not now: {why}', err)
        return 1
    details = run_post_hooks(cfg.state_dir, cfg.post_hooks, run_one)
    for detail in details:
        say(detail)
    if os.path.lexists(marker_path(cfg.state_dir)):
        say('t3-golive resume: a post hook failed: the pause stays on; run `t3-golive resume` again', err)
        return 1
    say('resumed: the pause is over')
    return 0
