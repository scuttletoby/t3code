#!/bin/bash
# usage: run.sh host <script> [words]... [-- <script> ...] | vm <image> <parts>   Hosted runner only: it makes accounts, units and firewall rules.
set -u; cd "$(dirname "$0")"; [ -n "${GITHUB_ACTIONS:-}" ] || { echo "hosted runner only"; exit 1; }
cp ../../apps/server/src/fork/protectedLinux/program.raw.py .
kind=$1; shift; code=0
if [ "$kind" = host ]; then
  sudo bash pkgs.sh xvfb xauth x11-apps x11-xserver-utils xclip busybox-static e2fsprogs weston nftables ufw
  while [ $# -gt 0 ]; do
    words=(); while [ $# -gt 0 ] && [ "$1" != -- ]; do words+=("$1"); shift; done; [ $# -gt 0 ] && shift
    echo "# ${words[*]}"; sudo /usr/bin/python3 -u "${words[0]}.py" "${words[@]:1}" || code=1
  done
  exit $code
fi
if [ "$kind" = container ]; then
  # One with systemd as its first program, as an always-on container would have, and a plain one.
  for how in "--privileged --cgroupns=private --tmpfs /run --tmpfs /run/lock -e container=docker -t IMAGE /lib/systemd/systemd" "IMAGE sleep 600"; do
    printf 'FROM ubuntu:24.04\nRUN apt-get -qq update && apt-get -qq -y install systemd python3 && useradd -m p && mkdir /home/p/x && chown p /home/p/x\n' | docker build -q -t lab-container - >/dev/null
    # shellcheck disable=SC2086 # the words of the command
    id=$(docker run -d ${how/IMAGE/lab-container}); sleep 5; docker cp program.raw.py "$id:/root/program.py"
    out=$(docker exec "$id" sh -c 'python3 -I /root/program.py setup --person p --account codex/codex /home/p/x; ls -d /etc/t3code; id t3-free-time' 2>&1); echo "$out"; docker logs "$id" 2>&1 | tail -3; docker rm -f "$id" >/dev/null
    { grep -q 'kind-not-built.*container' <<<"$out" && ! grep -q 'uid=' <<<"$out"; } || code=1
  done
  exit $code
fi
sudo apt-get -qq update; sudo apt-get -qq -y install --no-install-recommends qemu-system-x86 qemu-utils genisoimage >/dev/null 2>&1
sudo /usr/bin/python3 -u vm.py "$@"
