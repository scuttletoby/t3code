#!/usr/bin/env python3
"""deploy: the general deploy flow (build, migrate, install, smoke test, tag), where a project gives only its adapter
commands. A failed migrate, install or smoke test always runs the project's rollback; a run killed after it began to
change the live system leaves a pending rollback in its journal, and the next run (or `recover`) runs it before it
does anything else. No step, and no rollback, starts while a process of an earlier step may still run: a step is over
only when none of its processes is left (its session's, and any that carry its DEPLOY_STEP_ID), and the journal
records each step's session, so a later run stops what a killed run left running before it rolls back. Standard library only, Linux. Usage: README.md next to this file.

  python3 -I deploy.py run --config FILE --state-dir DIR --version V [--github-output]
  python3 -I deploy.py recover --config FILE --state-dir DIR [--github-output]

Exit codes: 0 deployed (for recover: the pending rollback passed, or none was pending); 1 a step failed (the result
says which and what was rolled back); 2 bad config or inputs; 71 the journal cannot be used (nothing ran); 73 a step's
processes would not end, or an earlier run's step may still be running and cannot be stopped (its rollback stays
pending); 74 the journal cannot be written (the result says what was rolled back); 75 another deploy holds the lock
(nothing ran); 128+N a signal N stopped the run (its rollback is left pending).
"""
import copy
import fcntl
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time

JOURNAL_VERSION = 1
CONFIG_VERSION = 1
JOURNAL, LOCK = 'deploy.json', 'deploy.lock'
TEMP_PREFIX = '.deploy.'
# The flow, in order. `build` must not change the live system: a failed build rolls nothing back. Every step from
# `migrate` on changes it, so its rollback is pending (in the journal) before it starts.
FLOW = ('build', 'migrate', 'install', 'smoke', 'tag')
CHANGES_LIVE = ('migrate', 'install', 'smoke')
REQUIRED = ('build', 'install', 'smoke', 'rollback')
OPTIONAL = ('migrate', 'tag')
STEPS = REQUIRED + OPTIONAL
CONFIG_KEYS = {'version', 'steps', 'timeouts'}
MAX_TIMEOUT = 86400
VERSION_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,127}')
# Every process of a step gets this in its environment: how this run and a later one know a process is that step's.
STEP_ID_ENV = 'DEPLOY_STEP_ID'
# A step's processes that must stop (a timeout, a signal to this tool, processes left after the step's command ended,
# or an earlier run's step still running) gets SIGTERM, then SIGKILL this many seconds later.
try:
    KILL_GRACE = min(max(float(os.environ.get('FORK_CI_DEPLOY_KILL_GRACE', '30')), 0.1), 30.0)   # shorter in tests
except ValueError:
    KILL_GRACE = 30.0
# After SIGKILL, how long the step's processes may take to be gone before the step counts as still running.
KILL_WAIT = 10.0
POLL = 0.02
STOP_POLL = 0.05   # between scans of /proc while a step is stopped

EXIT_FAILED, EXIT_USAGE, EXIT_STATE, EXIT_RUNNING, EXIT_JOURNAL, EXIT_BUSY = 1, 2, 71, 73, 74, 75
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


class Usage(Exception):
    """Bad config or inputs: exit 2, nothing ran."""


class BadState(Exception):
    """The journal cannot be read or is from a newer release: exit 71, nothing ran."""


class StepStillRunning(Exception):
    """A step's processes did not end after SIGKILL, or an earlier run's step may still be running and cannot be
    confirmed as that step: nothing more may run (exit 73). The journal keeps the session, so the next run checks
    again."""


class SaveFailed(Exception):
    """A journal write failed. `replaced`: the new file was renamed into place (only the folder's fsync failed), so the
    next run reads the new journal."""

    def __init__(self, error, replaced):
        super().__init__(str(error))
        self.error, self.replaced = error, replaced


class JournalFailed(Exception):
    """Inside Deployer: a journal write failed, so the run stops (exit 74) after the rollback the journal on disk
    asks for."""

    def __init__(self, error):
        super().__init__(str(error))
        self.error = error


