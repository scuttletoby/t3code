"""pc-agents: the facts, the files this kit owns and the checks, shared by `pc-agents setup` and `pc-agents check`.

Every path is read and written under ROOT, which is '' (the real machine) except in the tests, where
PC_AGENTS_ROOT names a fake one; root never gets a fake one. Standard library only."""
import glob, hashlib, ipaddress, json, os, re, signal, stat, subprocess, time

import machine_file
import pc_in_use

KIT = 'pc-agents'
ROOT = os.environ.get('PC_AGENTS_ROOT', '')
if ROOT and os.geteuid() == 0:
    raise SystemExit('pc-agents: PC_AGENTS_ROOT is for the tests only, never for root; unset it')
OWNER = os.geteuid() if ROOT else 0   # who must own every file the kit writes
# The agent user and its home: these defaults, or the machine file's agentUser and agentHome (an existing user a
# plain Linux box adopts, #1047); config() sets them, before anything reads them.
HOME, USER = '/home/agent', 'agent'
NOLOGIN = '/usr/sbin/nologin'   # the agent's login shell: no shell for `wsl -u agent` or su; T3 gets SHELL from its unit
OPT, STATE = '/opt/pc-agents', '/etc/pc-agents'
RECORD = STATE + '/installed.tsv'   # sha256 <TAB> path of every file this kit wrote (a path may have two mid-write)
PENDING = STATE + '/restart-pending'   # setup changed something T3 runs with: restart T3 before removing this
BOOT_ID = '/proc/sys/kernel/random/boot_id'   # the marker holds this boot's id and CLOCK_MONOTONIC, like systemd's
AS_AGENT = 'pc-agents-as-agent'   # name prefix of `pc-agents as-agent`'s transient units (check --enforce stops them)
SETTLE, SETTLE_STEP = 15, 1   # after a (re)start, setup watches T3 this many seconds, every SETTLE_STEP, before done
LOCK_WAIT, LOCK_STEP = 300, 5   # setup retries a dpkg or apt-get step that found a lock held this long, every LOCK_STEP
TABLE, NAT_TABLE = 'pc_agents', 'pc_agents_nat'   # firewall.nft's tables: inet TABLE, ip NAT_TABLE
LOADED = '/run/pc-agents/firewall.loaded'   # sha256 of the firewall file and `nft list` of it, saved when loaded
# The agent's own network namespace (#2132): T3's unit and `pc-agents as-agent` run in it, so the agent's localhost is
# its own (any port: its builds and test servers), and the host's and other distros' localhost servers are out of
# reach. A veth pair links it to the host: link-local addresses (a blocked range), the host routes the agent's IPv4
# out (masqueraded; the firewall's forward chain keeps the walls) and forwards T3's port to it. load-firewall makes it.
NETNS, VETH_HOST, VETH_AGENT = 'pc-agents', 'pca-host', 'pca-agent'
NETNS_PATH = '/run/netns/' + NETNS
NETNS_MADE = '/run/pc-agents/netns.made'   # NETNS_PATH's device and inode when load-firewall made it: any other is remade
HOST_IP, AGENT_IP = '169.254.211.1', '169.254.211.2'
IP = '/usr/bin/ip'   # iproute2's (Debian and Ubuntu: /usr/bin/ip, with /usr/sbin/ip a link to it)
IP_FORWARD = '/proc/sys/net/ipv4/ip_forward'
# WSL2 only: the VM's memory settings (vm.* is one kernel for every distro of the VM). Each new Hyper-V socket (every
# wsl.exe call from Windows) needs a 512 KB contiguous block (order 7) in the VM; agents fill the VM's memory cap with
# file cache, and with too few free pages compaction cannot make such a block, so wsl.exe times out (0x8007274c).
# kswapd keeps ~2 % of memory free instead of ~0.1 % (watermark_scale_factor 200 of 10000), and background compaction
# runs sooner (compaction_proactiveness 50, kernel default 20). systemd-sysctl applies the file at each start of the
# distro; setup sets the values now (and again on every run).
VM_SYSCTL = '/etc/sysctl.d/60-pc-agents-vm-memory.conf'
VM_SETTINGS = (('vm.watermark_scale_factor', '200'), ('vm.compaction_proactiveness', '50'))
T3 = OPT + '/t3'   # T3's runtime, downloaded, checked and unpacked by root (never run by it): the agent cannot change it
UNIT, WALLS, UPDATE = 't3code-agents.service', 'pc-agents-walls', 'pc-agents-update'
NETWORK = 'pc-agents-network.service'   # loads the firewall and makes NETNS before T3's unit starts (Wants=)
# The agents' units' own top-level slice (a "-" in its name would nest it). Before WSL 3.1 all distros share one control
# group tree: another distro's systemd takes the cpu controller, and every CPU limit with it, from the slices it knows
# (system.slice). It does not know this one, and the kernel keeps the root's controller while this one hands it on.
SLICE = 'pcagents.slice'
UNITS = (UNIT, WALLS + '.service', WALLS + '.timer', UPDATE + '.service', UPDATE + '.timer', NETWORK)
STATIC = (WALLS + '.service', UPDATE + '.service', NETWORK)   # no [Install]: run by a timer or by T3's unit
TIMERS = (WALLS + '.timer', UPDATE + '.timer')   # enabled and running with T3 (the update one does nothing when off)
# The caretaker reporter (caretakerReport in the machine file; README "Caretaker reporter"): the agent's worktree list
# and pins, sent every minute over ssh to the caretaker's machine. Root sends them with a key only root reads; it
# reads them through a process of the agent's uid with the group REPORT_GROUP alone (the agent is never in it), so
# git never runs as root on the agent's checkouts, and the agent can neither trace that process nor reach the key.
REPORT = 'pc-agents-report'
REPORT_GROUP = 'pc-agents-report'
REPORT_UNITS = (REPORT + '.service', REPORT + '.timer')
STATIC += (REPORT_UNITS[0],)
# checkout-cleanup (checkoutCleanup in the machine file; README "Checkout cleanup"): as the agent, under T3's walls,
# from the release folder. A system service the machine's event sources start; no timer (an earlier kit's daily timer,
# CLEANUP_UNITS[1], is removed by setup).
CLEANUP = 'pc-agents-checkout-cleanup'
CLEANUP_UNITS = (CLEANUP + '.service', CLEANUP + '.timer')
STATIC += (CLEANUP_UNITS[0],)
CLEANUP_CONFIG = '/.config/fork-kit/checkout-cleanup.json'   # under the agent's HOME: its settings, the agent's own
UPDATE_STATE = STATE + '/auto-update.json'   # the automatic update's journal and last result (root's, never the agent's)
IN_USE = '/run/pc-agents/in-use.json'   # what the Windows reporter said last (giveWay; fork-kit/pc-in-use)
LOCK = '/run/pc-agents/setup.lock'   # setup and the automatic update take it: never two at once
KEEP_VERSIONS = 3   # T3 version folders kept after an automatic update: the new one, the one before (rollback), one more
UPDATE_TRIES = 3   # a switch to a new version stopped half-way this often is rolled back, not finished
SETUP_TRIES = 3   # a release whose switch failed for another reason than T3 itself this often is not tried again
QUIET_WAIT_DAYS = 7   # an update that waited this long (for a quiet point, or for GitHub's rate limit) is an alert
ROOM = '/.t3/runtime/machine-drain.json'   # under HOME: who holds T3's new work (apps/server/src/workAdmission.ts)
DB_DIR = '/.t3/userdata'   # under HOME: T3's state database (T3CODE_HOME=HOME/.t3; apps/server/src/config.ts)
DB_FILES = ('statev2.sqlite', 'statev2.sqlite-wal', 'statev2.sqlite-shm', 'state.sqlite', 'state.sqlite-wal',
            'state.sqlite-shm')   # the database and its write-ahead log, and the older one a start imports
DB_BACKUP = '/var/lib/pc-agents/db-backup'   # root's alone: T3's database as it was before the last switch
# root's alone: T3's database as a rollback found it, set aside before the copy is put back (a folder per rollback,
# DB_REPLACED-<UTC time>-<version>; the kit never removes one)
DB_REPLACED = '/var/lib/pc-agents/db-replaced'
HTTP_WAIT, HTTP_STEP = 180, 5   # after an update's restart, T3 must answer with its new version within HTTP_WAIT s
GITHUB_API = 'https://api.github.com'
# The pinned Sigstore public-good roots (Fulcio's certificate authority, Rekor's log key) the attestation check trusts
TRUST = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sigstore-trust.json')
RELEASE_WORKFLOW = 'fork-release.yml'   # the only workflow whose builds an automatic update installs, from main
RELEASE_CALLERS = ('fork-release.yml', 'fork-follow.yml')   # what may run it: itself, or fork-follow's release job
ARCHIVE_MAX, SUMS_MAX, JSON_MAX = 1 << 30, 1 << 16, 16 << 20   # largest download the kit takes of each (bytes)
UNPACKED_MAX = 4 << 30   # the most an archive may unpack to (bytes)
CHECK = OPT + '/current/sbin/pc-agents'
REPORT_DIR = STATE + '/report'
REPORT_KEY = REPORT_DIR + '/key'   # root's, mode 0600: only the reporter's root process reads it
REPORT_HOSTS = REPORT_DIR + '/known_hosts'
CARETAKER = OPT + '/current/caretaker/bin/caretaker'
HOST_NS = '/usr/bin/nsenter --net=/proc/1/ns/net -- '   # runs what follows in the host's network namespace
WALLS_PY = OPT + '/current/walls/fork-fleet-walls.py'
# Walls of fork-fleet-walls/wsl2 (and /linux) that are about the fleet launcher's job units. Here the job unit is T3's
# own unit, whose sandbox this kit writes and checks itself (the unit file must be exactly the kit's, with no drop-in).
UNIT_WALLS = {'mounts', 'sockets', 'userns'}
# The kinds of machine (the machine file's "platform"): a WSL2 distro of its own (the default: a machine file from
# before the key) or a plain Linux box that is also the owner's (issue #1027). On linux the WSL steps are left out
# (wsl.conf, the binfmt mask, the /mnt/wsl and /run/WSL hides, the host's own resolv.conf) and so are the masks of the
# owner's cron, at and ssh: T3's unit cannot use cron or at (NoNewPrivileges: crontab and at are setgid), and sshd
# refuses the agent (SSHD_CONF). Every other wall is the same on both.
PLATFORMS = ('wsl2', 'linux')
MASKS = ['/etc/binfmt.d/WSLInterop.conf'] + ['/etc/systemd/system/' + u for u in
                                            ('cron.service', 'atd.service', 'ssh.service', 'ssh.socket')]
