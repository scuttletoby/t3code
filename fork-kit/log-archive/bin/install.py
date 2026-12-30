#!/usr/bin/env python3
"""Install as the T3 service user from a release checkout. Default is read-only."""
import argparse
import hashlib
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path


def write(target, data):
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.is_file() and target.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, target)


def linux(home, command):
    folder = home / '.config/systemd/user'
    service = folder / 't3-log-archive.service'
    timer = folder / 't3-log-archive.timer'
    override = folder / 't3-log-archive.service.d/90-receipts.conf'
    if not service.exists():
        # A vendor unit outside this directory must not be shadowed by a stub.
        unit = subprocess.run(
            ['systemctl', '--user', 'show', '-p', 'LoadState', '--value', service.name],
            check=False,
            capture_output=True,
        )
        if unit.stdout.strip() != b'not-found':
            sys.exit('Cannot confirm the service is absent. Leaving the job unchanged.')
        write(service, b'[Unit]\nDescription=Archive sealed T3 logs\n[Service]\nType=oneshot\n')
    if not timer.exists():
        write(timer, b'[Timer]\nOnCalendar=*:0/3\nPersistent=true\n[Install]\nWantedBy=timers.target\n')

    # Let systemd expand the original arguments (including %h and environment
    # variables). Never feed a unit command to a shell or wrap our own drop-in.
    starts = []
    for path in [service, *sorted(override.parent.glob('*.conf'))]:
        if path == override:
            continue
        for line in path.read_text().splitlines():
            key, _, value = line.partition('=')
            if key.strip() == 'ExecStart':
                if path.name > override.name and path != service:
                    sys.exit('Later ExecStart override. Leaving the job unchanged.')
                if value.strip():
                    starts.append(value.strip())
                else:
                    starts.clear()
    legacy = starts[0] if starts else ''
    if len(starts) > 1 or legacy.startswith(('-', '@', ':', '+', '!', '|')) or legacy.endswith('\\'):
        sys.exit('Need a single plain ExecStart. Leaving the job unchanged.')

    def quote(value):
        if any(ord(c) < 32 for c in value):
            raise ValueError('control character in command')
        return (
            '"'
            + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$')
            + '"'
        )

    line = ' '.join(map(quote, command))
    if legacy:
        line += ' --legacy ' + legacy
    write(override, ('[Service]\nUMask=0077\nExecStart=\nExecStart=' + line + '\n').encode())
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'enable', '--now', timer.name], check=True)
    return bool(legacy)


def mac(home, command):
    label = 'local.t3-log-archive'
    domain = 'gui/' + str(os.getuid())
    folder = home / 'Library/LaunchAgents'
    original = folder / (label + '.plist')
    kit = home / '.local/share/fork-kit/log-archive'
    saved = kit / (label + '.plist')
    source = original if original.exists() else saved
    config = plistlib.loads(source.read_bytes()) if source.exists() else {}
    legacy = config.get('ProgramArguments', [])
    if 'Program' in config:
        program = config.pop('Program')
        if legacy and legacy[0] != program:
            sys.exit('Custom argv[0]. Leaving the job unchanged.')
        legacy = legacy or [program]
    # The receipt-only installer used this label too. It is never a fallback.
    if (
        len(legacy) == 6
        and legacy[1] == '-IB'
        and Path(legacy[2]).parent.parent == kit
        and legacy[3:5] == ['collect', '--logs']
    ):
        legacy = []
    if legacy:
        command = [*command, '--legacy', *legacy]
    config.update(ProgramArguments=command, RunAtLoad=True)
    if 'StartCalendarInterval' not in config:
        config.setdefault('StartInterval', 180)

    # Bootstrap the replacement before retiring any job. A rerun after either
    # step uses the original plist and can finish without a bootout gap.
    prefix = label + '.receipts-'
    current = prefix + hashlib.sha256(plistlib.dumps(config)).hexdigest()[:16]
    agent = folder / (current + '.plist')
    config['Label'] = current
    write(agent, plistlib.dumps(config))

    def loaded(name):
        status = subprocess.run(
            ['launchctl', 'print', domain + '/' + name],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return status.returncode == 0

    if not loaded(current):
        subprocess.run(['launchctl', 'bootstrap', domain, agent], check=True)
    for old in [original, *folder.glob(prefix + '[0-9a-f]' * 16 + '.plist')]:
        if old != agent and old.exists():
            if loaded(old.stem):
                subprocess.run(['launchctl', 'bootout', domain + '/' + old.stem], check=True)
            old.replace(kit / old.name)
    return bool(legacy)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--logs', type=Path, default=Path.home() / '.t3/userdata/logs')
    args = parser.parse_args()
    home = Path.home()
    source = Path(__file__).with_name('archive.py')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    dest = home / '.local/share/fork-kit/log-archive' / digest / 'archive.py'
    logs = args.logs.resolve(strict=True)
    if sys.platform not in ('linux', 'darwin') or not logs.is_dir() or logs.stat().st_uid != os.getuid():
        sys.exit('Need the local log directory and its owner')
    command = [sys.executable, '-IB', str(dest), 'collect', '--logs', str(logs)]
    if not args.apply:
        print('Plan', sys.platform, digest)
        return subprocess.call([sys.executable, '-IB', str(source), 'inventory', '--logs', str(logs)])
    os.umask(0o077)
    write(dest, source.read_bytes())
    subprocess.run([sys.executable, '-IB', str(dest), 'provision', '--logs', str(logs)], check=True)
    if sys.platform == 'linux':
        legacy = linux(home, command)
    else:
        legacy = mac(home, command)
    if legacy:
        print('Keeping the old collector until both writers report. It also runs during outages.')
    else:
        print('No old collector. Nothing is archived until the writer runs.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
