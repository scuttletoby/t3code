"""The kit's machine facts: the "golive" section of the machine file (fork-kit/common/machine_file.py).

Every folder comes from the machine file, never from the environment: a detached `switch` (a transient user unit)
and a `check` from a shell must find the same lock and journal whatever their environments hold.
"""
import copy, os, re, urllib.parse

import machine_file

KIT = 'golive'
DEFAULT_FREE_FLOOR_MB = 2048
MACHINE_FILE = None  # tests only: read this file instead of the fixed path
MACHINE_OWNER = 0    # tests only: the uid that must own it (root)

# Upstream's exact service version (apps/server/src/cloud/serviceProtocol.ts, EXACT_SERVICE_VERSION).
_NUM = r'(?:0|[1-9]\d*)'
_PRE = r'(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)'
EXACT_VERSION = re.compile(rf'^{_NUM}\.{_NUM}\.{_NUM}(?:-{_PRE}(?:\.{_PRE})*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$')

TEMPLATE = '''{
  "version": 1,
  "golive": {
    "home": "/path/to/the/t3/home",
    "targetVersion": "0.0.0-example.fork.1",
    "releaseBaseUrl": "https://github.com/OWNER/FORK/releases/download",
    "stageDir": "/path/to/the/downloaded/release",
    "backupDir": "/path/to/the/backups",
    "stateDir": "/path/to/the/kit/state",
    "freeFloorMb": 2048,
    "freeFloorPct": 0,
    "diskReserveConfigs": [],
    "quietCommand": "/usr/local/libexec/t3-golive/current/bin/t3-golive-quiet",
    "alwaysOnThreads": ["the-orchestrator-thread-id"],
    "preHooks": ["/path/to/pause/background/jobs"],
    "postHooks": ["/path/to/resume/background/jobs"]
  }
}'''


def _absolute(value):
    return None if os.path.isabs(value) else 'must be an absolute path'


def _exact_version(value):
    return None if EXACT_VERSION.match(value) else 'is not an exact version'


def _https_url(value):
    if not value or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return 'must be an https:// URL without spaces or control characters'
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        return 'must be an https:// URL with a host and no credentials or fragment'
    return None


def _not_negative(value):
    return None if value >= 0 else 'must be a whole number >= 0'


def _not_negative_number(value):
    return None if value >= 0 and value == value and value != float('inf') else 'must be a number >= 0'


def _pct(value):
    return None if 0 <= value < 100 and value == value else 'must be a percentage >= 0 and < 100'


MIN_QUIET_WAIT = 60  # a quiet point is two samples 60 s apart (coldcopy.QUIET_GAP); a shorter wait always refuses


def _quiet_wait(value):
    return None if value >= MIN_QUIET_WAIT else f'must be a whole number >= {MIN_QUIET_WAIT} (two samples, 60 s apart)'


def _thread_ids(value):
    bad = [v for v in value if not (isinstance(v, str) and re.fullmatch(r'[^\s,]+', v))]
    return f'every entry must be a thread id (no spaces or commas; not {bad[0]!r})' if bad else None


def _positive(value):
    return None if value > 0 else 'must be a whole number > 0'


def _at_least_one(value):
    return None if value >= 1 else 'must be a whole number >= 1 (the copy W1 restores always stays)'


def _absolute_list(value):
    bad = [v for v in value if not (isinstance(v, str) and os.path.isabs(v))]
    return f'every entry must be an absolute path (not {bad[0]!r})' if bad else None


SPEC = {
    'home': (str, machine_file.REQUIRED, _absolute),
    # The build this machine moves to. Pinned mode (no releaseBaseUrl): required, and every command's target. Follow
    # mode: optional, only the target of a command without --target; once the live build is at or past it, it asks
    # for nothing (#2622: no one writes it back after a move).
    'targetVersion': (str, None, _exact_version),
    # Optional https:// release download base URL (<url>/v<version>/SHA256SUMS and t3-<version>-<platform>.tar.gz).
    # When set, `t3-golive update-request` (updateCommand) follows newer releases T3 asks for (stage -> copy ->
    # rehearse -> switch) instead of refusing everything but targetVersion.
    'releaseBaseUrl': (str, None, _https_url),
    'stageDir': (str, machine_file.REQUIRED, _absolute),
    'backupDir': (str, machine_file.REQUIRED, _absolute),
    'stateDir': (str, machine_file.REQUIRED, _absolute),
    'freeFloorMb': (int, DEFAULT_FREE_FLOOR_MB, _not_negative),
    # Optional percentage of the filesystem that must stay free (0 = disabled; max with freeFloorMb and shared disk
    # reserves applies).
    'freeFloorPct': ((int, float), 0, _pct),
    # Optional list of absolute JSON config paths from other jobs on this machine (e.g. a database backup config
    # holding min_free_pct/min_free_gb or minFreePct/minFreeGb): golive never takes a disk below their reserve.
    'diskReserveConfigs': (list, (), _absolute_list),
    # Same contract as the fork setting automaticUpdatesQuietCommand: absolute path, no arguments, exit 0 = quiet.
    'quietCommand': (str, None, _absolute),
    # The kit's own quiet command (bin/t3-golive-quiet): threads whose turns do not hold the window (orchestrators).
    'alwaysOnThreads': (list, (), _thread_ids),
    # Run in order, no arguments, before T3 stops (pre) and after it runs again (post); each must be safe twice.
    'preHooks': (list, (), _absolute_list),
    'postHooks': (list, (), _absolute_list),
    'quietWaitSeconds': (int, 7200, _quiet_wait),    # how long to wait for a quiet point, then give up
    # A live build with the update barrier (barrier.py) needs no quiet point: how long to wait for every run to pause.
    'pauseWaitSeconds': (int, 600, _positive),
    'stopLimitSeconds': (int, 1800, _positive),      # longest T3 stays stopped for a copy; then it starts again
    'rehearsalMaxAgeHours': (int, 72, _positive),    # switch refuses a rehearsal older than this
    'keepStaged': (int, None, _not_negative),       # extra releases after rollback pins; absent disables cleanup
    'keepCopies': (int, 1, _at_least_one),           # known-good copies kept for rollback (prune.py)
}
# Optional shared top-level "disk" section of the machine file: one reserve shared across kits on the host.
DISK_SPEC = {
    'minFreePct': ((int, float), 0, _pct),
    'minFreeGb': ((int, float), 0, _not_negative_number),
}
# The kit's own folders; none may be the T3 home or inside it (check promises to write nothing there).
OWN_FOLDERS = ('stateDir', 'backupDir', 'stageDir')


