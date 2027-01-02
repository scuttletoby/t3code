"""offsitebackup.login: does the storage login still work, hours before the next backup (README.md, The login check).

One read of the repository's `config` (a few hundred bytes) with the backup's own settings. It takes no repository
lock, uses no cache and never touches the backup's lock or stamp. What restic and rclone print names the storage and
can quote a token, so it is only matched here, never printed, kept or sent.

The file login-check.json beside the stamp exists only while the owner has been told about a failure: it lists the
kinds told. It is written after the alert was sent, so a run that stops half-way tells again, never not at all.
Plain Python 3.
"""
import fcntl, json, os, re, signal, subprocess, tempfile, time

from . import config

TRIES, TRY_SECONDS, PAUSE_SECONDS = 3, 60, 30   # the unit's TimeoutStartSec= has room for these and the alert
# Not "expired": rclone asks "maybe it has expired?" for every failed token request, also without a network.
REJECTED = re.compile(r'invalid_grant|invalid_client|unauthorized_client|invalid_token|expired_access_token|empty token'
                      r'|\b401\b|InvalidAccessKeyId|SignatureDoesNotMatch|ExpiredToken|unable to authenticate'
                      r'|Permission denied \(', re.I)
NETWORK = re.compile(r'no such host|name resolution|dial tcp|connection (?:refused|reset|timed out)|unreachable'
                     r'|no route to host|i/o timeout|TLS handshake|deadline exceeded|\b(?:429|50[0234])\b'
                     r'|rateLimitExceeded|unexpected EOF', re.I)
TEXT = {
    'rejected': 'The off-site storage rejected the backup\'s login. Sign in again before the next backup, or it will '
                'fail.',
    'network': 'The off-site storage could not be reached (network or storage trouble, no sign of a bad login). If it '
               'lasts, the next backup will fail.',
    'other': 'The off-site repository could not be read, and the reason is neither a rejected login nor the network '
             '(for example its password, its settings or a missing repository). The next backup will probably fail.',
}


def read_once(argv, env):
    """'ok', 'rejected', 'network' or 'other'."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:   # files: a left child holds no pipe open
        p = subprocess.Popen(argv + ['cat', 'config', '--no-lock', '--no-cache'], env=env, stdin=subprocess.DEVNULL,
                             stdout=out, stderr=err, start_new_session=True)
        try:
            code = p.wait(TRY_SECONDS)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
        out.seek(0)
        err.seek(0)
        said = err.read(65536).decode('utf-8', 'replace')
        if code == 0:
            try:
                return 'ok' if json.loads(out.read(65536))['id'] else 'other'
            except (ValueError, KeyError, TypeError):
                return 'other'
    if REJECTED.search(said):
        return 'rejected'
    return 'network' if code is None or NETWORK.search(said) else 'other'


def read(argv, env, say):
    for n in range(1, TRIES + 1):
        kind = read_once(argv, env)
        if kind in ('ok', 'rejected'):    # an answer: asking again changes nothing
            break
        say(f'login check: try {n} of {TRIES} failed ({kind})')
        if n < TRIES:
            time.sleep(PAUSE_SECONDS)
    return kind


def send(channel, section, event, text, say):
    try:
        done = subprocess.run(section['command'], input=text, text=True, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=channel.environment(config.KIT, event),
                              timeout=section['timeoutSeconds'])
        why = f'exit {done.returncode}' if done.returncode else None
    except (OSError, subprocess.TimeoutExpired) as e:
        why = type(e).__name__
    if why:
        say(f'login check: alert {event} not sent ({why}): the next check tries again')
    return not why


def told_kinds(path, say):
    try:
        with open(path, encoding='utf-8') as f:
            told = json.load(f)['told']
        if isinstance(told, list) and told and all(k in TEXT for k in told):
            return told
    except FileNotFoundError:
        return []
    except (ValueError, KeyError, TypeError):
        pass
    say('login check: its state file is not usable: starting again')
    return []


def check(cfg, argv, env, say):
    """0: works, or the owner knows it does not. 1: an alert could not be sent. 2: nobody could be told."""
    try:
        import alert as channel            # fork-kit/common/alert.py, beside machine_file.py
        section = channel.read(config.MACHINE_PATH, config.OWNER_UID)
    except (ImportError, config.MachineFileError) as e:
        say(f'login check: the alert channel cannot be used: {e}')
        return 2
    if section is None:
        say('login check: the machine file has no "alert" section, so nobody would be told: nothing checked')
        return 2
    folder = os.path.dirname(cfg['stampFile'])
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, 'login-check.json')
    with open(os.path.join(folder, 'login-check.lock'), 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say('login check: another check is running: this one stops')
            return 0
        kind = read(argv, env, say)
        told = told_kinds(path, say)
        if kind == 'ok':
            say('login check: the storage login works (this is not a backup)')
            if told and not send(channel, section, 'login-recovered', 'The off-site storage can be read again with '
                                 'the backup\'s login. This was a check, not a backup.', say):
                return 1
            if os.path.exists(path):
                os.unlink(path)
            return 0
        say(f'login check: {TEXT[kind]}')
        if kind in told:
            say('login check: already told')
            return 0
        if not send(channel, section, f'login-{kind}', TEXT[kind], say):
            return 1
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump({'told': told + [kind]}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + '.tmp', path)
        return 0