class Stopped(BaseException):
    """A signal stopped the run (BaseException, so no step's error handling catches it)."""

    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


# ---------------------------------------------------------------------------------------------------------- config

def load_config(path):
    """The project's config: {"version": 1, "steps": {step: command}, "timeouts": {step: seconds}}. Every key this
    release does not know is refused, so a newer config's limiting field never reads here as absent."""
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        raise Usage(f'config {path}: cannot be read ({e})')
    if not isinstance(raw, dict):
        raise Usage(f'config {path}: must be a JSON object')
    unknown = sorted(set(raw) - CONFIG_KEYS)
    if unknown:
        raise Usage(f'config {path}: unknown key(s) {", ".join(unknown)} (a newer release\'s config?)')
    if type(raw.get('version')) is not int or raw['version'] != CONFIG_VERSION:   # true == 1 in Python
        raise Usage(f'config {path}: version must be {CONFIG_VERSION}, not {raw.get("version")!r}')
    steps = raw.get('steps')
    if not isinstance(steps, dict):
        raise Usage(f'config {path}: steps must be an object of step name to command')
    unknown = sorted(set(steps) - set(STEPS))
    if unknown:
        raise Usage(f'config {path}: unknown step(s) {", ".join(unknown)}; steps are {", ".join(STEPS)}')
    for name in REQUIRED:
        if name not in steps:
            raise Usage(f'config {path}: steps.{name} is required')
    for name, command in steps.items():
        if not isinstance(command, str) or not command.strip():
            raise Usage(f'config {path}: steps.{name} must be a command (a non-empty string)')
    timeouts = raw.get('timeouts', {})
    if not isinstance(timeouts, dict):
        raise Usage(f'config {path}: timeouts must be an object of step name to seconds')
    for name, seconds in timeouts.items():
        if name not in steps:
            raise Usage(f'config {path}: timeouts.{name} names no step of this config')
        if type(seconds) is not int or not 1 <= seconds <= MAX_TIMEOUT:
            raise Usage(f'config {path}: timeouts.{name} must be a whole number of seconds, 1 to {MAX_TIMEOUT}')
    return {'steps': dict(steps), 'timeouts': dict(timeouts)}


def check_version(version):
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise Usage(f'version {version!r}: 1 to 128 of A-Z a-z 0-9 . _ + -, starting with a letter or digit')
    return version


# --------------------------------------------------------------------------------------------------------- journal

def empty_journal():
    # last_good: the last version that passed its smoke test; good_before: the one before it (where a failed redeploy
    # of last_good goes back to); run: the step a run is in, with its session; pending_rollback: {version, to,
    # reason[, rollback_failed]}, `to` being the version the rollback goes back to.
    return {'version': JOURNAL_VERSION, 'last_good': None, 'good_before': None, 'run': None, 'pending_rollback': None}


RUN_KEYS = {'version', 'step', 'since', 'session'}
SESSION_KEYS = {'sid', 'id', 'boot', 'ns', 'start'}


def _is_session(value):
    return (isinstance(value, dict) and set(value) == SESSION_KEYS and type(value['sid']) is int and value['sid'] > 1
            and isinstance(value['id'], str) and isinstance(value['boot'], str) and isinstance(value['ns'], str)
            and type(value['start']) is int and value['start'] >= 0)


