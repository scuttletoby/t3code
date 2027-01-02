#!/bin/bash
# usage: run.sh host <script> [args] | vm <image> <parts>   Hosted runner only.
set -u; cd "$(dirname "$0")"; [ -n "${GITHUB_ACTIONS:-}" ] || { echo "hosted runner only"; exit 1; }
kind=$1; shift
if [ "$kind" = host ]; then
  sudo bash pkgs.sh xvfb xauth x11-apps x11-xserver-utils xclip busybox-static e2fsprogs weston nftables
  s=$1; shift; sudo /usr/bin/python3 -u "$s.py" "$@"
else
  sudo apt-get -qq update; sudo apt-get -qq -y install --no-install-recommends qemu-system-x86 qemu-utils genisoimage >/dev/null 2>&1
  sudo /usr/bin/python3 -u vm.py "$@"
fi