SSHD_CONF = '/etc/ssh/sshd_config.d/pc-agents.conf'   # linux: sshd refuses the agent (a key it wrote, a forward)
# Sockets that hand out root (a container engine's API): the agent must not be able to reach one (linux and wsl2)
ROOT_SOCKETS = ('/run/docker.sock', '/var/run/docker.sock', '/run/containerd/containerd.sock',
                '/run/podman/podman.sock')
# A helper the agent may run through sudo (sudoHelpers): an absolute plain path, each folder named, then plain
# arguments (or "" for none: sudo's own way to say no arguments). No wildcard, no ALL, no `..`, no list, and none of
# sudoers' special characters in an argument (#1047): an unescaped `:` starts another `Host = Cmnd` spec on the same
# line (`/usr/bin/id x:ALL=NOPASSWD:ALL` grants ALL), and `=`, `,`, `\`, `!` are its other separators and escapes.
HELPER = re.compile(r'(/(?!\.\.?(?:/| |$))[A-Za-z0-9._+-]+)+( (""|(?!ALL( |$))[A-Za-z0-9._/@+-]+))*')
# Every folder systemd reads system units and drop-ins from (systemd.unit(5)); the kit's units live in the first.
UNIT_DIRS = ('/etc/systemd/system', '/etc/systemd/system.control', '/run/systemd/system.control',
             '/run/systemd/transient', '/run/systemd/generator.early', '/etc/systemd/system.attached',
             '/run/systemd/system', '/run/systemd/system.attached', '/run/systemd/generator',
             '/usr/local/lib/systemd/system', '/usr/lib/systemd/system', '/lib/systemd/system',
             '/run/systemd/generator.late')
BLOCKED4 = ('0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '169.254.0.0/16', '172.16.0.0/12', '192.168.0.0/16',
            '224.0.0.0/4', '240.0.0.0/4')
BLOCKED6 = ('fc00::/7', 'fe80::/10', 'ff00::/8')
MODES = ('approval-required', 'auto-accept-edits', 'auto', 'full-access')
# Only settings every T3 the kit can run knows (T3 does not start on a policy naming a setting it lacks). Updates are
# off through limits.updates (all versions; the server's self-update refuses), not the newer automaticUpdates.
KIT_SETTINGS = {'linkedEnvironmentsEnabled': True}
VERSION = re.compile(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?')
# The oldest T3 that applies a managed policy (0.1.7; `t3 pair` is older): an older one would run with none of the
# kit's locks, updates on, and quietly. Its pre-releases are older than it (semver), as some nightlies are.
OLDEST_T3 = (0, 1, 7)
# Debian packages setup installs when missing: the agent firewall's nft; libatomic1, which Node (and so most agent
# tools) needs to start, while the agent has no sudo to install it; unzip, which install steps of packages use;
# iproute2, whose `ip` makes the agent's network namespace (#2132).
PACKAGES = ('nftables', 'libatomic1', 'unzip', 'iproute2')
HEAD = '# pc-agents kit: written by `pc-agents setup`; an edit is refused at its next run and fails the walls check\n'

# What the kit runs from a release: source path -> (path in the version folder, mode). The walls are the merged
# fleet walls of the same release, not a copy: fork-fleet-walls.py reads its folder and the launcher beside it.
CODE = {'fork-kit/pc-agents/sbin/pc-agents': ('sbin/pc-agents', 0o755),
        'fork-kit/pc-agents/lib/pc_agents.py': ('lib/pc_agents.py', 0o644),
        'fork-kit/common/machine_file.py': ('lib/machine_file.py', 0o644),
        '.github/scripts/fork-fleet-walls.py': ('walls/fork-fleet-walls.py', 0o755),
        '.github/scripts/fork-fleet-launch.sh': ('walls/fork-fleet-launch.sh', 0o755),
        '.github/scripts/fork-fleet-job-paths.txt': ('walls/fork-fleet-job-paths.txt', 0o644),
        'fork-kit/pc-agents/lib/attestation.py': ('lib/attestation.py', 0o644),
        'fork-kit/pc-agents/lib/sigstore-trust.json': ('lib/sigstore-trust.json', 0o644)}
# The caretaker's own files, as caretaker-user-install copies them (its bin finds lib/ and common/ beside it)
CARETAKER_LIB = ('apply', 'cli', 'docs', 'gh', '__init__', 'mainred', 'onrelease', 'prune', 'report', 'rules', 'snapshot', 'work')
CODE['fork-kit/caretaker/bin/caretaker'] = ('caretaker/bin/caretaker', 0o755)
CODE['fork-kit/common/filler_work.py'] = ('caretaker/common/filler_work.py', 0o644)
CODE['fork-kit/common/t3_api.py'] = ('caretaker/common/t3_api.py', 0o644)
for _n in CARETAKER_LIB:
    CODE[f'fork-kit/caretaker/lib/caretaker/{_n}.py'] = (f'caretaker/lib/caretaker/{_n}.py', 0o644)
# checkout-cleanup's own file; it finds its shared modules in the release's lib/
CODE['fork-kit/checkout-cleanup/bin/checkout-cleanup'] = ('checkout-cleanup/bin/checkout-cleanup', 0o755)
CODE['fork-kit/common/checkout_files.py'] = ('lib/checkout_files.py', 0o644)
CODE['fork-kit/common/git_objects.py'] = ('lib/git_objects.py', 0o644)
CODE['fork-kit/common/alert.py'] = ('lib/alert.py', 0o644)
CODE['fork-kit/common/pc_in_use.py'] = ('lib/pc_in_use.py', 0o644)
for _w, _m in (('linux', 0o755), ('wsl2', 0o755), ('linux.fixture.json', 0o644), ('wsl2.fixture.json', 0o644)):
    CODE['.github/scripts/fork-fleet-walls/' + _w] = ('walls/fork-fleet-walls/' + _w, _m)


def is_ip_list(value, net, glob=False, most=64):
    try:
        ips = [(ipaddress.ip_network if net else ipaddress.ip_address)(v) for v in value]
    except (TypeError, ValueError) as e:
        return f'not a list of IP {"networks" if net else "addresses"} ({e})'
    if not 0 < len(ips) <= most and not (net and not ips):
        return f'1 to {most} entries'
    return 'only public addresses (a private one is blocked)' if glob and not all(i.is_global for i in ips) else None


SPEC = {
    'organization': (str, machine_file.REQUIRED,
                     lambda v: None if v.strip() and len(v) <= 80 else '1 to 80 characters, not blank'),
    't3Version': (str, machine_file.REQUIRED, lambda v: 'an exact version, no v' if not VERSION.fullmatch(v) else
                  None if new_enough(v) else '%d.%d.%d or newer, not a pre-release of it (the first T3 with the '
                  'managed policy)' % OLDEST_T3),
    't3ReleaseBaseUrl': (str, machine_file.REQUIRED,
                         lambda v: None if re.fullmatch(r'https://[A-Za-z0-9./_-]+', v) else 'an https URL'),
    'port': (int, machine_file.REQUIRED, lambda v: None if 1024 <= v <= 65535 else '1024 to 65535'),
    'agentUid': (int, 1100, lambda v: None if 1000 <= v < 60000 else '1000 to 59999'),
    'maxRuntimeMode': (str, machine_file.REQUIRED, lambda v: None if v in MODES else 'one of ' + ', '.join(MODES)),
    'lockedSettings': (dict, {}, lambda v: next(filter(None, (locked_problem(p, x) for p, x in v.items())), None)),
    'memoryMax': (str, machine_file.REQUIRED, lambda v: None if re.fullmatch(r'[1-9]\d*[KMGT]', v) else 'like 8G'),
    'cpuQuota': (str, machine_file.REQUIRED, lambda v: None if re.fullmatch(r'[1-9]\d*%', v) else 'like 400%'),
    'nameservers': (list, machine_file.REQUIRED, lambda v: is_ip_list(v, False, True, 3)),
    'allow': (list, [], lambda v: is_ip_list(v, True)),
    'peers': (list, machine_file.REQUIRED, lambda v: is_ip_list(v, True, most=16) if v else '1 to 16 entries'),
    'tailscaleTag': (str, machine_file.REQUIRED, lambda v: None if re.fullmatch(r'tag:[a-z0-9-]{1,50}', v) else 'tag:name'),
    'devPorts': (str, '4100-4199', lambda v: None if port_range(v) else 'LOW-HIGH, 1024 to 65535, like 4100-4199'),
    'autoUpdate': (dict, {'enabled': False, 'follow': ''}, lambda v: auto_update_problem(v)),
    'platform': (str, 'wsl2', lambda v: None if v in PLATFORMS else 'wsl2 or linux'),
    'sudoHelpers': (list, [], lambda v: helpers_problem(v)),
    'gpu': (bool, False, None),
    'agentUser': (str, 'agent', lambda v: None if re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', v) and v != 'root' else
                  'a user name (lowercase letters, digits, _ and -), not root'),
    'agentHome': (str, '/home/agent', lambda v: None if re.fullmatch(r'/home/[a-z_][a-z0-9_.-]{0,31}', v) else
                  '/home/NAME: one folder under /home (the unit hides every other home)'),
    'sudoRules': (list, [], lambda v: rules_problem(v)),
    'keepUserManager': (bool, False, None),
    'caretakerReport': (dict, {}, None),   # {} : no reporter; else REPORT_SPEC (config() checks it)
    'checkoutCleanup': (bool, False, None),
    'giveWay': (dict, {}, None),   # {} : off; else GIVE_WAY (config() checks it)
}
GIVE_WAY = {'cpuQuota': (str, machine_file.REQUIRED, lambda v: None if re.fullmatch(r'[1-9]\d*%', v) else 'like 50%')}
# A path glob the reporter's unit passes on its command line: absolute or under the agent's home (~/), of characters
# systemd and the shell take as they are (no blank, quote, %, $ or backslash)
REPORT_GLOB = re.compile(r'(~/|/)[A-Za-z0-9._/*?\[\]-]{0,200}')


def globs_problem(value, need):
    if need and not value or len(value) > 32:
        return ('1' if need else '0') + ' to 32 globs'
    bad = next((g for g in value if not isinstance(g, str) or not REPORT_GLOB.fullmatch(g)), None)
    return None if bad is None else f'{bad!r}: an absolute or ~/ path glob of letters, digits and . _ / * ? [ ] -'


REPORT_SPEC = {
    'name': (str, machine_file.REQUIRED, lambda v: None if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', v) else
             'letters, digits, ".", "_" and "-" (what `caretaker receive NAME` takes)'),
    'host': (str, machine_file.REQUIRED, lambda v: is_ip_list([v], False) or
             (None if ':' not in v else 'an IPv4 address (the reporter\'s unit lets it reach HOST/32 alone)')),
    'port': (int, machine_file.REQUIRED, lambda v: None if 1 <= v <= 65535 else '1 to 65535'),
    'user': (str, machine_file.REQUIRED, lambda v: None if re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', v) else
             'a user name on the caretaker\'s machine'),
    'hostKey': (str, machine_file.REQUIRED,
                lambda v: None if re.fullmatch(r'(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/]{40,800}={0,2}',
                                               v) else 'the caretaker\'s ssh host key: TYPE BASE64, as its known_hosts '
                'line has it after the host'),
    # where the caretaker sees this machine's reports come from: the pin line's from="..." (a copied key is no use
    # from anywhere else); [] : no from= (say so in the pin by hand)
    'from': (list, [], lambda v: is_ip_list(v, True) if v else None),
    'gid': (int, 1199, lambda v: None if 1000 <= v < 60000 else '1000 to 59999'),
    'globs': (list, machine_file.REQUIRED, lambda v: globs_problem(v, True)),
    'pins': (list, [], lambda v: globs_problem(v, False)),
    'pinNames': (list, [], lambda v: globs_problem(v, False)),
}
REPO_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.+$)[A-Za-z0-9._-]{1,100}')   # not `.` or `..`
AUTO_UPDATE = {'enabled': (bool, machine_file.REQUIRED, None),
               'follow': (str, '', lambda v: None if not v or REPO_NAME.fullmatch(v) else 'the fork as OWNER/NAME')}