def _fsync_folder(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Store:
    """The journal in the state folder. A missing file is a first deploy. Anything else it cannot read (broken or
    empty JSON, a newer version, a wrong shape) is BadState: whether a rollback is pending is then unknown, so nothing
    runs until a person looks. Writes are atomic and durable (a temp file, fsynced, renamed over the old one, then the
    folder fsynced), so a kill or a power loss leaves the old journal or the new one, never half of one. Used only
    under the lock, so a temp file left by a killed write is removed on load."""

    def __init__(self, folder):
        self.folder = folder
        self.path = os.path.join(folder, JOURNAL)

    def load(self):
        try:
            for name in os.listdir(self.folder):
                if name.startswith(TEMP_PREFIX):
                    os.unlink(os.path.join(self.folder, name))
        except OSError:
            pass
        try:
            with open(self.path, encoding='utf-8') as f:
                text = f.read()
        except FileNotFoundError:
            return empty_journal()
        except (OSError, UnicodeDecodeError) as e:
            raise BadState(f'journal {self.path} cannot be read ({e})')
        try:
            data = json.loads(text)
        except ValueError:
            raise BadState(f'journal {self.path} is not JSON (empty or broken)')
        if not isinstance(data, dict) or type(data.get('version')) is not int:
            raise BadState(f'journal {self.path} has no version')
        if data['version'] != JOURNAL_VERSION:
            raise BadState(f'journal {self.path} is version {data["version"]}; this release reads {JOURNAL_VERSION}'
                           ' (a newer release wrote it: use that release)')
        journal = empty_journal()
        for key in ('last_good', 'good_before', 'run', 'pending_rollback'):
            journal[key] = data.get(key)
        pending = journal['pending_rollback']
        if pending is not None and not (isinstance(pending, dict) and isinstance(pending.get('version'), str) and 'to'
                                        in pending and (pending['to'] is None or isinstance(pending['to'], str))):
            raise BadState(f'journal {self.path}: pending_rollback has no version or no `to`')
        for key in ('last_good', 'good_before'):
            if journal[key] is not None and not isinstance(journal[key], str):
                raise BadState(f'journal {self.path}: {key} is not a version')
        run = journal['run']
        if run is not None and not (isinstance(run, dict) and not set(run) - RUN_KEYS
                                    and ('session' not in run or _is_session(run['session']))):
            raise BadState(f'journal {self.path}: run is not an object with a step\'s session')
        return journal

    def save(self, journal):
        """Raises SaveFailed on any OSError."""
        try:
            fd, tmp = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=self.folder)
        except OSError as e:
            raise SaveFailed(e, False) from e
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(journal, f, indent=1, sort_keys=True)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException as e:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            if isinstance(e, OSError):
                raise SaveFailed(e, False) from e
            raise
        try:
            _fsync_folder(self.folder)   # without it a power loss can lose the rename
        except OSError as e:
            raise SaveFailed(e, True) from e


# ------------------------------------------------------------------------------------------- a step's processes
#
# A step's processes are its session's (each step starts in a new session, and only setsid leaves one: GNU `timeout`,
# `set -m` and the like change the process group, not the session) and every process that carries the step's
# DEPLOY_STEP_ID (which a setsid'd helper keeps). A step is over only when none of them is left.

def boot_id():
    try:
        with open('/proc/sys/kernel/random/boot_id', encoding='ascii') as f:
            return f.read().strip()
    except OSError:
        return ''


def pid_namespace():
    """This process's PID namespace ('' when unknown): a runner restarted in a new container starts its pids again."""
    try:
        return os.readlink('/proc/self/ns/pid')
    except OSError:
        return ''


class Procs:
    """The live process table (/proc) and signals. The law test passes a fake one with the same methods."""

    clock = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)

    @staticmethod
    def info(pid):
        """(state, pgid, sid, start) of one process, or None when /proc does not show it."""
        try:
            with open(f'/proc/{pid}/stat', 'rb') as f:
                data = f.read()
            fields = data[data.rindex(b')') + 2:].split()   # field 3 (state) on; 5 pgrp, 6 session, 22 starttime
            return fields[0].decode('ascii', 'replace'), int(fields[2]), int(fields[3]), int(fields[19])
        except (OSError, ValueError, IndexError):
            return None

    def scan(self):
        """{pid: (state, pgid, sid, start)} of every process /proc shows."""
        found = {}
        try:
            names = os.listdir('/proc')
        except OSError:
            return found
        for name in names:
            if name.isdigit():
                info = self.info(int(name))
                if info is not None:
                    found[int(name)] = info
        return found

    @staticmethod
    def carries(pid, token):
        try:
            with open(f'/proc/{pid}/environ', 'rb') as f:
                return f'{STEP_ID_ENV}={token}'.encode() in f.read().split(b'\0')
        except OSError:
            return False

    @staticmethod
    def group_exists(pgid):
        """Whether the kernel has a process in group pgid (one /proc may hide, as another user's under hidepid)."""
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    @staticmethod
    def signal(pid, sig, still_ours):
        """Sends sig to pid only while still_ours(pid) holds, through a pidfd, so a pid reused after the check is
        never hit."""
        fd = None
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return
        except (AttributeError, OSError):
            pass   # no pidfd (an old kernel): a plain kill after the check
        try:
            if not still_ours(pid):
                return
            if fd is None:
                os.kill(pid, sig)
            else:
                signal.pidfd_send_signal(fd, sig)
        except (ProcessLookupError, PermissionError):
            pass
        finally:
            if fd is not None:
                os.close(fd)