def _inside(path, folder):
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or os.path.commonpath([path, folder]) == folder


class Config:
    def __init__(self, section, where=KIT, disk=None, disk_where='disk'):
        values = machine_file.fields(section, SPEC, where)
        disk_values = machine_file.fields(disk, DISK_SPEC, disk_where) if disk is not None else {
            'minFreePct': 0, 'minFreeGb': 0}
        if values['targetVersion'] is None and values['releaseBaseUrl'] is None:
            raise machine_file.MachineFileError(f'{where}: "targetVersion" is missing (only a machine that follows '
                                                'releases, with releaseBaseUrl, may leave it out)')
        self.home = os.path.normpath(values['home'])
        self.pinned_version = self.target_version = values['targetVersion']
        self.target_asked = False  # True once a command named its target (with_target)
        self.manual_update = False  # an in-app request, never permission to interrupt busy work
        self.automatic = False  # True for an update no person asked for just now (with_automatic)
        self.release_base_url = values['releaseBaseUrl']
        self.stage_dir = os.path.normpath(values['stageDir'])
        self.backup_dir = os.path.normpath(values['backupDir'])
        self.state_dir = os.path.normpath(values['stateDir'])
        self.free_floor_mb = values['freeFloorMb']
        self.free_floor_pct = values['freeFloorPct']
        self.disk_reserve_configs = tuple(values['diskReserveConfigs'])
        self.shared_min_free_pct = disk_values['minFreePct']
        self.shared_min_free_gb = disk_values['minFreeGb']
        self.quiet_command = values['quietCommand']
        self.always_on_threads = tuple(values['alwaysOnThreads'])
        self.pre_hooks, self.post_hooks = tuple(values['preHooks']), tuple(values['postHooks'])
        self.quiet_wait_seconds = values['quietWaitSeconds']
        self.pause_wait_seconds = values['pauseWaitSeconds']
        self.stop_limit_seconds = values['stopLimitSeconds']
        self.rehearsal_max_age_hours = values['rehearsalMaxAgeHours']
        self.keep_staged = values['keepStaged']
        self.keep_copies = values['keepCopies']
        for key in OWN_FOLDERS:
            if _inside(values[key], self.home):
                raise machine_file.MachineFileError(
                    f'{where}.{key}: {values[key]} is the T3 home or inside it; the kit keeps its own files '
                    f'outside {self.home}')

    def with_target(self, version):
        """A copy of this config targeting `version` (exact semver), keeping every other setting."""
        if not isinstance(version, str) or not EXACT_VERSION.match(version):
            raise ValueError(f'{version!r} is not an exact version')
        cloned = copy.copy(self)
        cloned.target_version = version
        cloned.target_asked = True
        return cloned

    def with_automatic(self, automatic):
        """A copy of this config for an automatic update (or not), keeping every other setting."""
        cloned = copy.copy(self)
        cloned.automatic = automatic
        return cloned

    def names_no_move(self, live_version):
        """Follow mode, no --target, and the machine file's pin is unset or older than the live build: why the pin asks
        for no move (what to do instead). None when there is a target to judge, as always in pinned mode."""
        from golive.live import compare_versions  # it uses this module
        if self.release_base_url is None or self.target_asked:
            return None
        if self.target_version is None:
            pin = 'the machine file pins no golive.targetVersion'
        elif compare_versions(self.target_version, live_version) < 0:
            pin = f'golive.targetVersion {self.target_version} is behind t3 {live_version}'
        else:
            return None
        return f'{pin}; this machine follows releases, so a move names its build: --target <version>'


def load():
    """The config, or MachineFileError naming the file and what is wrong."""
    path = MACHINE_FILE or machine_file.default_path()
    mf = machine_file.read_file(path, MACHINE_OWNER)
    return Config(mf.section(KIT), f'{path}: {KIT}', disk=mf.section('disk', optional=True), disk_where=f'{path}: disk')
