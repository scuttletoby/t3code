#!/usr/bin/env python3
"""Install as the T3 service user from a release checkout. Default is read-only."""
import argparse
import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile


def write(target, data):
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.is_file() and target.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, target)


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
    if sys.platform == 'linux':
        folder = home / '.config/systemd/user'
        service = folder / 't3-log-archive.service'
        timer = folder / 't3-log-archive.timer'
        if not service.exists():
            write(service, b'[Unit]\nDescription=Archive sealed T3 logs\n[Service]\nType=oneshot\n')
        if not timer.exists():
            write(timer, b'[Timer]\nOnCalendar=*:0/3\nPersistent=true\n[Install]\nWantedBy=timers.target\n')
        # Preserve the old job and any local settings. Only redirect its command.
        def quote(value):
            if any(ord(c) < 32 for c in value):
                raise ValueError('control character in command')
            return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
        line = ' '.join(map(quote, command))
        write(folder / 't3-log-archive.service.d/90-receipts.conf',
              ('[Service]\nUMask=0077\nExecStart=\nExecStart=:' + line + '\n').encode())
        subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
        subprocess.run(['systemctl', '--user', 'enable', '--now', timer.name], check=True)
    else:
        label = 'local.t3-log-archive'
        domain = 'gui/' + str(os.getuid())
        agent = home / 'Library/LaunchAgents' / (label + '.plist')
        write(agent, plistlib.dumps(dict(Label=label, ProgramArguments=command,
                                         RunAtLoad=True, StartInterval=180)))
        if subprocess.run(['launchctl', 'print', domain + '/' + label],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            subprocess.run(['launchctl', 'bootout', domain + '/' + label], check=True)
        subprocess.run(['launchctl', 'bootstrap', domain, agent], check=True)
    marker = logs / '.archive-v1'
    marker.mkdir(mode=0o700, exist_ok=True)
    if marker.is_symlink() or marker.stat().st_mode & 0o077 or marker.stat().st_uid != os.getuid():
        sys.exit('Unsafe writer directory')
    print('Collector configured. Start the matching writer release before checking health.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