def _ours(procs, step, pid, info, table):
    """Whether process pid (info from /proc) is the step's: in its session, or carrying its id. Its session counts
    only while the session's id is not another process's pid: a process whose pid is the session id but whose start
    time is not the leader's means the step's session is gone (the kernel reuses that number only then)."""
    if info is None or info[0] in 'ZXx':   # zombies run nothing
        return False
    if info[2] == step['sid']:
        leader = table.get(step['sid'])
        if leader is None or not step.get('start') or leader[3] == step['start']:
            return True
    return procs.carries(pid, step['id'])


def step_processes(procs, step):
    """The step's running processes ({pid: info}), and whether one the kernel has but /proc hides may be left."""
    table = procs.scan()
    live = {pid: info for pid, info in table.items() if _ours(procs, step, pid, info, table)}
    hidden = (not live and not any(info[1] == step['sid'] or info[2] == step['sid'] for info in table.values())
              and procs.group_exists(step['sid']))
    return live, hidden


def step_alive(procs, step):
    live, hidden = step_processes(procs, step)
    return bool(live) or hidden


def stop_step(procs, step):
    """SIGTERM (and SIGCONT, so a stopped process sees it) to every process of the step, and to each new one as it
    appears, SIGKILL to all of them after KILL_GRACE, and back only once none is left; StepStillRunning when one is
    still there KILL_WAIT after SIGKILL. Signals go to each process by pid (there is no kill of a session)."""
    def still_ours(pid):   # only the leader's entry of the table is needed
        return _ours(procs, step, pid, procs.info(pid), {step['sid']: procs.info(step['sid'])})

    sent = set()
    for sigs, seconds in (((signal.SIGTERM, signal.SIGCONT), KILL_GRACE), ((signal.SIGKILL,), KILL_WAIT)):
        end = procs.clock() + seconds
        while True:
            live, hidden = step_processes(procs, step)
            if not live and not hidden:
                return
            for pid in live:
                if sigs[0] == signal.SIGKILL or pid not in sent:
                    for sig in sigs:
                        procs.signal(pid, sig, still_ours)
                    sent.add(pid)
            if procs.clock() >= end:
                break
            procs.sleep(STOP_POLL)
    raise StepStillRunning(f'processes of session {step["sid"]} (or with its {STEP_ID_ENV}) are still there'
                           f' {KILL_WAIT:g} s after SIGKILL')


WAY_OUT = (f'check those processes (ps -s SID, and grep -l the {STEP_ID_ENV} in /proc/*/environ); stop them if they'
           ' are that step; when they are not, set "run" to null in the journal; then run again')


