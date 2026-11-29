#!/usr/bin/env python3
"""deploy: the general deploy flow (build, migrate, install, smoke test, tag), where a project gives only its adapter
commands. A failed migrate, install or smoke test always runs the project's rollback; a run killed after it began to
change the live system leaves a pending rollback in its journal, and the next run (or `recover`) runs it before it
does anything else. Standard library only. Usage: README.md next to this file.

  python3 -I deploy.py run --config FILE --state-dir DIR --version V [--github-output]
  python3 -I deploy.py recover --config FILE --state-dir DIR [--github-output]

Exit codes: 0 deployed (for recover: the pending rollback passed, or none was pending); 1 a step failed (the result says which and what
was rolled back); 2 bad config or inputs; 71 the journal cannot be used (nothing ran); 75 another deploy holds the
lock (nothing ran); 128+N a signal N stopped the run (its rollback is left pending).
"""
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

JOURNAL_VERSION = 1
CONFIG_VERSION = 1
JOURNAL, LOCK = 'deploy.json', 'deploy.lock'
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
# A step that outlives its timeout, or a run that is stopped, gets SIGTERM, then SIGKILL this many seconds later.
try:
    KILL_GRACE = min(max(float(os.environ.get('FORK_CI_DEPLOY_KILL_GRACE', '30')), 0.1), 30.0)   # shorter in tests
except ValueError:
    KILL_GRACE = 30.0

EXIT_FAILED, EXIT_USAGE, EXIT_STATE, EXIT_BUSY = 1, 2, 71, 75


class Usage(Exception):
    """Bad config or inputs: exit 2, nothing ran."""


class BadState(Exception):
    """The journal cannot be read or is from a newer release: exit 71, nothing ran."""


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
    if raw.get('version') != CONFIG_VERSION:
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
    return {'version': JOURNAL_VERSION, 'last_good': None, 'run': None, 'pending_rollback': None}


class Store:
    """The journal in the state folder. A missing file is a first deploy. Anything else it cannot read (broken or
    empty JSON, a newer version, a wrong shape) is BadState: whether a rollback is pending is then unknown, so nothing
    runs until a person looks. Writes are atomic (a temp file renamed over the old one), so a kill leaves the old
    journal or the new one, never half of one."""

    def __init__(self, folder):
        self.folder = folder
        self.path = os.path.join(folder, JOURNAL)

    def load(self):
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
        if not isinstance(data, dict) or not isinstance(data.get('version'), int):
            raise BadState(f'journal {self.path} has no version')
        if data['version'] != JOURNAL_VERSION:
            raise BadState(f'journal {self.path} is version {data["version"]}; this release reads {JOURNAL_VERSION}'
                           ' (a newer release wrote it: use that release)')
        journal = empty_journal()
        for key in ('last_good', 'run', 'pending_rollback'):
            journal[key] = data.get(key)
        pending = journal['pending_rollback']
        if pending is not None and not (isinstance(pending, dict) and isinstance(pending.get('version'), str)):
            raise BadState(f'journal {self.path}: pending_rollback has no version')
        if journal['last_good'] is not None and not isinstance(journal['last_good'], str):
            raise BadState(f'journal {self.path}: last_good is not a version')
        if journal['run'] is not None and not isinstance(journal['run'], dict):
            raise BadState(f'journal {self.path}: run is not an object')
        return journal

    def save(self, journal):
        fd, tmp = tempfile.mkstemp(prefix='.deploy.', dir=self.folder)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(journal, f, indent=1, sort_keys=True)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


# ----------------------------------------------------------------------------------------------------------- steps