def helpers_problem(value):
    """Why sudoHelpers is not a list of at most 8 helpers (HELPER), or None."""
    if len(value) > 8:
        return 'at most 8 helpers'
    bad = next((h for h in value if not isinstance(h, str) or not HELPER.fullmatch(h)), None)
    return None if bad is None else (f'{bad!r}: an absolute path of plain names, then plain arguments (no wildcard, '
                                     'no ALL, no list), as the sudo rule names it')


# A sudoRules line (#1047): `USER HOST=(RUNAS) [TAG:]... COMMAND[, COMMAND]...` with the agent as USER, ALL or a
# lower-case host name as HOST, RUNAS ALL or lower-case user names (an upper-case word is an alias, defined
# somewhere the wall does not look), tags that keep sudo's environment as it is (no SETENV), and each COMMAND a
# helper's form (HELPER: an absolute path of plain names, plain arguments, no wildcard, no ALL, no alias).
RULE_RUNAS = r'(ALL|[a-z_][a-z0-9_-]*)(:(ALL|[a-z_][a-z0-9_-]*))?'
RULE_TAGS = r'((NOPASSWD|PASSWD|NOEXEC|EXEC|NOSETENV)\s*:\s*)*'


def rule_commands(user, line):
    """The commands of a sudoRules line in the form above for user (blanks as one), or None when it is not one."""
    m = re.fullmatch(rf'{re.escape(user)}\s+(ALL|[a-z0-9][a-z0-9.-]*)\s*=\s*\({RULE_RUNAS}\)\s*{RULE_TAGS}(.+)',
                     sudo_line(line))
    if not m:
        return None
    commands = [' '.join(x.split()) for x in m[m.lastindex].split(',')]
    return commands if all(HELPER.fullmatch(x) for x in commands) else None


def rules_problem(value):
    """Why sudoRules is not a list of at most 16 sudoers lines (one line each, not blank), or None. Their form
    (rule_commands) needs agentUser: config() checks it."""
    if len(value) > 16:
        return 'at most 16 rules'
    bad = next((r for r in value if not isinstance(r, str) or not r.strip() or '\n' in r or len(r) > 300), None)
    return None if bad is None else f'{bad!r}: one sudoers line as the file has it, 1 to 300 characters'


def sudo_line(text):
    """A sudoers line as the sudoers wall compares it to sudoRules: comment gone, blanks one space, none around
    = ( ) : and , (sudo reads `agent ALL = (root)` as `agent ALL=(root)`)."""
    return re.sub(r' ?([=():,]) ?', r'\1', ' '.join(re.sub(r'#(?!include)(?!\d).*', '', text).split()))


def auto_update_problem(value):
    """Why the autoUpdate object is not {"enabled": bool, "follow": "OWNER/NAME"} (follow needed when enabled)."""
    try:
        got = machine_file.fields(value, AUTO_UPDATE, 'autoUpdate')
    except machine_file.MachineFileError as e:
        return str(e).removeprefix('autoUpdate').lstrip('.: ')
    return 'needs "follow": the fork as OWNER/NAME' if got['enabled'] and not got['follow'] else None


def new_enough(version):
    """Whether VERSION version is OLDEST_T3 or newer, in semver order: a pre-release ranks below its release. The
    fork's stable build of a release (`-fork.<n>`, fork-release.yml) is that release; its nightlies are pre-releases."""
    m = VERSION.fullmatch(version)
    numbers = tuple(map(int, m.groups()[:3]))
    return numbers > OLDEST_T3 or numbers == OLDEST_T3 and (not m[4] or bool(re.fullmatch(r'-fork\.[1-9]\d*', m[4])))


def port_range(text):
    """(low, high) of a 'LOW-HIGH' port range of 1024..65535, or None."""
    m = re.fullmatch(r'([1-9]\d{3,4})-([1-9]\d{3,4})', text)
    low, high = (int(m[1]), int(m[2])) if m else (0, 0)
    return (low, high) if 1024 <= low <= high <= 65535 else None


def dev_ports(c):
    """devPorts as nft writes a range ('LOW-HIGH'): with keepUserManager, the ports the agent's own processes outside
    T3's unit (its user manager, rootless Docker's published ports) serve on, reached from T3 at HOST_IP."""
    low, high = port_range(c['devPorts'])
    return f'{low}-{high}'


def locked_problem(path, value):
    """Why T3 would refuse to lock path to value, where that is cheap to tell (T3 checks the rest and does not start
    on a policy it cannot apply: managedSettings.ts), or None. An object is a complete value: a whole setting
    (`agentSlots`) or one entry of a record (`providerInstances.codex-work`), never a part of one."""
    segments = path.split('.')
    if not re.fullmatch(r'[a-z]\w*(\.[A-Za-z0-9_-]+)*', path) or segments[0] in KIT_SETTINGS:
        return f'{path}: set by the kit itself, or not a settings path'
    if segments[0] == 'providerInstances' and len(segments) > 2:
        return f'{path}: lock providerInstances.{segments[1]} as a whole (T3 refuses one field of a provider instance)'
    if isinstance(value, dict) and len(segments) > 2:
        return (f'{path}: an object only as a whole setting ({segments[0]}) or a record entry; lock one field per '
                'dotted path instead (T3 does not start on a partial object)')
    return None


def config():
    section = machine_file.read_section(KIT, ROOT + machine_file.default_path() if ROOT else None, OWNER)
    where = f'{machine_file.default_path()}: {KIT}'
    c = machine_file.fields(section, SPEC, where)
    c['autoUpdate'] = machine_file.fields(c['autoUpdate'], AUTO_UPDATE, where + '.autoUpdate')
    if c['autoUpdate']['enabled'] and c['t3ReleaseBaseUrl'].rstrip('/') != fork_downloads(c):
        raise machine_file.MachineFileError(
            f'{where}.t3ReleaseBaseUrl: is {c["t3ReleaseBaseUrl"]}, but autoUpdate follows the releases of '
            f'{c["autoUpdate"]["follow"]}: set it to {fork_downloads(c)} (an update installs from there what it finds '
            'there), or turn autoUpdate off')
    if not any(':' not in n for n in c['nameservers']):
        raise machine_file.MachineFileError(f'{where}.nameservers: at least one IPv4 address (the agent\'s network '
                                            'namespace reaches the internet over IPv4 only)')
    if not any(':' not in p for p in c['peers']):
        raise machine_file.MachineFileError(f'{where}.peers: at least one IPv4 address (T3\'s port is forwarded into '
                                            'the agent\'s network namespace over IPv4 only)')
    if c['keepUserManager'] and c['platform'] != 'linux':
        raise machine_file.MachineFileError(f'{where}.keepUserManager: only with "platform": "linux" (WSL2 masks '
                                            'the agent\'s user manager)')
    if c['keepUserManager'] and (c['sudoHelpers'] or c['sudoRules']):
        raise machine_file.MachineFileError(
            f'{where}.keepUserManager: not with sudoHelpers or sudoRules. With its user manager (and rootless '
            'Docker) the agent can run code outside T3\'s unit, where NoNewPrivileges does not hold, so a sudo rule '
            'would be its own to use: drop the sudo rules, or keepUserManager')
    bad = next((r for r in c['sudoRules'] if rule_commands(c['agentUser'], r) is None), None)
    if bad is not None:
        raise machine_file.MachineFileError(
            f'{where}.sudoRules: {bad!r} is not `{c["agentUser"]} HOST=(RUNAS) [TAG:] COMMAND[, COMMAND]`: HOST ALL '
            'or a host name, RUNAS ALL or user names, no alias, no SETENV, each COMMAND an absolute path with plain '
            'arguments (no wildcard, no ALL)')
    if c['caretakerReport']:
        c['caretakerReport'] = r = machine_file.fields(c['caretakerReport'], REPORT_SPEC, where + '.caretakerReport')
        if r['gid'] == c['agentUid']:
            raise machine_file.MachineFileError(f'{where}.caretakerReport.gid: not the agent\'s own ({c["agentUid"]}): '
                                                'the agent must never have the reporter\'s group')
    if c['giveWay']:
        c['giveWay'] = g = machine_file.fields(c['giveWay'], GIVE_WAY, where + '.giveWay')
        if int(g['cpuQuota'][:-1]) >= int(c['cpuQuota'][:-1]):
            raise machine_file.MachineFileError(f'{where}.giveWay.cpuQuota: less than cpuQuota ({c["cpuQuota"]})')
    global USER, HOME
    USER, HOME = c['agentUser'], c['agentHome']
    return c