class ShellRunner:
    """Runs one adapter command as `bash -eo pipefail -c COMMAND` in the current folder, in a new session. The command
    waits behind a gate (a pipe) until `started(record)` has recorded the session in the journal, so no step runs
    unrecorded: if this tool dies first, the gate reads end-of-file and the command never starts. A step is over only
    when none of its processes is left. The session leader is not reaped before then, so its pid (the session's id)
    cannot be reused while the step is checked. No step's command ever gets the deploy lock's fd."""

    def __init__(self, lock_fd=None, procs=None):
        self.child = self.step = self.token = None
        self.lock_fd = lock_fd
        self.procs = Procs() if procs is None else procs

    def stop_child(self):
        """A signal to this tool: stops the running step (StepStillRunning when it will not end)."""
        child = self.child
        if child is None:
            return
        step = self.step
        if step is None or step['sid'] != child.pid:   # a signal just after the session started
            step = {'sid': child.pid, 'id': self.token, 'start': 0}
        stop_step(self.procs, step)
        child.wait()
        self.child = None

    def stop_earlier(self, record):
        """An earlier run's step whose session the journal recorded: stops it when it still runs. True when it did.
        StepStillRunning when processes of that session are there but none can be confirmed as that step (its leader
        is gone and none carries its id: they cleared their environment, or are another user's), or it will not
        end."""
        now_boot, now_ns = boot_id(), pid_namespace()
        if record['boot'] and now_boot and record['boot'] != now_boot:
            return False   # the machine restarted since: that step's processes are gone
        if record['ns'] and now_ns and record['ns'] != now_ns:
            return False   # another PID namespace (a restarted container): its pids say nothing here
        step = {'sid': record['sid'], 'id': record['id'], 'start': record['start']}
        live, hidden = step_processes(self.procs, step)
        if not live and not hidden:
            return False
        leader = live.get(step['sid'])
        confirmed = ((leader is not None and step['start'] and leader[2] == step['sid'] and leader[3] == step['start'])
                     or any(self.procs.carries(pid, step['id']) for pid in live))
        if not confirmed:
            raise StepStillRunning(f'processes of session {step["sid"]} of an earlier run\'s step are still there,'
                                   f' but its leader is gone and none of them carries that step\'s {STEP_ID_ENV}, so'
                                   f' they are not stopped from here: {WAY_OUT.replace("SID", str(step["sid"]))}')
        stop_step(self.procs, step)
        return True

    def _leader_exited(self, pid):
        try:
            info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)   # not reaped: pid stays taken
        except ChildProcessError:
            return True
        return info is not None

    def run(self, name, command, env, timeout, started=None, hold_lock=False):
        """(ok, why): why is one line when ok is False. `started(record)` runs after the session exists and before
        the command starts; when it raises, the command never runs. `hold_lock`: the session leader keeps the deploy
        lock open while the command runs (as its child, without the lock's fd), so a killed tool's rollback still
        holds it (for a rollback whose session the journal could not record); a service it starts never does."""
        token = self.token = secrets.token_hex(16)
        gate_r, gate_w = os.pipe()
        hold = hold_lock and self.lock_fd is not None
        gate = f'IFS= read -r -u {gate_r} go; exec {gate_r}<&-; [ "$go" = go ] || exit 125;'
        if hold:   # the leader waits for the command (a signal's trap runs after it) and keeps the lock till then
            gate += f' trap : TERM INT HUP; bash -eo pipefail -c "$1" {self.lock_fd}<&-; exit $?'
        else:
            gate += ' exec bash -eo pipefail -c "$1"'
        try:
            try:
                self.child = subprocess.Popen(['bash', '-c', gate, 'deploy-step', command],
                                              env=dict(env, **{STEP_ID_ENV: token}), start_new_session=True,
                                              pass_fds=(gate_r, self.lock_fd) if hold else (gate_r,))
            finally:
                os.close(gate_r)
            child = self.child
            info = self.procs.info(child.pid)
            self.step = {'sid': child.pid, 'id': token, 'start': info[3] if info else 0}
            try:
                if started is not None:
                    started({'sid': child.pid, 'id': token, 'boot': boot_id(), 'ns': pid_namespace(),
                             'start': self.step['start']})
            except BaseException:
                os.close(gate_w)
                gate_w = None
                child.wait()   # the gate reads end-of-file and exits 125: the command never ran
                self.child = None
                raise
            try:
                os.write(gate_w, b'go\n')
            except BrokenPipeError:
                pass
        finally:
            if gate_w is not None:
                os.close(gate_w)
        end = None if timeout is None else time.monotonic() + timeout
        while not self._leader_exited(child.pid):
            if end is not None and time.monotonic() >= end:
                stop_step(self.procs, self.step)
                child.wait()
                self.child = None
                return False, f'{name} ran over its timeout of {timeout} s and was stopped'
            time.sleep(POLL)
        left = step_alive(self.procs, self.step)
        if left:
            stop_step(self.procs, self.step)
        code = child.wait()
        self.child = None
        if code == 0:
            why = ''
        elif code < 0:
            why = f'{name} was ended by signal {-code}'
        else:
            why = f'{name} exited {code}'
        if left:
            return False, (f'{why or name + " exited 0"} and left processes running (in its session, or with its'
                           f' {STEP_ID_ENV}); they were stopped')
        return code == 0, why


