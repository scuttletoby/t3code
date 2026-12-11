"""The adapter's steps (docs/fork/playtest.md): claim, renew, push, release; status for people and agents; supervise,
which claim and push start and nobody else runs. Exit 0: done; 10: busy or refused; anything else: failed."""
import argparse, json, os, secrets, signal, subprocess, sys, time

from . import config, procs, state

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_REFUSED = 0, 1, 2, 10
KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
BIN = os.path.join(KIT_DIR, 'bin', 'playtest-web')
POLL_SECONDS = 2.0
LOG_MAX_BYTES = 1 << 20
TARGET_FORM = 'letters, digits, ".", "_", "-"'

USAGE = """playtest-web claim|renew|push|release --project NAME     (steps T3 runs: docs/fork/playtest.md)
playtest-web status --project NAME                           (the project's claims on this machine)

A general playtest adapter for web projects: claim starts the project's dev server on the session's worktree, on a
free port of the project's range, in its own session; push checks the claim and starts the server again if it
stopped; renew moves the claim's expiry; release stops the server and frees the port. The project's facts are in
/etc/fork-kit/playtest-web/NAME.json (fork-kit/playtest-web/README.md)."""


class Refused(Exception):
    pass


class Failed(Exception):
    pass


def say(msg):
    print(msg, flush=True)


def url(rec):
    return f'http://localhost:{rec["port"]}/'


def running(rec):
    return procs.is_alive(rec['pid'], rec['mark'])


def session_of(env):
    s = env.get('T3_PLAYTEST_SESSION', '')
    if not state.SESSION.match(s):
        raise Failed(f'T3_PLAYTEST_SESSION is {s!r}, not a session id: this step is run by T3 (docs/fork/playtest.md)')
    return s


def worktree_of(env):
    w = env.get('T3_PLAYTEST_WORKTREE', '')
    if not os.path.isabs(w) or not os.path.isdir(w):
        raise Failed(f'T3_PLAYTEST_WORKTREE is {w!r}, not a folder')
    return os.path.realpath(w)


def log_tail(store, session, n=2000):
    try:
        with open(store.log(session), 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - n))
            return f.read().decode('utf-8', 'replace').strip()
    except OSError:
        return ''


def sweep_expired(store, own, now):
    """Claims of other sessions past their expiry: the target ends them (their supervisor normally has already)."""
    for rec in store.all():
        if rec['session'] != own and rec['expires'] < now:
            if procs.stop(rec['mark']):
                store.remove(rec['session'])
                say(f'ended the expired claim of {rec["session"]} (port {rec["port"]})')


def pick_port(project, own, env, keep=None):
    """Under the project's lock and the ports lock (state.ports_lock): a port of the range that no claim of any
    project on this machine names and nothing listens on."""
    used = state.ports_in_use(env, project.name, own)
    ports = range(project.ports[0], project.ports[1] + 1)
    for port in ([keep] if keep in ports else []) + list(ports):
        if port not in used and procs.port_free(port):
            return port
    return None