def units(c):
    """The kit's units on this machine: UNITS, and the reporter's and the cleanup's when the machine file has them."""
    return UNITS + (REPORT_UNITS if c['caretakerReport'] else ()) + (CLEANUP_UNITS[:1] if c['checkoutCleanup'] else ())


def timers(c):
    """The kit's timers on this machine, enabled and running with T3."""
    return TIMERS + (REPORT_UNITS[1:] if c['caretakerReport'] else ())


def report_group_problem(c):
    """Why the reporter's group is not REPORT_GROUP with the machine file's gid and no members (none of another
    name has that gid), or None. Missing is fine before setup (need=False): setup makes it."""
    r = c['caretakerReport']
    _, groups = users()
    have = gid(REPORT_GROUP)
    if have is not None and have != r['gid']:
        return f'group {REPORT_GROUP} has gid {have}, not caretakerReport.gid {r["gid"]}: set one to the other'
    try:
        with open(ROOT + '/etc/group', encoding='utf-8') as f:
            other = next((p[0] for p in (line.split(':') for line in f)
                          if len(p) > 2 and p[2] == str(r['gid']) and p[0] != REPORT_GROUP), None)
    except FileNotFoundError:
        other = None
    if other:
        return f'gid {r["gid"]} (caretakerReport.gid) is group {other}\'s: pick a free gid'
    if groups.get(REPORT_GROUP):
        return f'group {REPORT_GROUP} has members ({", ".join(groups[REPORT_GROUP])}): it must have none'
    return None


def fork_downloads(c):
    """Where the followed fork's release files are (GitHub's release downloads)."""
    return f'https://github.com/{c["autoUpdate"]["follow"]}/releases/download'


def semver_key(version):
    """A sort key in semver order, as T3's updaters compare (packages/shared/src/semver.ts compareSemverVersions):
    X.Y.Z as numbers, a pre-release below its release, its parts one by one (numbers as numbers and below words,
    words as text, a shorter list first when the rest is equal). The fork's nightly X.Y.Z-nightly.D.R.fork.N sorts
    above its stable X.Y.Z-fork.N ("nightly" > "fork"), as in .github/scripts/fork-channel.sh."""
    m = VERSION.fullmatch(version)
    parts = m[4][1:].split('.') if m[4] else []
    return (tuple(map(int, m.groups()[:3])), not parts,
            tuple((0, int(p), '') if p.isdigit() else (1, 0, p) for p in parts))


def release_track(version):
    """T3's update track of a version (cliReleaseChannelOf): nightly or preview for X.Y.Z-nightly|preview.D.N,
    stable for every other one, the fork's builds too."""
    m = re.fullmatch(r'[^-+]+-(nightly|preview)\.\d{8}\.\d+', version)
    return m[1] if m else 'stable'


def latest_version(latest):
    """The version of the followed fork's latest release (github.com/OWNER/NAME/releases/latest as JSON: GitHub's
    latest is published and not a pre-release; fork-release.yml marks each release it publishes latest) when T3 can
    take it: tagged vX.Y.Z[-...] and on the stable track; else None."""
    tag = latest.get('tag_name') if isinstance(latest, dict) else None
    version = tag[1:] if isinstance(tag, str) and tag.startswith('v') else ''
    return version if VERSION.fullmatch(version) and release_track(version) == 'stable' else None