# ---------------------------------------------------------------------------------------------------------- deploy

class Deployer:
    """The flow and the journal rules. `runner` (run / stop_earlier, as ShellRunner) and `store` (load / save) are
    injected, so the law test plays the same code with fake steps, kills and failed writes."""

    def __init__(self, config, store, runner, log=print, now=time.time, base_env=None):
        self.config, self.store, self.runner, self.log, self.now = config, store, runner, log, now
        self.base_env = dict(os.environ if base_env is None else base_env)
        self.disk = None     # the journal as the next run would read it
        self.rolled = None   # (ok, why) of a rollback that ran after the last write that took effect

    # --- the journal
    def _load(self):
        journal = self.store.load()
        self.disk = copy.deepcopy(journal)
        return journal

    def _save(self, journal):
        try:
            self.store.save(journal)
        except SaveFailed as e:
            if e.replaced:
                self.disk, self.rolled = copy.deepcopy(journal), None
            raise JournalFailed(e.error)
        self.disk, self.rolled = copy.deepcopy(journal), None

    # --- steps
    def _env(self, step, version, previous, reason=''):
        env = dict(self.base_env)
        env.update(DEPLOY_STEP=step, DEPLOY_VERSION=version, DEPLOY_PREVIOUS=previous or '',
                   DEPLOY_STATE_DIR=self.store.folder, DEPLOY_REASON=reason)
        return env

    def _step(self, journal, name, version, previous, reason=''):
        """Runs the step once the journal (with any pending rollback) records it and its session."""
        journal['run'] = {'version': version, 'step': name, 'since': int(self.now())}
        self.log(f'deploy: {name} {version}' + (f' ({reason})' if reason else ''))

        def started(record):
            journal['run']['session'] = record
            self._save(journal)

        return self.runner.run(name, self.config['steps'][name], self._env(name, version, previous, reason),
                               self.config['timeouts'].get(name), started)

    @staticmethod
    def _reason(pending):
        reason = pending.get('reason') or ''
        if pending.get('rollback_failed'):
            reason = f'{reason}; the rollback failed: {pending["rollback_failed"]}'.lstrip('; ')
        return reason

    @staticmethod
    def _after_rollback(journal, ok, why):
        pending = journal['pending_rollback']
        journal['run'] = None
        if not ok:
            pending['rollback_failed'] = why
            return
        if pending['to'] != journal['last_good']:   # a failed redeploy of last_good went back to the one before
            journal['last_good'], journal['good_before'] = pending['to'], None
        journal['pending_rollback'] = None

    def _rollback(self, journal):
        """Runs the pending rollback (back to its `to`). (True, '') when it passed (the mark is then cleared)."""
        pending = journal['pending_rollback']
        ok, why = self._step(journal, 'rollback', pending['version'], pending['to'], self._reason(pending))
        self.rolled = (ok, why)
        self._after_rollback(journal, ok, why)
        self._save(journal)
        return ok, why

    def _settle(self, journal):
        """What a run that ended without clearing its journal left: its step's processes are stopped if they still
        runs, then a pending rollback is run first. Returns None when nothing is left, else a result that stops this
        run."""
        left = journal['run']
        if left is not None and left.get('session') and self.runner.stop_earlier(left['session']):
            self.log(f'deploy: an earlier run\'s {left.get("step")} of {left.get("version")} was still running; its'
                     ' processes were stopped')
        if left is not None and left.get('step') == 'tag':
            self.log(f'deploy: an earlier run was stopped while it tagged {left.get("version")}; its smoke test had'
                     ' passed, so it stays live; tag it by hand if the tag is missing')
        journal['run'] = None
        pending = journal['pending_rollback']
        if pending is None:
            return None
        self.log(f'deploy: rolling back {pending["version"]} first: {pending.get("reason") or "an earlier run"}')
        ok, why = self._rollback(journal)
        if ok:
            return None
        return result('rollback-failed', pending['version'],
                      f'the pending rollback of {pending["version"]} failed again ({why}); nothing new was deployed',
                      EXIT_FAILED)

    # --- the two verbs
    def recover(self):
        return self._guarded(self._recover, '')

    def run(self, version):
        return self._guarded(lambda: self._run(version), version)

    def _guarded(self, body, version):
        try:
            try:
                return body()
            except JournalFailed as e:
                return self._journal_failed(e.error, version)
        except StepStillRunning as e:
            return result('step-running', version,
                          f'{e}; nothing more ran, and a rollback that is pending stays pending', EXIT_RUNNING)

    def _recover(self):
        journal = self._load()
        pending = journal['pending_rollback']
        stopped = self._settle(journal)
        if stopped is not None:
            return stopped
        if pending is not None:
            return result('rolled-back', pending['version'], f'rolled back {pending["version"]}', 0)
        self._save(journal)
        return result('nothing', journal['last_good'] or '', 'no rollback was pending', 0)

    def _run(self, version):
        journal = self._load()
        stopped = self._settle(journal)
        if stopped is not None:
            return stopped
        previous = journal['last_good']
        # Where a rollback goes back to: the last good version, or, for a redeploy of it, the good one before it.
        to = journal['good_before'] if version == previous else previous
        for name in FLOW:
            if name not in self.config['steps']:
                continue
            if name in CHANGES_LIVE:
                # Saved (by _step, before the command starts): a kill from here on leaves this rollback pending.
                journal['pending_rollback'] = {'version': version, 'to': to,
                                               'reason': f'a run was stopped during {name} of {version}'}
            ok, why = self._step(journal, name, version, previous)
            if ok:
                if name == 'smoke':
                    if version != journal['last_good']:
                        journal['good_before'], journal['last_good'] = journal['last_good'], version
                    journal['pending_rollback'] = None
                    self._save(journal)
                continue
            if name in CHANGES_LIVE:
                journal['pending_rollback']['reason'] = f'{name} of {version} failed: {why}'
                rolled, rwhy = self._rollback(journal)
                where = to or ('nothing (first deploy)' if previous is None
                               else f'nothing (no version before {previous} passed its smoke test)')
                if rolled:
                    return result('rolled-back', version, f'{why}; rolled back to {where}', EXIT_FAILED)
                return result('rollback-failed', version,
                              f'{why}; the rollback failed too ({rwhy}); the next run tries the rollback again first',
                              EXIT_FAILED)
            journal['run'] = None
            self._save(journal)
            if name == 'build':
                return result('build-failed', version, f'{why}; the live system was not changed', EXIT_FAILED)
            return result('tag-failed', version, f'{why}; {version} passed its smoke test and stays live', EXIT_FAILED)
        journal['run'] = None
        self._save(journal)
        return result('deployed', version, f'{version} is live and passed its smoke test', 0)

    def _journal_failed(self, error, version):
        """A journal write failed. The journal on disk is what the next run acts on, so when it has a rollback
        pending that has not run since, it runs now (its session leader holds the lock, in case its session cannot
        be recorded either); then one more write is tried. Exit 74."""
        known = copy.deepcopy(self.disk)
        pending = known['pending_rollback']
        head = f'the journal in {self.store.folder} cannot be written ({error})'
        if pending is None:
            return result('journal-failed', version, f'{head}; no rollback is pending, nothing more ran', EXIT_JOURNAL)
        if self.rolled is None:
            self.log(f'deploy: {head}; rolling back {pending["version"]} now')
            known['run'] = {'version': pending['version'], 'step': 'rollback', 'since': int(self.now())}

            def started(record):
                known['run']['session'] = record
                try:
                    self.store.save(known)
                except SaveFailed:
                    pass

            ok, why = self.runner.run('rollback', self.config['steps']['rollback'],
                                      self._env('rollback', pending['version'], pending['to'], self._reason(pending)),
                                      self.config['timeouts'].get('rollback'), started, hold_lock=True)
        else:
            ok, why = self.rolled
        self._after_rollback(known, ok, why)
        try:
            self.store.save(known)
            saved = 'the journal was written after it'
        except SaveFailed:
            saved = 'the journal still says it is pending, so the next run runs it again'
        what = 'passed' if ok else f'failed ({why})'
        return result('journal-failed', pending['version'],
                      f'{head}; the rollback of {pending["version"]} to {pending["to"] or "nothing"} {what}; {saved}',
                      EXIT_JOURNAL)


