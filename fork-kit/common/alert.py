"""alert: the one alert channel the kits of a machine share (fork-kit/common/README.md, "The alert channel").

The machine file's "alert" section names one command; a kit with something to say runs it with the text on stdin
and the kit and event in its environment. A kit may still have its own alert command (update-policy's
`alertCommand`): that one wins where it is set, so a machine file from before this section works as before.

  read(path=None, owner_uid=0)   the checked section, or None when the machine file has none
  from_file(machine)             the same from a machine_file.read_file() the kit already holds
  environment(kit, event)        the plain environment the command runs with
  command_problem(argv)          why a command cannot be an alert command, or None
  user_problems(section)         why the user this process runs as cannot run the command or read its readsFiles
  root_only_problems(section)    the command or readsFiles only root can use (an installer of a user-run kit)
  redact(text)                   text with what looks like a secret masked (a token's shape, the value after a
                                 secret-looking name), for alert text quoted from a log

Plain Python 3 standard library; the alert itself is run by each kit (its own runner, timeout and log)."""
import os, re, socket
import machine_file
from machine_file import REQUIRED

SECTION = 'alert'
TIMEOUT = 60   # seconds, unless the section says otherwise
# the range of timeoutSeconds. A kit runs its alerts inside a systemd unit with a time limit (update-policy: 5 min,
# and 90 s for an ExecStopPost=): one alert must never use up a unit's time, or the run is killed before it saves
# that the alert failed. Each kit also caps all the alerts of one run together (update-policy: tick.ALERT_BUDGET).
MIN_TIMEOUT, MAX_TIMEOUT = 5, 120
# values that look like credentials: GitHub, OpenAI-style and Slack tokens, and long hex or base64 runs. A secret in
# the alert command's argv is readable by every user in /proc while it runs: keep it in a file the command reads,
# named in readsFiles (owned by root, mode 600, for root-run kits; owned by the kit's user, mode 600, for user-run
# kits: root reads it too).
# GitHub's newer installation tokens are ghs_APPID_JWT, with two dots: that form first, to its last part.
TOKEN_RES = (re.compile(r'gh[pousr]_(?:[A-Za-z0-9]+_)?eyJ[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){0,2}'
                        r'|(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{8,}'), re.compile(r'\bsk-[A-Za-z0-9_-]{16,}'),
             re.compile(r'\bxox[abposr]-[A-Za-z0-9-]{8,}'), re.compile(r'\b[0-9a-fA-F]{32,}\b'),
             re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b'),
             re.compile(r'(?<![/A-Za-z0-9+_=-])(?=[A-Za-z0-9+_=-]*[0-9])(?=[A-Za-z0-9+_=-]*[a-z])'
                        r'(?=[A-Za-z0-9+_=-]*[A-Z])[A-Za-z0-9+_=-]{32,}(?![/A-Za-z0-9+_=-])'))
EVENT_RE = re.compile(r'^[a-z][a-z0-9-]{0,63}\Z')
# the value after a secret-looking name (token=X, "password": "X", Authorization: Bearer X), after such a command
# line option (--api-key X), and after Bearer: plain words after the name ("auth failed") stay
_SECRET_NAME = (r'(?:token|secret|passw(?:or)?d|pwd|api[_-]?key|auth(?:orization)?|credential|cookie'
                r'|private[_-]?key)[A-Za-z0-9_-]*')
SECRET_VALUE_RE = re.compile(r'(?i)((?:' + _SECRET_NAME + r'["\']?\s*[:=]\s*(?:bearer\s+|basic\s+)?["\']?'
                             r'|--' + _SECRET_NAME + r'\s+["\']?|\bbearer\s+))([^\s"\',;]+)')
# a URL's userinfo up to the last @ before the host: the password after the user ("user:p@ss@host"), or all of it
# when there is no colon (a token used as the user)
URL_PASSWORD_RE = re.compile(r'(://)([^/@:\s]*:)?[^/\s]*@')
# a word after "Basic" that looks like base64 (a digit, +, / or =), and the value after a header-style name with a
# separator before key/token/secret/password (x-api-key VALUE, X-Auth-Token VALUE): plain words stay
BASIC_RE = re.compile(r'(?i)(\bbasic\s+)(?=[A-Za-z0-9+/]*[0-9+/=])[A-Za-z0-9+/]{6,}=*')
HEADER_VALUE_RE = re.compile(r'(?i)(\b[a-z0-9]+(?:[-_][a-z0-9]+)*[-_](?:key|token|secret|password)\s+)([^\s"\',;:=]+)')
# the password glued to -p of a MySQL or MariaDB client (mysql -pSECRET)
MYSQL_PASSWORD_RE = re.compile(r'(\b(?:mysql|mariadb)[a-z-]*\b[^\n]*?\s-p)([^\s]+)')