class ShellRunner:
    """Runs one adapter command: `bash -eo pipefail -c COMMAND` in the current folder, in its own process group. A
    timeout, or a signal to this tool, stops the whole group (SIGTERM, then SIGKILL after KILL_GRACE)."""

    def __init__(self):
        self.child = None

    def stop_child(self):
        child = self.child
        if child is None or child.poll() is not None:
            return
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            child.wait(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()

    def __call__(self, name, command, env, timeout):
        """(ok, why): why is one line when ok is False."""
        self.child = subprocess.Popen(['bash', '-eo', 'pipefail', '-c', command], env=env, start_new_session=True)
        try:
            code = self.child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.stop_child()
            return False, f'{name} ran over its timeout of {timeout} s and was stopped'
        finally:
            if self.child.poll() is not None:
                self.child = None
        if code == 0:
            return True, ''
        if code < 0:
            return False, f'{name} was ended by signal {-code}'
        return False, f'{name} exited {code}'


# ---------------------------------------------------------------------------------------------------------- deploy

class Deployer:
    """The flow and the journal rules. `runner(name, command, env, timeout) -> (ok, why)` and `store` are injected,
    so the law test plays the same code with fake steps and kills."""

    def __init__(self, config, store, runner, log=print, now=time.time, base_env=None):
        self.config, self.store, self.runner, self.log, self.now = config, store, runner, log, now
        self.base_env = dict(os.environ if base_env is None else base_env)

    def _env(self, step, version, previous, reason=''):
        env = dict(self.base_env)
        env.update(DEPLOY_STEP=step, DEPLOY_VERSION=version, DEPLOY_PREVIOUS=previous or '',
                   DEPLOY_STATE_DIR=self.store.folder, DEPLOY_REASON=reason)
        return env

    def _step(self, journal, name, version, reason='', previous=None):
        """Records the step in the journal (with any pending rollback), then runs it. A rollback's DEPLOY_PREVIOUS is
        the last version that passed its smoke test (what to go back to)."""
        journal['run'] = {'version': version, 'step': name, 'since': int(self.now())}
        self.store.save(journal)
        self.log(f'deploy: {name} {version}' + (f' ({reason})' if reason else ''))
        if name == 'rollback':
            previous = journal['last_good']
        return self.runner(name, self.config['steps'][name], self._env(name, version, previous, reason),
                           self.config['timeouts'].get(name))

    def _rollback(self, journal):
        """Runs the pending rollback. True when it passed (the pending mark is then cleared)."""
        pending = journal['pending_rollback']
        reason = pending.get('reason') or ''
        if pending.get('rollback_failed'):
            reason = f'{reason}; the rollback failed: {pending["rollback_failed"]}'.lstrip('; ')
        ok, why = self._step(journal, 'rollback', pending['version'], reason)
        if not ok:
            pending['rollback_failed'] = why
            journal['run'] = None
            self.store.save(journal)
            return False, why
        journal['pending_rollback'] = None
        journal['run'] = None
        self.store.save(journal)
        return True, ''

    def _settle(self, journal):
        """What a run that ended without clearing its journal left: a pending rollback is run first. Returns None when
        nothing is left, else a result dict that stops this run."""
        left = journal['run']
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

    def recover(self):
        journal = self.store.load()
        pending = journal['pending_rollback']
        stopped = self._settle(journal)
        if stopped is not None:
            return stopped
        if pending is not None:
            return result('rolled-back', pending['version'], f'rolled back {pending["version"]}', 0)
        self.store.save(journal)
        return result('nothing', journal['last_good'] or '', 'no rollback was pending', 0)

    def run(self, version):
        journal = self.store.load()
        stopped = self._settle(journal)
        if stopped is not None:
            return stopped
        previous = journal['last_good']
        for name in FLOW:
            if name not in self.config['steps']:
                continue
            if name in CHANGES_LIVE:
                # Saved by _step before the command starts: a kill from here on leaves this rollback pending.
                journal['pending_rollback'] = {'version': version,
                                               'reason': f'a run was stopped during {name} of {version}'}
            ok, why = self._step(journal, name, version, previous=previous)
            if ok:
                if name == 'smoke':
                    journal['last_good'] = version
                    journal['pending_rollback'] = None
                    self.store.save(journal)
                continue
            if name in CHANGES_LIVE:
                journal['pending_rollback']['reason'] = f'{name} of {version} failed: {why}'
                rolled, rwhy = self._rollback(journal)
                if rolled:
                    return result('rolled-back', version, f'{why}; rolled back to {previous or "nothing (first deploy)"}',
                                  EXIT_FAILED)
                return result('rollback-failed', version,
                              f'{why}; the rollback failed too ({rwhy}); the next run tries the rollback again first',
                              EXIT_FAILED)
            journal['run'] = None
            self.store.save(journal)
            if name == 'build':
                return result('build-failed', version, f'{why}; the live system was not changed', EXIT_FAILED)
            return result('tag-failed', version, f'{why}; {version} passed its smoke test and stays live', EXIT_FAILED)
        journal['run'] = None
        self.store.save(journal)
        return result('deployed', version, f'{version} is live and passed its smoke test', 0)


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
    """The flock that keeps two deploys of one state folder apart; None when another run holds it."""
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
            res = result('busy', opts.get('version') or '', f'another deploy holds {os.path.join(folder, LOCK)}',
                         EXIT_BUSY)
        else:
            runner = ShellRunner()

            def on_signal(signum, _frame):
                raise Stopped(signum)

            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, on_signal)
            deployer = Deployer(config, Store(folder), runner)
            try:
                res = deployer.recover() if opts['verb'] == 'recover' else deployer.run(opts['version'])
            except Stopped as s:
                for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                    signal.signal(sig, signal.SIG_IGN)
                runner.stop_child()
                res = result('interrupted', opts.get('version') or '',
                             f'signal {s.signum} stopped the run; a rollback it needs is pending and runs first on the'
                             ' next run (or recover)', 128 + s.signum)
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