def arch():
    """The release archives' name for this machine (scripts/build-cli-archive.ts), or None."""
    return {'x86_64': 'x64', 'amd64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(os.uname().machine.lower())


def runtime(c):
    """T3's version folder (root's, install_t3 unpacks it); the unit runs its `t3`."""
    return f'{T3}/runtime/versions/{c["t3Version"]}'


def masks(c):
    """Units the kit masks: WSL's binfmt handler, cron, at, ssh (WSL2 only: on linux they are the owner's) and the
    agent's systemd user manager (with it masked, no login of the agent, no linger and no user unit runs anything
    outside T3's unit), but on linux with keepUserManager (the agent's linger and rootless Docker work)."""
    return (MASKS if c['platform'] == 'wsl2' else []) + \
        ([] if c['keepUserManager'] else [f'/etc/systemd/system/user@{c["agentUid"]}.service'])


def dropin_dirs(unit):
    """Every drop-in folder name systemd reads for unit: its own, its type's and each dash prefix's."""
    name, kind = unit.rsplit('.', 1)
    parts = name.split('-')
    return [unit + '.d', kind + '.d'] + ['-'.join(parts[:i]) + f'-.{kind}.d' for i in range(1, len(parts))]


# Windows' drives and WSL's own mounts (/mnt/c, /mnt/wsl, /mnt/wslg; also one mounted while T3 runs) on WSL2: an empty
# read-only tmpfs over /mnt, not InaccessiblePaths= (#1771). On WSL, Claude Code first looks for Windows' policy folder
# (WINDOWS_POLICY): "permission denied" there makes it skip all its managed settings (MANAGED, the guard hooks), "no
# such file" makes it go on to them.
NO_DRIVES = 'TemporaryFileSystem=/mnt:ro'
WINDOWS_POLICY = '/mnt/c/Program Files/ClaudeCode'
MANAGED = '/etc/claude-code'
# What else the unit hides of WSL's own paths: WSL's sockets, X and its GPU driver folders (/usr/lib/wsl).
HIDDEN = 'InaccessiblePaths=-/run/WSL -/tmp/.X11-unix -/usr/lib/wsl -/run/tailscale'
# `gpu` on (README "GPU access"): those lines instead, in this order, and nothing else changes. /usr/lib/wsl becomes an
# empty read-only tmpfs with only WSL's GPU libraries (lib: libcuda.so.1, libdxcore.so, nvidia-smi, ...) and the
# Windows GPU driver store (drivers: NVIDIA's container toolkit needs libcuda.so.1.1, nvcubins.bin and more from it)
# bound in, read-only. /dev/dxg (WSL's GPU channel to Windows) needs two lines: PrivateDevices=yes leaves it out of
# the unit's /dev (BindPaths puts the node back) and makes the device policy closed (DeviceAllow opens this one
# device). A missing path or device is skipped ("-"), so T3 still starts on a PC whose WSL has no GPU.
GPU = ('InaccessiblePaths=-/run/WSL -/tmp/.X11-unix -/run/tailscale',
       'TemporaryFileSystem=/usr/lib/wsl:ro',
       'BindReadOnlyPaths=-/usr/lib/wsl/lib -/usr/lib/wsl/drivers',
       'BindPaths=-/dev/dxg',
       'DeviceAllow=/dev/dxg rw')


# linux, `gpu` on (#1027): NVIDIA's device nodes instead, and nothing else (a plain box has no /dev/dxg and no
# /usr/lib/wsl; its driver's libraries are in /usr, which the unit already reads). Same two lines per node as /dev/dxg
# (BindPaths puts the node in the unit's private /dev, DeviceAllow opens it), each skipped when missing ("-"). The list
# is fixed, not read from /dev by setup: the driver makes some nodes only on first use (nvidia-uvm, nvidia-caps), and
# a unit that changed with /dev would fail its file wall (and so stop T3) each time one appears. Cards: the first
# NVIDIA_CARDS. /dev/nvidia-caps (MIG access files, root's alone by default) is bound as a folder, so it is opened by
# its device class (the driver's "nvidia-caps" in /proc/devices), which holds just those files.
NVIDIA_CARDS = 16
NVIDIA = tuple(f'/dev/nvidia{i}' for i in range(NVIDIA_CARDS)) + \
    ('/dev/nvidiactl', '/dev/nvidia-modeset', '/dev/nvidia-uvm', '/dev/nvidia-uvm-tools')
NVIDIA_CAPS = '/dev/nvidia-caps'
LINUX_GPU = ('BindPaths=' + ' '.join('-' + p for p in NVIDIA + (NVIDIA_CAPS,)),
             *(f'DeviceAllow={p} rw' for p in NVIDIA),
             'DeviceAllow=char-nvidia-caps rw')
GPU_NODE = re.compile(r'/dev/(dxg|nvidia[^/]*|nvidia-caps/[^/]+)')   # a GPU device node, of either kind


def gpu_lines(text, platform='wsl2'):
    """Whether a unit text has GPU access: True (every GPU line of platform: wsl2's not HIDDEN), False (no GPU line;
    wsl2: HIDDEN) or None (a mix, or the other kind's lines: neither the kit's unit with the setting on nor off)."""
    lines = set(text.splitlines())
    if platform == 'wsl2':
        has = [g in lines for g in GPU]
        if any(g in lines for g in LINUX_GPU):
            return None
        return True if all(has) and HIDDEN not in lines else False if not any(has) and HIDDEN in lines else None
    has = [g in lines for g in LINUX_GPU]
    return None if any(g in lines for g in GPU[1:]) or any(has) and not all(has) else all(has)


def gpu_granted(c, path):
    """Whether T3's unit gives path (a GPU_NODE) with the machine file's `gpu` setting as it is."""
    if not c['gpu']:
        return False
    if c['platform'] == 'wsl2':
        return path == '/dev/dxg'
    return path in NVIDIA or path.startswith(NVIDIA_CAPS + '/')


def sandbox(c):
    """The unit's walls, one `Key=value` each: T3's unit runs under them, and so does `pc-agents as-agent`. On linux
    the owner's homes (and /run/user) are hidden, not only read-only, removable media too, and the unit alone reads
    the machine file's nameservers (the host's resolver is the owner's; the firewall drops the loopback stub)."""
    if c['platform'] == 'wsl2':
        home = ['ProtectHome=read-only', f'ReadWritePaths={HOME}']
        hide = (NO_DRIVES, *(GPU if c['gpu'] else (HIDDEN,)))
    else:
        # keepUserManager: its rootless Docker's socket alone, when there ("-"); never the runtime folder, which
        # holds the user manager's own sockets (bus, systemd/private: a way to start anything outside the unit)
        run = f' -/run/user/{c["agentUid"]}/docker.sock' if c['keepUserManager'] else ''
        home = ['ProtectHome=tmpfs', f'BindPaths={HOME}{run}',
                f'BindReadOnlyPaths={STATE}/resolv.conf:/etc/resolv.conf']
        hide = ('InaccessiblePaths=-/mnt -/media -/run/media -/tmp/.X11-unix -/run/tailscale -/run/docker.sock '
                '-/run/containerd', *(LINUX_GPU if c['gpu'] else ()))
    return [
        f'Slice={SLICE}',
        'UMask=0077',
        f'MemoryMax={c["memoryMax"]}',
        f'CPUQuota={c["cpuQuota"]}',
        'NoNewPrivileges=yes',
        'ProtectSystem=strict',
        *home,
        'PrivateTmp=yes',
        'PrivateDevices=yes',
        'PrivateIPC=yes',
        'ProtectProc=invisible',
        *hide,
        f'IPAddressDeny={" ".join(BLOCKED4 + BLOCKED6)}',
        # HOST_IP: what T3 sees as the source when the host masquerades a peer's forwarded connection (Tailscale's
        # own rules can); the firewall's agent_in chain drops everything the agent starts towards it
        f'IPAddressAllow={" ".join(c["peers"] + c["allow"] + [HOST_IP + "/32"])}',
        f'NetworkNamespacePath={NETNS_PATH}',
        'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK',
        'SystemCallFilter=~io_uring_setup:ENOSYS io_uring_enter:ENOSYS io_uring_register:ENOSYS',
        'SystemCallArchitectures=native',
        'RestrictNamespaces=yes',
        'RestrictSUIDSGID=yes',
        'RestrictRealtime=yes',
        'LockPersonality=yes',
        'ProtectKernelTunables=yes',
        'ProtectKernelModules=yes',
        'ProtectKernelLogs=yes',
        'ProtectControlGroups=yes',
        'ProtectClock=yes',
        'ProtectHostname=yes',
    ]


def nft_set(items):
    return '{ ' + ', '.join(items) + ' }'


def no_overlap(items):
    """items (networks of one IP version) without those inside an earlier or wider one: nft refuses overlapping set
    elements."""
    nets = [ipaddress.ip_network(a, strict=False) for a in items]
    return [a for i, (a, n) in enumerate(zip(items, nets))
            if not any(o.supernet_of(n) and (o != n or j < i) for j, o in enumerate(nets) if j != i)]


def firewall(c):
    """firewall.nft: two tables, each replaced whole on every load. agent_out: the agent's own connections outside its
    namespace (its user manager's, keepUserManager), by uid: no localhost (but devPorts with keepUserManager), no
    blocked range but `allow`. agent_forward: what the agent's namespace sends out (IPv4: the same walls) and the only
    connections into it, to T3's port from `peers` and `allow` alone (T3 inside cannot tell who connects: a peer
    masqueraded by Tailscale reaches it as HOST_IP, so this is the only check of the source). agent_in: nothing the
    namespace starts reaches the host itself (but devPorts at HOST_IP with keepUserManager). agent_dnat: T3's port
    on the host's own addresses goes to the namespace (in a table ip of its own, NAT_TABLE: `fib` there needs only
    nft_fib_ipv4, which WSL2's kernel has, not nft_fib_inet); agent_snat: the namespace's traffic leaves as the host's.
    The caretaker reporter sends as root (skuid != the agent's): its unit's IPAddressAllow keeps it to that host."""
    allow4 = no_overlap([a for a in c['allow'] if ':' not in a])
    allow6 = no_overlap([a for a in c['allow'] if ':' in a])
    from4 = no_overlap([a for a in c['peers'] + c['allow'] if ':' not in a])   # a peer may be inside an allowed net
    port, dev, kept = c['port'], dev_ports(c), c['keepUserManager']
    h, dnat = f'"{VETH_HOST}"', f'fib daddr type local tcp dport {port} dnat to {AGENT_IP}'
    rules = {
        'agent_out': ('filter hook output priority filter', [
            f'meta skuid != {c["agentUid"]} accept', 'ct state established,related accept',
            *([f'oifname "lo" tcp dport {{ {dev} }} accept'] if kept else []), 'oifname "lo" drop',
            *([f'ip daddr {nft_set(allow4)} accept'] if allow4 else []),
            *([f'ip6 daddr {nft_set(allow6)} accept'] if allow6 else []),
            f'ip daddr {nft_set(BLOCKED4)} drop', f'ip6 daddr {nft_set(BLOCKED6)} drop']),
        'agent_forward': ('filter hook forward priority filter', [
            f'iifname {h} ct state established,related accept',
            *([f'iifname {h} ip daddr {nft_set(allow4)} accept'] if allow4 else []),
            f'iifname {h} ip daddr {nft_set(BLOCKED4)} drop', f'iifname {h} meta nfproto ipv4 accept', f'iifname {h} drop',
            f'oifname {h} ct state established,related accept',
            *([f'oifname {h} ct status dnat ip saddr {nft_set(from4)} tcp dport {port} accept'] if from4 else []),
            f'oifname {h} drop']),
        'agent_in': ('filter hook input priority filter', [
            f'iifname {h} ct state established,related accept',
            *([f'iifname {h} ip daddr {HOST_IP} tcp dport {{ {dev} }} accept'] if kept else []), f'iifname {h} drop']),
        'agent_snat': ('nat hook postrouting priority srcnat', [f'ip saddr {AGENT_IP} oifname != {h} masquerade']),
    }
    nat = {
        'agent_dnat': ('nat hook prerouting priority dstnat', [f'iifname != {h} {dnat}']),
        'agent_dnat_local': ('nat hook output priority dstnat', [f'ip daddr != 127.0.0.0/8 {dnat}']),
    }

    def table(family, name, chains):
        return f'table {family} {name}\ndelete table {family} {name}\ntable {family} {name} {{\n' + ''.join(
            f'\tchain {chain} {{\n\t\ttype {hook}; policy accept;\n' + ''.join(f'\t\t{r}\n' for r in body) + '\t}\n'
            for chain, (hook, body) in chains.items()) + '}\n'
    return HEAD + table('inet', TABLE, rules) + table('ip', NAT_TABLE, nat)


def report_files(c):
    """The reporter's files (caretakerReport): its known_hosts (the caretaker's host key alone) and its units. It
    runs as root, takes everything from its command line (root's, from the machine file; never the agent's
    ~/.config/caretaker/report.json), sees the agent's home read-only, and reaches the caretaker's host alone. It
    reads the list and pins through `caretaker` run as the agent's uid with REPORT_GROUP alone (--gather-as: git never
    runs as root on the agent's checkouts) and sends them itself, so the key and the ssh client stay in root's
    processes: the agent can neither signal nor read them, nor get a core dump of them (a crash of a process of its
    own uid gives it one, ptrace or not). It can stop the reading process (its uid), never trace or change it (that
    needs the same group too)."""
    r = c['caretakerReport']
    if not r:
        return {}
    ssh = ' '.join(['/usr/bin/ssh', '-F', 'none', '-p', str(r['port']), '-i', REPORT_KEY, '-o', 'IdentitiesOnly=yes',
                    '-o', f'UserKnownHostsFile={REPORT_HOSTS}', '-o', 'GlobalKnownHostsFile=/dev/null',
                    '-o', 'StrictHostKeyChecking=yes', '-o', 'UpdateHostKeys=no', '-o', 'BatchMode=yes',
                    '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15', f'{r["user"]}@{r["host"]}'])
    args = ' '.join([f'--gather-as {USER}:{REPORT_GROUP}', f'--ssh "{ssh}"', *r['globs'],
                     *(f'--pins {g}' for g in r['pins']), *(f'--pin-names {g}' for g in r['pinNames'])])
    hosts = f'[{r["host"]}]:{r["port"]} {r["hostKey"]}\n' if r['port'] != 22 else f'{r["host"]} {r["hostKey"]}\n'
    sd = '/etc/systemd/system/'
    return {
        REPORT_HOSTS: (hosts, 0o644),
        sd + REPORT_UNITS[0]: (HEAD + f'''[Unit]
Description=caretaker reporter {r["name"]}: the agent's worktree list to the caretaker (pc-agents kit)
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
Environment=HOME={HOME} PATH=/usr/bin:/bin GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
ExecStart=/usr/bin/python3 -I -B {CARETAKER} report {args}
TimeoutStartSec=2min
Nice=10
MemoryMax=512M
UMask=0077
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_SETUID CAP_SETGID
ProtectSystem=strict
ProtectHome=tmpfs
BindReadOnlyPaths={HOME}
InaccessiblePaths=-/mnt -/media -/run/media -/tmp/.X11-unix -/run/tailscale -/run/docker.sock -/run/containerd
PrivateTmp=yes
PrivateDevices=yes
PrivateIPC=yes
ProtectProc=invisible
IPAddressDeny=any
IPAddressAllow={r["host"]}/32
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
RestrictNamespaces=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
SystemCallArchitectures=native
''', 0o644),
        # every minute after the last run ended (a slow one never overlaps the next)
        sd + REPORT_UNITS[1]: (HEAD + f'[Unit]\nDescription=caretaker reporter {r["name"]} every minute\n\n[Timer]\n'
                               'OnActiveSec=30s\nOnUnitInactiveSec=1min\nAccuracySec=5s\n\n[Install]\n'
                               'WantedBy=timers.target\n', 0o644),
    }


def cleanup_files(c):
    """checkout-cleanup's unit (checkoutCleanup): the release's copy, started by an event, run as the agent, under T3's own walls
    (only the agent's home writable, the agent's network namespace and firewall), reading the agent's own settings
    file. Only while T3 runs (Requisite=), and stopped with it: a walls check that stops T3 stops it too. Not PartOf=,
    which also passes on T3's restarts (setup, an update) and would cut a run mid-delete."""
    if not c['checkoutCleanup']:
        return {}
    walls = '\n'.join(sandbox(c))
    sd = '/etc/systemd/system/'
    return {
        sd + CLEANUP_UNITS[0]: (HEAD + f'''[Unit]
Description=checkout-cleanup: the agent's finished checkouts deleted (pc-agents kit)
Requisite={UNIT}
After={UNIT}
StopPropagatedFrom={UNIT}

[Service]
Type=oneshot
User={USER}
Group={USER}
Environment=HOME={HOME} PATH={HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin
WorkingDirectory={HOME}
ExecStart=/usr/bin/python3 -I -B {OPT}/current/checkout-cleanup/bin/checkout-cleanup run --config {HOME}{CLEANUP_CONFIG}
TimeoutStartSec=2h
Nice=10
{walls}
''', 0o644),
    }


def vm_files(c):
    """The VM's memory settings file (VM_SYSCTL; wsl2 only). T3 does not run with it: no restart for it."""
    if c['platform'] != 'wsl2':
        return {}
    why = '# Room in the WSL VM for wsl.exe connections (fork-kit/pc-agents/README.md, "Memory for wsl.exe")\n'
    return {VM_SYSCTL: (HEAD + why + ''.join(f'{key} = {value}\n' for key, value in VM_SETTINGS), 0o644)}


def load_vm_settings(c):
    """Set VM_SETTINGS in the running kernel now (wsl2 only), as the file says; why not, or None."""
    if c['platform'] != 'wsl2':
        return None
    for key, value in VM_SETTINGS:
        path = '/proc/sys/' + key.replace('.', '/')
        try:   # written in place: /proc takes no new file and rename
            with open(ROOT + path, 'w', encoding='ascii') as f:
                f.write(value + '\n')
        except OSError as e:
            return f'cannot set {key} ({path}): {e}'
    return None


def render(c):
    """{path: (text, mode)} of every file the kit owns, from the config alone (the same every run)."""
    settings = {**KIT_SETTINGS, **c['lockedSettings']}
    policy = {'schemaVersion': 1, 'organization': c['organization'],
              'settings': {k: {'value': v, 'locked': True} for k, v in settings.items()},
              'limits': {'maxRuntimeMode': c['maxRuntimeMode'], 'connect': False, 'webhookTasks': False,
                         'browserCookieImport': False, 'updates': {'mode': 'off'}}}
    nft = firewall(c)
    walls = '\n'.join(sandbox(c))
    if c['platform'] == 'wsl2':
        # Leave the service root empty for controllers. ProtectControlGroups still covers every other unit.
        # Only the main T3 service delegates. The transient as-agent and cleanup services have no writable path.
        walls += (f'\nDelegate=memory\nDelegateSubgroup=heavy-agents\n'
                  f'ReadWritePaths=/sys/fs/cgroup/{SLICE}/{UNIT}')
    # keepUserManager: after the agent's user manager, whose runtime folder holds the Docker socket the unit binds
    after = f'After=user@{c["agentUid"]}.service\n' if c['keepUserManager'] else ''
    unit = HEAD + f'''[Unit]
Description=T3 Code for agents, walled (pc-agents kit)
Wants=network-online.target
# the agent's network namespace (NetworkNamespacePath= below) must be there before systemd starts the unit: NETWORK
# makes it before every start, restarts too. Wants=, not Requires=: a NETWORK that failed fails this start only where
# the namespace is missing (systemd cannot join it), and Restart= below tries again, NETWORK first
Wants={NETWORK}
After=network-online.target {NETWORK}
{after}# any failure but a policy T3 cannot apply (77, below): give up after 5 starts in 10 minutes
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
User={USER}
Group={USER}
# every address of the agent's namespace (its loopback and the veth), by name: T3CODE_LAN's private-network check would
# close every connection, as it refuses a link-local end (AGENT_IP) and sees only HOST_IP; the firewall checks sources
Environment=HOME={HOME} T3CODE_HOME={HOME}/.t3 T3CODE_PORT={c["port"]} T3CODE_HOST=0.0.0.0
Environment=PATH={HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin SHELL=/bin/bash
# in the host's network namespace (where the firewall, the routes and the other units are), not the agent's
ExecStartPre=+{HOST_NS}{CHECK} load-firewall
ExecStartPre=+{HOST_NS}{CHECK} check
# last: systemd joined {NETNS_PATH} as it was when this start began, so a namespace load-firewall made again above is
# not the one T3 would run in (an old one, or the host's): fail this start, Restart= then starts T3 in the new one
ExecStartPre=/bin/sh -c '[ "$$(/usr/bin/stat -Lc %%d:%%i /proc/self/ns/net)" = "$$(/usr/bin/stat -Lc %%d:%%i {NETNS_PATH})" ] || {{ echo "T3 would not run in {NETNS_PATH} as it is now: starting again" >&2; exit 1; }}'
ExecStart={runtime(c)}/t3 serve
Restart=on-failure
RestartSec=30
# 77: T3 cannot apply the managed policy; a restart cannot fix that
RestartPreventExitStatus=77
# 130: T3's own exit on SIGTERM (a stop), not a failure (#1047); restarted all the same when the SIGTERM was not
# systemd's stop (an agent's kill or pkill in the unit): systemd never restarts after `systemctl stop`
SuccessExitStatus=130
RestartForceExitStatus=130
{walls}

[Install]
WantedBy=multi-user.target
'''
    wsl = HEAD + ('[boot]\nsystemd=true\n[automount]\nenabled=false\nmountFsTab=false\n[interop]\nenabled=false\n'
                  'appendWindowsPath=false\n[network]\ngenerateResolvConf=false\n[user]\ndefault=root\n')
    sd = '/etc/systemd/system/'
    resolv = HEAD + ''.join(f'nameserver {n}\n' for n in c['nameservers'])
    host = {'/etc/wsl.conf': (wsl, 0o644), '/etc/resolv.conf': (resolv, 0o644)} if c['platform'] == 'wsl2' else \
        {STATE + '/resolv.conf': (resolv, 0o644), SSHD_CONF: (HEAD + f'DenyUsers {USER}\n', 0o644)}
    return {
        **host,
        '/etc/t3code/policy.json': (json.dumps(policy, indent=2, sort_keys=True) + '\n', 0o644),
        STATE + '/firewall.nft': (nft, 0o644),
        sd + UNIT: (unit, 0o644),
        # A check that does not succeed, even one that cannot start or crashes before it can stop T3, stops T3.
        # After T3's unit: a check started while T3 is still starting (slow network at boot) waits for that start,
        # instead of failing on a firewall not loaded yet and stopping T3 before it ran.
        sd + WALLS + '.service': (HEAD + f'[Unit]\nDescription=pc-agents walls check\nAfter={UNIT}\n\n[Service]\n'
                                  f'Type=oneshot\nTimeoutStartSec=5min\nExecStart={CHECK} check --enforce\n'
                                  'ExecStopPost=/bin/sh -c \'[ "$$SERVICE_RESULT" = success ] || '
                                  f'exec /usr/bin/systemctl stop {UNIT} "{AS_AGENT}-*.service"\'\n', 0o644),
        # Before T3's unit (Wants=): the firewall and the agent's network namespace, before every start of T3
        # (no RemainAfterExit: done, it is inactive again, so the next start or restart of T3 runs it again)
        sd + NETWORK: (HEAD + '[Unit]\nDescription=pc-agents agent firewall and network namespace\n'
                       f'Before={UNIT}\n\n[Service]\nType=oneshot\n'
                       f'ExecStart={CHECK} load-firewall\n', 0o644),
        sd + WALLS + '.timer': (HEAD + '[Unit]\nDescription=pc-agents walls check every 2 minutes\n\n[Timer]\n'
                                'OnActiveSec=1min\nOnUnitActiveSec=2min\nAccuracySec=10s\n\n[Install]\n'
                                'WantedBy=timers.target\n', 0o644),
        # The automatic update (autoUpdate in the machine file; off: it says so and does nothing). Root's, from the
        # installed kit: it reads only root's files, the release list and T3's own answer. Not After= T3's unit: it
        # restarts T3 itself (through setup). Its time limit covers the download's 30 minutes, setup and the check.
        sd + UPDATE + '.service': (HEAD + '[Unit]\nDescription=pc-agents automatic T3 update (autoUpdate)\n'
                                   'Wants=network-online.target\nAfter=network-online.target\n\n[Service]\n'
                                   f'Type=oneshot\nTimeoutStartSec=2h\nExecStart={CHECK} auto-update\n', 0o644),
        # Hourly, spread over 20 minutes; 10 minutes after a start of the distro (finishes an update a stop cut).
        sd + UPDATE + '.timer': (HEAD + '[Unit]\nDescription=pc-agents automatic T3 update, hourly\n\n[Timer]\n'
                                 'OnActiveSec=10min\nOnUnitActiveSec=1h\nRandomizedDelaySec=20min\n\n[Install]\n'
                                 'WantedBy=timers.target\n', 0o644),
        **report_files(c),
        **cleanup_files(c),
        **vm_files(c),
    }


def sha(text):
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def file_sha(path):
    h = hashlib.sha256()
    with open(ROOT + path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def record():
    """{path: {sha256, ...}} of the record: one hash per path, two while setup replaces a file (old and new)."""
    out = {}
    try:
        with open(ROOT + RECORD, encoding='utf-8') as f:
            for line in f:
                if '\t' in line:
                    h, path = line.rstrip('\n').split('\t', 1)
                    out.setdefault(path, set()).add(h)
    except FileNotFoundError:
        pass
    return out


def save(path, text):
    """Write a small state file whole (new file, one rename) unless it already says text."""
    real = ROOT + path
    try:
        with open(real, encoding='utf-8') as f:
            if f.read() == text:
                return
    except (FileNotFoundError, UnicodeDecodeError):
        pass
    os.makedirs(os.path.dirname(real), mode=0o755, exist_ok=True)
    with open(real + '.new', 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(real + '.new', real)


def nft_listing():
    """What the kernel lists of the kit's two tables (firewall()), or None when one is not loaded."""
    out = []
    for family, name in (('inet', TABLE), ('ip', NAT_TABLE)):
        r = run(['/usr/sbin/nft', 'list', 'table', family, name])
        if r.returncode != 0:
            return None
        out.append(r.stdout)
    return ''.join(out)


def load_firewall():
    """Load firewall.nft and save its hash with what the kernel then lists, so the check can tell that the loaded
    table is this file's (any change by anyone, or an older file left loaded, differs). Returns why not, or None."""
    body = file_sha(STATE + '/firewall.nft')
    r = run(['/usr/sbin/nft', '-f', STATE + '/firewall.nft'])
    listing = nft_listing() if r.returncode == 0 else None
    if listing is None:
        return f'cannot load {STATE}/firewall.nft: {(r.stderr or r.stdout).strip()[-300:]}'
    save(LOADED, f'{body}\n{listing}')
    return ensure_network()


def ensure_network():
    """Make the agent's network namespace and its link to the host as NETNS's comment says, fixing what is missing or
    left over (a stopped run, a distro restart); what already holds is kept (T3 may run in the namespace). Returns why
    not, or None."""
    def ip(*argv):
        r = run([IP, *argv], timeout=30)
        return None if r.returncode == 0 else f'ip {" ".join(argv)}: {(r.stderr or r.stdout).strip()[-200:]}'
    if not os.path.exists(ROOT + IP):
        return f'{IP} is missing (install iproute2)'
    ns, host = netns_id(NETNS_PATH), netns_id('/proc/1/ns/net')
    if host is None or netns_id('/proc/self/ns/net') != host:   # else `ip` below would change another namespace
        return 'load-firewall runs in the host\'s network namespace only (that of pid 1)'
    # missing, a left-over file that is no namespace, or any namespace this did not make (the host's own, `ip netns
    # attach`, or another process's): the veth and the default route below would go there
    if ns is None or ns == host or ns[0] != host[0] or made_netns() != ns or ip('-n', NETNS, 'link', 'show', 'lo'):
        ip('netns', 'delete', NETNS)
        if why := ip('netns', 'add', NETNS):
            return why
        if (ns := netns_id(NETNS_PATH)) is None or ns == host:
            return f'ip netns add {NETNS} made no namespace of its own at {NETNS_PATH}'
        save(NETNS_MADE, f'{ns[0]} {ns[1]}\n')
    if ip('-n', NETNS, 'link', 'show', VETH_AGENT):   # a new namespace, or its veth gone: a host end left is stale
        ip('link', 'delete', VETH_HOST)
        if why := ip('link', 'add', VETH_HOST, 'type', 'veth', 'peer', 'name', VETH_AGENT, 'netns', NETNS):
            return why
    for argv in (('addr', 'replace', HOST_IP + '/30', 'dev', VETH_HOST), ('link', 'set', VETH_HOST, 'up'),
                 ('-n', NETNS, 'link', 'set', 'lo', 'up'),
                 ('-n', NETNS, 'addr', 'replace', AGENT_IP + '/30', 'dev', VETH_AGENT),
                 ('-n', NETNS, 'link', 'set', VETH_AGENT, 'up'),
                 ('-n', NETNS, 'route', 'replace', 'default', 'via', HOST_IP)):
        if why := ip(*argv):
            return why
    try:   # written in place: /proc takes no new file and rename
        with open(ROOT + IP_FORWARD, 'w', encoding='ascii') as f:
            f.write('1\n')
    except OSError as e:
        return f'cannot turn on IPv4 forwarding ({IP_FORWARD}): {e}'
    return None


def netns_id(path):
    """(device, inode) of the network namespace at path (a /run/netns name or a /proc/PID/ns/net), or None."""
    try:
        st = os.stat(ROOT + path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def made_netns():
    """(device, inode) NETNS_MADE holds (NETNS_PATH's when load-firewall made it), or None."""
    try:
        with open(ROOT + NETNS_MADE, encoding='ascii') as f:
            dev, ino = f.read().split()
        return int(dev), int(ino)
    except (OSError, ValueError):
        return None


def network_problem(before_enable=False):
    """Why NETNS is not the agent's own network namespace with T3 in it, or None. before_enable: T3 has not started."""
    ns, host = netns_id(NETNS_PATH), netns_id('/proc/1/ns/net')
    if ns is None or host is None or ns[0] != host[0] or ns == host or made_netns() != ns:
        return f'{NETNS_PATH} is not the network namespace pc-agents load-firewall made (it makes it again)'
    if before_enable:
        return None
    pid = seen = None
    for _ in range(2):   # T3 restarting between the looks (its pid gone, or a new one): once more
        pid = props(run(['/usr/bin/systemctl', 'show', '-p', 'MainPID', UNIT]).stdout).get('MainPID', '0')
        if pid in ('', '0') or (seen := netns_id(f'/proc/{pid}/ns/net')) == ns:
            return None
    if seen is None:   # still unreadable: a T3 that is ending; its next start checks the namespace (the unit's last step)
        return None
    return f'T3 (pid {pid}) does not run in {NETNS_PATH}; restart it: systemctl restart {UNIT}'


def network_notes():
    """Why the agent's namespace may have no network although every wall holds (the check shows them, they fail
    nothing: the agent offline is no hole): its link out is gone, or another forward chain drops by default (rootful
    Docker, ufw; on WSL2 also one in another distro: one network stack for all), dropping the agent's traffic whatever
    the kit's chain accepts. iptables-legacy's chains are not seen."""
    notes = []
    try:
        with open(ROOT + IP_FORWARD, encoding='ascii') as f:
            forward = f.read().strip()
    except OSError:
        forward = None
    if forward != '1' or not os.path.exists(f'{ROOT}/sys/class/net/{VETH_HOST}'):
        notes.append(f'no link out ({VETH_HOST} gone or IPv4 forwarding off): pc-agents load-firewall makes it again')
    r = run(['/usr/sbin/nft', 'list', 'chains'])
    table, chain = 'none', None
    drops = []
    for line in r.stdout.splitlines() if r.returncode == 0 else ():
        if m := re.match(r'table (\S+ \S+) \{', line.strip()):
            table = m.group(1)
        elif m := re.match(r'chain (\S+) \{', line.strip()):
            chain = m.group(1)
        elif 'hook forward' in line and 'policy drop;' in line and table.split()[0] in ('ip', 'ip6', 'inet'):
            drops.append(f'{table} {chain}')
    if drops:
        notes.append(f'a forward chain drops by default ({", ".join(drops)}): unless it accepts {VETH_HOST} both '
                     'ways, the agent has no network (README, Limits)')
    return notes


def lstat(path):
    try:
        return os.lstat(ROOT + path)
    except FileNotFoundError:
        return None


def safe(path, st, kind):
    """Why path (stat st) is not what kind says (S_ISREG etc.), owned by OWNER, writable by it alone; or None."""
    if st is None:
        return f'{path} is missing'
    if not kind(st.st_mode) or st.st_uid != OWNER or st.st_mode & 0o022:
        return f'{path} is not owned by uid {OWNER} and writable by it alone (or is the wrong kind of file)'
    return None


def users():
    """{name: (uid, gid)} of the passwd file, and {group: [members]}."""
    def rows(path):
        try:
            with open(ROOT + path, encoding='utf-8') as f:
                return [line.rstrip('\n').split(':') for line in f if line.count(':') >= 3]
        except FileNotFoundError:
            return []
    return ({r[0]: (int(r[2]), int(r[3])) for r in rows('/etc/passwd') if r[2].isdigit() and r[3].isdigit()},
            {r[0]: [m for m in r[3].split(',') if m] for r in rows('/etc/group')})


def passwd_field(name, index):
    """Field index of name's line in the passwd file (5: home, 6: login shell), or None."""
    try:
        with open(ROOT + '/etc/passwd', encoding='utf-8') as f:
            return next((r[index] for r in (line.rstrip('\n').split(':') for line in f)
                         if r[0] == name and len(r) > index), None)
    except FileNotFoundError:
        return None


def login_shell(name):
    """name's login shell in the passwd file, or None."""
    return passwd_field(name, 6)


def clock():
    """(this boot's id, CLOCK_MONOTONIC in microseconds): systemd's *TimestampMonotonic clock, which no clock change
    or WSL time sync moves."""
    with open(ROOT + BOOT_ID, encoding='ascii') as f:
        return f.read().strip(), time.monotonic_ns() // 1000


def marker():
    """The restart marker's text: when setup last changed something T3 runs with (boot id, monotonic microseconds)."""
    boot, now = clock()
    return f'boot_id={boot} monotonic_us={now}\nsetup changed what T3 runs with; the next good run restarts T3 and ' \
        'removes this. Until then `pc-agents check` fails while a T3 started before this time runs.\n'


def props(text):
    """`systemctl show` output as a dict."""
    return dict(line.split('=', 1) for line in text.splitlines() if '=' in line)


def restart_problem():
    """Why a T3 runs that started before setup's last change (a restart is pending), or None. No marker, or no T3
    process (stopped, or still in its ExecStartPre check): nothing stale runs. Anything unreadable fails."""
    if lstat(PENDING) is None:
        return None
    r = run(['/usr/bin/systemctl', 'show', '-p', 'MainPID,ExecMainStartTimestampMonotonic', UNIT])
    got = props(r.stdout)
    if r.returncode or not re.fullmatch(r'\d+', got.get('MainPID', '')):
        return f'cannot tell whether T3 runs ({(r.stderr or r.stdout).strip()[-200:]})'
    if got['MainPID'] == '0':
        return None
    try:
        with open(ROOT + PENDING, encoding='utf-8', errors='replace') as f:
            m = re.match(r'boot_id=(\S+) monotonic_us=(\d+)\n', f.read())
        boot = clock()[0]
    except OSError as e:
        return f'cannot read {PENDING} or the boot id ({e})'
    started = got.get('ExecMainStartTimestampMonotonic', '')
    if not m or not re.fullmatch(r'[1-9]\d*', started):
        return f'a restart is pending ({PENDING}) and T3\'s start time or the marker\'s cannot be read'
    if m[1] == boot and int(started) <= int(m[2]):   # a marker of an earlier boot is older than any T3 now
        return f'T3 runs as started before setup\'s last change ({PENDING}): run pc-agents setup again'
    return None


def stop_on_signals():
    """SIGTERM and SIGHUP end this process like Ctrl-C does, through run()'s clean-up (its child's group is killed)."""
    def stop(signum, frame):
        raise SystemExit(128 + signum)
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, stop)


def helper_rule(c, line):
    """Whether a sudoers line is exactly `agent ALL=(root) NOPASSWD: H[, H]...`, each H an allow-listed helper
    (sudoHelpers, word for word: sudo runs a command named without arguments with any) that is root's alone. Nothing
    wider: no other user, host, run-as user or tag, no wildcard, no alias."""
    m = re.fullmatch(rf'{USER}\s+ALL\s*=\s*\(root\)\s*NOPASSWD:\s*(.+)', line)
    if not m:
        return False
    helpers = [' '.join(h.split()) for h in m[1].split(',')]
    return all(h in c['sudoHelpers'] and owned_alone(h.split()[0]) for h in helpers)


def owned_alone(path):
    """Whether path, a plain file, and every folder above it are the kit's owner's, writable by it alone."""
    parts = path.split('/')
    folders = ['/'.join(parts[:i]) or '/' for i in range(1, len(parts))]
    return safe(path, lstat(path), stat.S_ISREG) is None and \
        all(safe(d, lstat(d), stat.S_ISDIR) is None for d in folders)


def sudo_problem(c):
    """Why sudo could give the agent more (a sudoers line naming it, its group or uid, or every user; Defaults for it
    or for a helper of it), or None. Harmless inside the unit (NoNewPrivileges), but a way out from anywhere else.
    Only an allow-listed helper's rule passes (helper_rule), or a line the machine file's sudoRules names word for
    word (blanks aside): the owner's, kept as it is, never widened."""
    who = re.compile(rf'(^|[\s,=:!(])(%?{USER}|%?#{c["agentUid"]}|ALL)($|[\s,=:)])')
    # Defaults!<command> lines are checked for the commands of helpers and of listed rules alike (setenv and the like
    # would widen either)
    helpers = {h.split()[0] for h in c['sudoHelpers']} | \
        {x.split()[0] for r in c['sudoRules'] for x in rule_commands(USER, r) or ()}
    # a listed rule passes only while each of its commands is root's alone, as a helper's must be
    allowed = {sudo_line(r) for r in c['sudoRules']
               if all(owned_alone(x.split()[0]) for x in rule_commands(USER, r) or ['/'])}
    found = []
    names = ['/etc/sudoers'] + (['/etc/sudoers.d/' + n for n in sorted(os.listdir(ROOT + '/etc/sudoers.d'))]
                                if os.path.isdir(ROOT + '/etc/sudoers.d') else [])
    for path in names:
        try:
            with open(ROOT + path, encoding='utf-8', errors='replace') as f:
                lines = f.read().replace('\\\n', ' ').splitlines()
        except (FileNotFoundError, IsADirectoryError):
            continue
        for line in lines:
            line = re.sub(r'#(?!include)(?!\d).*', '', line).strip()
            if line.startswith(('@include', '#include')) or line and sudo_line(line) in allowed:
                continue
            if line.startswith('Defaults'):   # Defaults:agent (a user list), Defaults!helper (a command list)
                bound = re.match(r'Defaults([:!])\s*(\S+)', line)
                if bound and (who.search(bound[2]) if bound[1] == ':' else set(bound[2].split(',')) & helpers):
                    found.append(f'{path}: {line[:80]}')
                continue
            first = line.split(None, 1)[0] if line else ''
            # a user list (first field) or an alias naming the agent; `root ALL=(ALL) ALL` names root, not the agent
            if line and (who.search(first) and not helper_rule(c, line) or
                         re.match(r'User_Alias\b', line) and who.search(line.split('=', 1)[-1])):
                found.append(f'{path}: {line[:80]}')
    return found and 'sudo rules that cover the agent: ' + '; '.join(found[:3])


def user_problem(c, need_agent):
    """Why this distro is someone else's (another login user: WSL2 only; on a plain Linux box the owner's users are
    expected), or the agent is not the kit's (its uid, home, primary group, any other group), or None. An agent made
    by hand is kept when it is the kit's, never changed to be (setup only takes its login shell away)."""
    people, groups = users()
    others = sorted(n for n, (uid, _) in people.items() if 1000 <= uid < 60000 and n != USER)
    if others and c['platform'] == 'wsl2':
        return f'this distro already has login users ({", ".join(others)}): use a fresh distro for pc-agents'
    if USER not in people:
        return f'no user {USER}' if need_agent else home_problem(c)
    if people[USER][0] != c['agentUid']:
        return f'user {USER} has uid {people[USER][0]}, not {c["agentUid"]}: not the kit\'s'
    if (home := passwd_field(USER, 5)) != HOME:
        return f'user {USER}\'s home is {home}, not {HOME}: not the kit\'s'
    if why := home_problem(c):
        return why
    if people[USER][1] != gid(USER):
        return f'user {USER}\'s primary group is gid {people[USER][1]}, not its own group {USER}: not the kit\'s'
    extra = sorted(g for g, members in groups.items() if USER in members)
    return f'user {USER} is in other groups ({", ".join(extra)}): it must have none' if extra else None


def home_problem(c):
    """Why the agent's home is not its own (#1047), or None: another user's home too (in the passwd file), or there
    and not a folder of the agent's uid (useradd keeps the owner of a home that is already there, and T3's unit
    binds it read-write). In the tests the agent's uid is the test user's."""
    try:
        with open(ROOT + '/etc/passwd', encoding='utf-8') as f:
            others = sorted(r[0] for r in (line.rstrip('\n').split(':') for line in f)
                            if len(r) > 5 and r[5].rstrip('/') == HOME and r[0] != USER)
    except FileNotFoundError:
        others = []
    if others:
        return f'{HOME} is also the home of {", ".join(others)}: the agent needs a home of its own'
    st = lstat(HOME)
    uid = OWNER if ROOT else c['agentUid']
    if st is not None and (not stat.S_ISDIR(st.st_mode) or st.st_uid != uid):
        return f'{HOME} is not a folder of uid {c["agentUid"]}\'s: the agent needs a home of its own (chown it, or ' \
            'another agentHome)'
    return None


def give_way(c):
    """Sets the CPU cap of T3's unit and of every as-agent unit: giveWay's cpuQuota while the PC's people use it, for
    the moment after (settling) and when a reporter that spoke went silent; else the machine file's cpuQuota. No record
    is no reporter since this distro started: nobody would ever lift a cap, so there is none. It is set each time, also
    with giveWay off: systemd does not notice when another distro's systemd took its own CPUQuota away (SLICE). In the
    running units' control groups only: systemd's own setting stays the kit's file (a drop-in would fail the walls),
    and a cap never pauses or stops anything. Returns why it could not, or None."""
    record, off = ROOT + IN_USE, not c['giveWay']
    silent = not os.path.exists(record)
    aside = not off and not silent and pc_in_use.read(record)[0] != pc_in_use.FREE
    want = f'{int((c["giveWay"] if aside else c)["cpuQuota"][:-1]) * 1000} 100000'
    bad = []
    for unit in (UNIT, AS_AGENT + '-*.service'):
        for folder in glob.glob(f'{ROOT}/sys/fs/cgroup/*.slice/{unit}'):   # system.slice: started by an older kit
            try:
                with open(folder + '/cpu.max', 'r+', encoding='ascii') as f:
                    if f.read().strip() != want:
                        f.seek(0)
                        f.write(want + '\n')
            except (OSError, ValueError) as e:
                if os.path.isdir(folder):      # else the unit just ended
                    bad.append(f'{os.path.basename(folder)}: {e}')
    if off and not bad and not silent:
        try:
            os.unlink(record)
        except FileNotFoundError:   # setup, the reporter and the walls check can all see giveWay turned off
            pass
    if bad:
        return 'the CPU cap was not set: ' + '; '.join(bad)
    return None if off or not silent else 'giveWay is on, but no reporter has connected since this distro started: ' \
        'T3 has its full cpuQuota (fork-kit/pc-in-use/README.md, "When WSL is not capped")'


def give_cache_back(c):
    """While the slot filler's make-room holds this T3, drops the distro's file cache, so that WSL gives that memory
    back to Windows. WSL's own autoMemoryReclaim waits for an idle distro, and one with agents hardly ever is. The
    agent can write that file: all it could get is this drop. Returns why it could not, or None."""
    if c['platform'] != 'wsl2':
        return None
    try:
        fd = os.open(ROOT + HOME + ROOM, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with open(fd, encoding='utf-8') as f:
            held = json.loads(f.read(4096)).get('by') == 'slot-filler make-room'
    except (OSError, ValueError, AttributeError, RecursionError):
        return None             # not held, or nothing anyone can read
    if held:
        try:
            with open(ROOT + '/proc/sys/vm/drop_caches', 'w', encoding='ascii') as f:
                f.write('1\n')
        except OSError as e:
            return f'the file cache was not given back to Windows: {e}'
    return None


def gid(group):
    """group's gid in the group file, or None."""
    try:
        with open(ROOT + '/etc/group', encoding='utf-8') as f:
            return next((int(r[2]) for r in (line.rstrip('\n').split(':') for line in f)
                         if r[0] == group and len(r) > 2 and r[2].isdigit()), None)
    except FileNotFoundError:
        return None


def run(argv, timeout=120, env=None, inherit=True):
    """Run argv (argv[0] under ROOT) in a process group of its own. Past timeout, or when this process stops (Ctrl-C,
    or SIGTERM and SIGHUP once stop_on_signals() ran), the whole group is killed (a download's curl too); a timeout
    returns exit 124 and says so in stderr. env: variables added to this process's own (inherit), or its whole
    environment (not inherit)."""
    p = subprocess.Popen([ROOT + argv[0]] + argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, start_new_session=True,
                         env=({**os.environ, **env} if inherit else dict(env)) if env or not inherit else None)
    try:
        out, err = p.communicate(timeout=timeout)
    except BaseException as e:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            out, err = p.communicate(timeout=10)
        except subprocess.TimeoutExpired:   # something left the group but holds the pipes: stop reading
            out, err = '', ''
        if not isinstance(e, subprocess.TimeoutExpired):
            raise
        return subprocess.CompletedProcess(argv, 124, out, f'{err}\n{argv[0]} took more than {timeout} s; stopped it')
    return subprocess.CompletedProcess(argv, p.returncode, out, err)