def result(kind, version, reason, code):
    return {'result': kind, 'version': version, 'reason': reason, 'code': code}


# ------------------------------------------------------------------------------------------------------------- cli

def write_outputs(res):
    path = os.environ.get('GITHUB_OUTPUT')
    if not path:
        return
    with open(path, 'a', encoding='utf-8') as f:
        for key in ('result', 'version', 'reason'):
            value = ' '.join(str(res.get(key, '')).split())
            f.write(f'{key}={value}\n')


def take_lock(folder):
    """The flock that keeps two deploys of one state folder apart; None when another run holds it. The session
    leader of a rollback whose session the journal could not record keeps it (ShellRunner hold_lock)."""
    fd = os.open(os.path.join(folder, LOCK), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def parse(argv):
    if not argv or argv[0] not in ('run', 'recover'):
        raise Usage('the first argument is run or recover')
    opts = {'verb': argv[0], 'github_output': False}
    args = list(argv[1:])
    while args:
        arg = args.pop(0)
        if arg == '--github-output':
            opts['github_output'] = True
        elif arg in ('--config', '--state-dir', '--version'):
            if not args:
                raise Usage(f'{arg} needs a value')
            opts[arg[2:].replace('-', '_')] = args.pop(0)
        else:
            raise Usage(f'unknown argument {arg!r}')
    for need in ('config', 'state_dir'):
        if not opts.get(need):
            raise Usage(f'--{need.replace("_", "-")} is required')
    if opts['verb'] == 'run':
        check_version(opts.get('version'))
    elif opts.get('version'):
        raise Usage('recover takes no --version')
    return opts


def _ignore_stop_signals():
    for sig in STOP_SIGNALS:
        signal.signal(sig, signal.SIG_IGN)


def main(argv):
    outputs = '--github-output' in argv   # also for bad inputs: the step's result output says bad-input
    try:
        opts = parse(argv)
        config = load_config(opts['config'])
        folder = opts['state_dir']
        try:
            os.makedirs(folder, exist_ok=True)
            lock = take_lock(folder)
        except OSError as e:
            raise BadState(f'state folder {folder} cannot be used ({e})')
        if lock is None:
            res = result('busy', opts.get('version') or '', f'another deploy holds {os.path.join(folder, LOCK)} (or'
                         ' a rollback it ran while its journal could not be written still runs)', EXIT_BUSY)
        else:
            runner = ShellRunner(lock)

            def on_signal(signum, _frame):
                _ignore_stop_signals()   # one stop: the next signal must not cut the stopping short
                raise Stopped(signum)

            deployer = Deployer(config, Store(folder), runner)
            res = None
            try:
                for sig in STOP_SIGNALS:
                    signal.signal(sig, on_signal)
                res = deployer.recover() if opts['verb'] == 'recover' else deployer.run(opts['version'])
                _ignore_stop_signals()   # the result is printed and written whole
            except Stopped as s:
                _ignore_stop_signals()
                if res is None:   # else it came after the run had ended: that result stands
                    note = 'any rollback it needs is pending and runs first on the next run (or recover)'
                    try:
                        runner.stop_child()
                    except StepStillRunning as e:
                        note = f'its step did not end ({e}); the next run stops it before anything runs; {note}'
                    res = result('interrupted', opts.get('version') or '',
                                 f'signal {s.signum} stopped the run; {note}', 128 + s.signum)
    except Usage as e:
        res = result('bad-input', '', str(e), EXIT_USAGE)
    except BadState as e:
        res = result('bad-state', '', f'{e}; nothing ran', EXIT_STATE)
    line = f'deploy: {res["result"]}: {res["reason"]}'
    if res['code'] == 0:
        print(line, flush=True)
    else:
        print(f'::error::{line}', flush=True)
    if outputs:
        write_outputs(res)
    return res['code']


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