def start(store, project, rec, env):
    """Under the lock: a new mark in the record, then the supervisor (its own session), which starts the server.

    The supervisor runs with the step's environment (and the mark), so its state folder is the step's whatever the
    env file says; the server's environment (the step's, the env file's, PORT and the mark) reaches the supervisor on
    its stdin, never on a command line or in a file."""
    app_env = dict(env)
    app_env.update(project.env(rec['worktree']))
    rec.update(mark=secrets.token_hex(16), pid=None, exited=None, started=time.time())
    app_env.update({'PORT': str(rec['port']), procs.MARK: rec['mark']})
    store.write(rec)
    log = store.log(rec['session'])
    if os.path.exists(log) and os.path.getsize(log) > LOG_MAX_BYTES:
        os.truncate(log, 0)
    with open(log, 'ab') as out:
        p = subprocess.Popen([sys.executable, '-I', '-B', BIN, 'supervise', '--project', project.name,
                              '--session', rec['session'], '--mark', rec['mark'], '--', *project.argv(rec['port'])],
                             cwd=rec['worktree'], env=dict(env, **{procs.MARK: rec['mark']}), stdin=subprocess.PIPE,
                             stdout=out, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    rec['pid'] = p.pid
    store.write(rec)
    try:
        with p.stdin:
            p.stdin.write(json.dumps(app_env).encode())
    except OSError:              # it ended already: wait_ready says so, with its log
        pass
    p.returncode = 0             # it outlives this step: never waited for here (no "still running" warning)
    return rec


def end_start(store, session, mark):
    """A start that failed its checks: its processes stop now; the record stays for the release T3 runs."""
    with store.lock():
        rec = store.read(session)
        if rec is not None and rec['mark'] == mark:
            procs.stop(mark)


def wait_ready(store, project, session, mark):
    """Outside the lock: a process of the claim listens on its port, only on this machine's loopback and with no
    other program on the port; or the reason it does not. Another program that took the port after the pick never
    counts as the server; a server that listens on every address is stopped."""
    end = time.monotonic() + project.ready_seconds
    while True:
        rec = store.read(session)
        if rec is None or rec['mark'] != mark:
            raise Failed('the claim ended while its server started (a release ran)')
        ours, others = procs.listeners(rec['port'], mark)
        if ours:
            wide = sorted({str(a) for a in ours if not procs.loopback(a)})
            if wide:
                end_start(store, session, mark)
                raise Failed(f'the dev server listens on port {rec["port"]} of {", ".join(wide)}, not only on '
                             'loopback (127.0.0.1, ::1), so other machines could reach it; it is stopped. Give its '
                             'command the option that makes it listen on 127.0.0.1 (README.md, Opening it)')
            if others:
                end_start(store, session, mark)
                raise Failed(f'another program also listens on port {rec["port"]} '
                             f'({", ".join(sorted({str(a) for a in others}))}), so a browser could reach either; '
                             'the dev server is stopped')
            return rec
        if rec['exited'] is not None or (rec['pid'] and not running(rec)):
            raise Failed(f'the dev server stopped (exit {rec["exited"]}) before it answered on port '
                         f'{rec["port"]}; its log ends:\n{log_tail(store, session)}')
        if time.monotonic() >= end:
            raise Failed(f'the dev server did not answer on port {rec["port"]} within {project.ready_seconds}s '
                         f'(readySeconds); its log ends:\n{log_tail(store, session)}')
        time.sleep(0.2)


def claim(project, store, env):
    session, worktree = session_of(env), worktree_of(env)
    target = env.get('T3_PLAYTEST_TARGET', '')
    if project.targets is not None and target not in project.targets:
        raise Refused(f'target {target!r} is not one of this project\'s ({", ".join(project.targets)})')
    now = time.time()
    with store.lock():
        sweep_expired(store, session, now)
        rec = store.read(session)
        live = rec is not None and rec['expires'] >= now                # an expired one is over: a new claim
        if live and rec['worktree'] is not None and rec['worktree'] != worktree:
            raise Refused(f'{session}\'s claim is for {rec["worktree"]}, not {worktree}')
        if live and running(rec):
            say(f'{session} already holds {url(rec)}: nothing changed')
            return EXIT_OK
        if rec is not None and not procs.stop(rec['mark']):     # a claim that stopped half-way, a dead server
            raise Failed(f'the dev server of {session}\'s earlier start did not stop after TERM and KILL; the claim '
                         'keeps its mark so a release finds it: release, then claim again')
        with state.ports_lock(env):
            port = pick_port(project, session, env, keep=rec['port'] if live else None)
            if port is None:
                raise Refused(f'busy: every port from {project.ports[0]} to {project.ports[1]} is in use by another '
                              'playtest or program')
            rec = {'version': 1, 'session': session, 'target': target, 'worktree': worktree, 'port': port,
                   'since': rec['since'] if live and rec['since'] else now,
                   'expires': now + project.lease_minutes * 60}
            rec = start(store, project, rec, env)
    rec = wait_ready(store, project, session, rec['mark'])
    say(f'claimed: {project.name} dev server on {url(rec)} for {session}, worktree {worktree}')
    say(f'url: {url(rec)}')
    return EXIT_OK


def renew(project, store, env):
    session, now = session_of(env), time.time()
    with store.lock():
        rec = store.read(session)
        if rec is None:
            raise Refused(f'{session} holds no claim (it was released, or it expired)')
        if rec['expires'] < now:
            if not procs.stop(rec['mark']):
                raise Failed(f'{session}\'s claim expired and its dev server did not stop after TERM and KILL; the '
                             'claim is kept so a release finds it')
            store.remove(session)
            raise Refused(f'{session}\'s claim expired; its server is stopped and port {rec["port"]} is free')
        rec['expires'] = max(rec['expires'], now + project.lease_minutes * 60)
        store.write(rec)
    left = (rec['expires'] - now) / 60
    if running(rec):
        say(f'renewed: {url(rec)} for {session}, {left:.0f} minutes left')
    else:
        say(f'renewed: {session} keeps port {rec["port"]} for {left:.0f} minutes, but its dev server is not running '
            f'(exit {rec.get("exited")}); the next push starts it again')
    return EXIT_OK


def push(project, store, env):
    session, worktree = session_of(env), worktree_of(env)
    with store.lock():
        rec = store.read(session)
        if rec is None or rec['expires'] < time.time():
            raise Refused(f'{session} holds no claim: start a new session')
        if rec['worktree'] != worktree:
            raise Refused(f'{session}\'s claim is for {rec["worktree"]}, not {worktree}')
        if running(rec):
            say(f'round {env.get("T3_PLAYTEST_ROUND", "?")}: the dev server reloads the worktree itself')
            say(f'url: {url(rec)}')
            return EXIT_OK
        if not procs.stop(rec['mark']):
            raise Failed(f'the dev server of {session} had stopped half-way and what is left did not stop after TERM '
                         'and KILL; the claim keeps its mark so a release finds it')
        with state.ports_lock(env):
            port = pick_port(project, session, env, keep=rec['port'])
            if port is None:
                raise Failed(f'the dev server had stopped, and no port from {project.ports[0]} to '
                             f'{project.ports[1]} is free to start it again')
            rec['port'] = port
            rec = start(store, project, rec, env)
    rec = wait_ready(store, project, session, rec['mark'])
    say(f'round {env.get("T3_PLAYTEST_ROUND", "?")}: the dev server had stopped; started it again')
    say(f'url: {url(rec)}')
    return EXIT_OK


def release(project, store, env):
    session = session_of(env)
    with store.lock():
        rec = store.read(session)
        if rec is None:
            say(f'{session} holds no claim: nothing to release')
            return EXIT_OK
        if not procs.stop(rec.get('mark')):
            raise Failed(f'the dev server of {session} did not stop after TERM and KILL; try again')
        store.remove(session)
    say(f'released: {session}\'s dev server is stopped and port {rec.get("port")} is free')
    return EXIT_OK


def status(project, store, env):
    recs, now = store.all(), time.time()
    if not recs:
        say(f'{project.name}: no claims')
    for rec in recs:
        how = 'running' if running(rec) else f'not running (exit {rec["exited"]})'
        say(f'{rec["session"]} {rec["target"]} {url(rec)} {how}, {(rec["expires"] - now) / 60:.0f} '
            f'minutes left, worktree {rec["worktree"]}')
    return EXIT_OK


def _with_parent():
    """For the server's process, before it runs: TERM when the supervisor ends, so a supervisor killed (and with it
    the claim's lease) never leaves the server running with nobody to stop it. None where prctl is not to be had."""
    try:
        import ctypes
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except (ImportError, OSError, AttributeError):
        return None
    parent = os.getpid()

    def preexec():
        prctl(1, signal.SIGTERM)                                 # PR_SET_PDEATHSIG
        if os.getppid() != parent:                               # it ended before that line
            os.kill(os.getpid(), signal.SIGTERM)
    return preexec


def supervise(project_name, session, mark, argv, env, app_env=None):
    """Runs in its own session for as long as the claim: starts the server (with `app_env`, the environment the step
    gave it; its own `env` names the state folder), stops it when the claim is released, taken over by a new start,
    or past its expiry (with nobody to renew it), and records the server's exit. An end whose stop did not work keeps
    the record and is tried again at the next look."""
    store = state.Store(env, project_name)
    with store.lock():
        rec = store.read(session)
        if rec is None or rec['mark'] != mark:
            return EXIT_OK                                       # released (or started again) before it began
        if rec['pid'] != os.getpid():                            # the claim stopped before it wrote the pid
            rec['pid'] = os.getpid()
            store.write(rec)
        child = None
        if rec['expires'] >= time.time() and rec['worktree']:   # never a server for a claim already over
            child = subprocess.Popen(argv, cwd=rec['worktree'], env=env if app_env is None else app_env,
                                     stdin=subprocess.DEVNULL, preexec_fn=_with_parent())
    while True:
        code = child.poll() if child else None
        try:
            with store.lock(seconds=POLL_SECONDS):
                rec = store.read(session)
                if rec is None or rec['mark'] != mark:
                    if procs.stop(mark):
                        return EXIT_OK
                elif rec['expires'] < time.time():
                    if procs.stop(mark):
                        store.remove(session)
                        print(f'playtest-web: {session}\'s claim expired; server stopped', flush=True)
                        return EXIT_OK
                    print(f'playtest-web: {session}\'s claim expired; its server did not stop yet, trying again',
                          flush=True)
                elif child is None or code is not None:
                    procs.stop(mark)                             # whatever the server left behind
                    rec['exited'] = 127 if child is None else code
                    store.write(rec)
                    print(f'playtest-web: the dev server exited ({rec["exited"]})' if child else
                          'playtest-web: the claim names no worktree; no server started', flush=True)
                    return EXIT_OK
        except state.Busy:
            pass
        time.sleep(POLL_SECONDS)


def main(argv, env=None):
    env = dict(os.environ if env is None else env)
    command = []
    if '--' in argv:                                             # supervise only: the server's command after --
        at = argv.index('--')
        argv, command = argv[:at], argv[at + 1:]
    p = argparse.ArgumentParser(prog='playtest-web', usage=USAGE, add_help=False)
    p.add_argument('step', nargs='?')
    p.add_argument('--project')
    p.add_argument('--session')
    p.add_argument('--mark')
    p.add_argument('-h', '--help', action='store_true')
    a, extra = p.parse_known_args(argv)
    if a.help or a.step is None:
        print(USAGE)
        return EXIT_OK if a.help else EXIT_USAGE
    steps = {'claim': claim, 'renew': renew, 'push': push, 'release': release, 'status': status}
    if extra or (a.step not in steps and a.step != 'supervise') or (command and a.step != 'supervise'):
        print(f'playtest-web: unknown step or argument: {" ".join(argv + command)}\n\n{USAGE}', file=sys.stderr)
        return EXIT_USAGE
    if not a.project:
        print('playtest-web: --project NAME is needed (the file /etc/fork-kit/playtest-web/NAME.json)', file=sys.stderr)
        return EXIT_USAGE
    try:
        if a.step == 'supervise':
            if not (command and state.SESSION.match(a.session or '') and state.MARK.match(a.mark or '')):
                print('playtest-web: supervise is run by claim and push only (a session id, a mark, a command)',
                      file=sys.stderr)
                return EXIT_USAGE
            config.path_of(a.project)
            app_env = json.loads(sys.stdin.buffer.read())        # from start(): the server's environment
            if not (isinstance(app_env, dict) and all(isinstance(k, str) and isinstance(v, str) and k and '=' not in k
                                                      and '\0' not in k + v for k, v in app_env.items())):
                raise ValueError('supervise: the environment on stdin is not names and values')
            return supervise(a.project, a.session, a.mark, command, env, app_env)
        if a.step == 'release':          # needs no project fact: a project file removed mid-session never blocks it
            config.path_of(a.project)
            return release(None, state.Store(env, a.project), env)
        project = config.load(a.project)
        return steps[a.step](project, state.Store(env, project.name), env)
    except Refused as e:
        print(f'playtest-web: {e}', file=sys.stderr)
        return EXIT_REFUSED
    except (Failed, config.ConfigError, state.Busy, ValueError) as e:
        print(f'playtest-web: {e}', file=sys.stderr)
        return EXIT_FAILED
