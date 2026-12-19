#!/bin/sh
# clock kit on macOS (fork-kit/clock/README.md, Install: macOS). Run as root from a checkout of a release commit:
#
#   sudo sh fork-kit/clock/macos/install.sh            install or update (safe to run again, or after a stop)
#   sudo sh fork-kit/clock/macos/install.sh uninstall
#
# Copies bin/, lib/ and common/{machine_file,alert}.py into /usr/local/libexec/fork-clock/current (root-owned) and
# loads a LaunchDaemon that runs `clock-check check` every 10 minutes as root. macOS keeps its own time service
# (timed): role system, the check reads the offset only.
set -eu
umask 022
PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH
die() { echo "clock install: $*" >&2; exit 1; }
[ "$(uname -s)" = Darwin ] || die "this script is for macOS (Linux: clock-install)"
[ "$(id -u)" = 0 ] || die "run this as root (sudo)"
kit="$(cd "$(dirname "$0")/.." && pwd -P)"
dest=/usr/local/libexec/fork-clock
plist=/Library/LaunchDaemons/org.fork-kit.clock-check.plist
label=system/org.fork-kit.clock-check

launchctl bootout "$label" 2>/dev/null || true
if [ "${1:-}" = uninstall ]; then
  rm -f "$plist"
  rm -rf "${dest:?}"
  echo "clock: removed $plist and $dest"
  exit 0
fi
[ -f "$kit/bin/clock-check" ] && [ -f "$kit/../common/alert.py" ] || die "run it from a checkout of the fork"
new="$dest/.new.$$"
mkdir -p "$dest"
rm -rf "${dest:?}"/.new.*
mkdir -p "$new/common"
cp -R "$kit/bin" "$kit/lib" "$new/"
cp "$kit/../common/machine_file.py" "$kit/../common/alert.py" "$new/common/"
chown -R root:wheel "$new"
chmod -R go-w "$new"
rm -rf "${dest:?}/current"
mv "$new" "$dest/current"
cp "$kit/macos/org.fork-kit.clock-check.plist" "$plist"
chown root:wheel "$plist"
chmod 644 "$plist"
launchctl bootstrap system "$plist"
echo "clock: installed $dest/current and loaded $plist (a check every 10 minutes; log /var/log/fork-clock-check.log)"
/usr/bin/python3 -I -B "$dest/current/bin/clock-check" status || true
