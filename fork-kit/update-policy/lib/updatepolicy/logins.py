"""Failed ssh logins, as they happen: `update-policy logins` follows sshd's journal (update-policy-logins.service) and
alerts `login-failures` when `logins.failures` connections fail within `logins.minutes`
(fork-kit/update-policy/README.md, "Failed logins").

A failed connection is one sshd process (one connection) that logs a failed method, an unknown user, a close or
disconnect before it logged in, or too many tries; its several lines count once. At most one alert an hour, also
across a restart of the follower (logins.json keeps the time). At start it reads the last window again, so a spike
that a restart cut in two is still seen whole.
"""
import collections, datetime, ipaddress, json, re

from updatepolicy import settings as settings_mod, tick

EXIT_CONFIG = 78        # the machine file cannot be used: the unit stays failed (RestartPreventExitStatus=)
QUIET = datetime.timedelta(hours=1)
IDENTIFIERS = ('sshd', 'sshd-session', 'sshd-auth')        # OpenSSH 9.8 and later log per connection as sshd-session
FAIL_RE = re.compile(r'^(?:Failed \S+ for |Invalid user |(?:Connection closed by|Disconnected from) '
                     r'(?:authenticating|invalid) user |error: maximum authentication attempts exceeded )')
# sshd's own "ADDRESS port N" ends the line; a user name (the client's choice) comes before it
ADDR_RE = re.compile(r'([0-9A-Fa-f:.]+) port [0-9]+(?: ssh2| \[preauth\])*\Z')
UTC = datetime.timezone.utc


def parse(line):
    """(time, pid, address or '?') of one journal record (`journalctl --output=json`) that is a failed login, else
    None."""
    try:
        e = json.loads(line)
        msg = e.get('MESSAGE')
        if isinstance(msg, list):           # journald's form for a message that is not UTF-8
            msg = bytes(msg).decode('utf-8', 'replace')
        if not isinstance(msg, str) or not FAIL_RE.match(msg):
            return None
        t = datetime.datetime.fromtimestamp(int(e['__REALTIME_TIMESTAMP']) / 1e6, UTC)
        pid = str(e['_PID'])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    m = ADDR_RE.search(msg)
    try:
        addr = str(ipaddress.ip_address(m.group(1))) if m else '?'
    except ValueError:
        addr = '?'
    return t, pid, addr


class Spikes:
    """The failed connections of the last `minutes`; add() returns the alert text when they reach `failures`."""

    def __init__(self, failures, minutes, last=None):
        self.failures, self.minutes, self.last = failures, minutes, last
        self.span = datetime.timedelta(minutes=minutes)
        self.seen = collections.deque()          # (time, pid, address), oldest first
        self.pids = set()

    def add(self, t, pid, addr):
        while self.seen and self.seen[0][0] <= t - self.span:
            self.pids.discard(self.seen.popleft()[1])
        if pid in self.pids:
            return None
        self.pids.add(pid)
        self.seen.append((t, pid, addr))
        if len(self.seen) < self.failures:
            return None
        if self.last and t < self.last + QUIET:
            return None
        self.last = t
        top = collections.Counter(a for _, _, a in self.seen).most_common()
        shown = ', '.join(f'{a} ({n})' for a, n in top[:5]) + (' ...' if len(top) > 5 else '')
        return (f'{len(self.seen)} failed ssh logins in {self.minutes} min (alert at {self.failures}), from '
                f'{len(top)} address{"" if len(top) == 1 else "es"}: {shown}. The next alert about failed logins '
                'comes an hour after this one at the soonest (journalctl -t sshd -t sshd-session).')


def run(m, read_settings):
    """Follows the journal until it ends (exit 1: systemd starts it again); EXIT_CONFIG for a machine file it
    cannot use; 0 when another follower runs."""
    try:
        s = read_settings()
    except settings_mod.MachineFileError as e:
        m.log('err', f'the machine file cannot be used, failed logins are not watched: {e}')
        return EXIT_CONFIG
    with m.lock('logins.lock') as mine:
        if not mine:
            m.log('info', 'another failed-login follower runs: nothing to do')
            return 0
        st = m.read_state('logins')
        spikes = Spikes(s['logins']['failures'], s['logins']['minutes'], tick.parse(st.get('alertAt')))
        since = int((m.now() - spikes.span).timestamp())
        argv = ['journalctl', '--follow', '--output=json', '--no-pager', f'--since=@{since}'] + [
            f'SYSLOG_IDENTIFIER={x}' for x in IDENTIFIERS]
        try:
            for line in m.host.follow(argv):
                got = parse(line)
                text = spikes.add(*got) if got else None
                if not text:
                    continue
                m.alert_left = m.alert_budget           # each alert is a run of its own: this one never ends
                err = tick.send_alert(m, s, 'login-failures', text)
                st['alertAt'] = tick.iso(spikes.last)
                if s['alertCommand']:
                    st['lastAlertError'] = err
                m.write_state(st, 'logins')
        except OSError as e:
            m.log('err', f'cannot follow the journal ({argv[0]}: {e.strerror or e})')
            return 1
        m.log('err', 'the journal stopped (journalctl ended): systemd starts the follower again')
        return 1