def command_problem(value):
    """None when `value` is a usable alert command: a program (absolute path) and plain arguments, none of which
    looks like a token."""
    if not value:
        return 'must name a program (an absolute path) and its arguments'
    if not all(isinstance(x, str) and x and '\0' not in x for x in value):
        return 'must be a list of strings'
    for x in value[1:]:
        if any(r.search(x) for r in TOKEN_RES):
            return ('an argument looks like a token or key: every user can read the arguments while the command runs; '
                    'keep the secret in a root-only file the command reads (owned by the kit\'s user for a user-run '
                    'kit)')
    return None if os.path.isabs(value[0]) else 'its first string must be an absolute path to a program'


def reads_files_problem(value):
    if not all(isinstance(x, str) and os.path.isabs(x) and '\0' not in x for x in value):
        return 'must be a list of absolute paths'
    return None


SPEC = {
    'command': (list, REQUIRED, command_problem),
    'timeoutSeconds': (int, TIMEOUT, lambda v: None if MIN_TIMEOUT <= v <= MAX_TIMEOUT
                       else f'must be from {MIN_TIMEOUT} to {MAX_TIMEOUT}'),
    'readsFiles': (list, [], reads_files_problem),
}


def read(path=None, owner_uid=0):
    """The "alert" section with its defaults, or None when the machine file (or the section) is not there. A broken
    section raises machine_file.MachineFileError like any other: a typo is never taken for "no channel"."""
    return from_file(machine_file.read_file(path=path, owner_uid=owner_uid, optional=True))


def from_file(machine):
    """read() on a machine_file.MachineFile a kit has read already (one read for its own section and this one)."""
    section = machine.section(SECTION, optional=True)
    return None if section is None else machine_file.fields(section, SPEC, f'{machine.path}: {SECTION}')


def environment(kit, event):
    """FORK_KIT_ALERT_KIT, FORK_KIT_ALERT_EVENT, FORK_KIT_ALERT_HOST, and a plain PATH and LANG: nothing else of the
    caller's environment reaches the command."""
    if not EVENT_RE.match(event or ''):
        raise ValueError(f'bad alert event {event!r}')
    return dict(FORK_KIT_ALERT_KIT=kit, FORK_KIT_ALERT_EVENT=event, FORK_KIT_ALERT_HOST=socket.gethostname(),
                PATH='/usr/sbin:/usr/bin:/sbin:/bin', LANG='C.UTF-8')


def user_problems(section, access=os.access, uid=None):
    """Why the user this process runs as cannot use the channel: the command it cannot run, the readsFiles it
    cannot read. [] when it can. A kit that runs as a user checks this before it relies on the channel."""
    uid = os.getuid() if uid is None else uid
    program, problems = section['command'][0], []
    if not access(program, os.X_OK):
        problems.append(f'{program}: this user (uid {uid}) cannot run it')
    for path in section['readsFiles']:
        if not access(path, os.R_OK):
            problems.append(f'{path}: this user (uid {uid}) cannot read it; for a kit that runs as a user the secret '
                            'file is owned by that user, mode 600')
    return problems


def root_only_problems(section, root_uid=0, where=lambda path: path):
    """What an installer, as root, can tell a user-run kit will not be able to use: a command or secret file that is
    missing, or owned by root with no group or other bits (a root-only secret, mode 600). `where` maps a host path
    to the file to look at (tests: a fake host)."""
    problems = []
    wanted = [(section['command'][0], 0o011, 'only root can run it')]
    wanted += [(path, 0o044, 'only root can read it (owned by root, mode 600); for a kit that runs as a user the '
                'secret file is owned by that user, mode 600') for path in section['readsFiles']]
    for path, bits, why in wanted:
        try:
            st = os.stat(where(path))
        except OSError as ex:
            problems.append(f'{path}: {ex.strerror}')
            continue
        if st.st_uid == root_uid and not st.st_mode & bits:
            problems.append(f'{path}: {why}')
    return problems


def redact(text):
    """`text` with what looks like a secret replaced by ***: the value after a secret-looking name or a header-style
    one (x-api-key), a URL's password or token user, a Basic credential, mysql's -pSECRET, and every TOKEN_RES match.
    Alert text quoted from a log goes through it before it leaves the machine."""
    text = SECRET_VALUE_RE.sub(lambda m: m.group(1) + '***', text or '')
    text = URL_PASSWORD_RE.sub(lambda m: m.group(1) + (m.group(2) or '') + '***@', text)
    text = BASIC_RE.sub(r'\1***', text)
    text = HEADER_VALUE_RE.sub(r'\1***', text)
    text = MYSQL_PASSWORD_RE.sub(r'\1***', text)
    for r in TOKEN_RES:
        text = r.sub('***', text)
    return text


__all__ = ['SECTION', 'TIMEOUT', 'MIN_TIMEOUT', 'MAX_TIMEOUT', 'TOKEN_RES', 'command_problem', 'read', 'from_file',
           'environment', 'redact', 'user_problems', 'root_only_problems']
