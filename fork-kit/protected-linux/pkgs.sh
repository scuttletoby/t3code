#!/bin/bash
# Programs the traps need. What a system does not have is reported by the lab as "not made".
exec 3>&1
if command -v apt-get >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive; echo "packages: the lists" >&3; timeout 120 apt-get -qq -o Acquire::http::Timeout=20 update || echo "packages: the lists did not come whole" >&3
  names=(); for p in acl attr at cron btrfs-progs exfatprogs dosfstools curl git gcc libc6-dev python3-venv xz-utils psmisc nftables "$@"; do apt-cache show "$p" >/dev/null && names+=("$p"); done
  # Only the download can hang on a mirror, and only a download can be ended without harm.
  for n in 1 2 3; do echo "packages: download, try $n" >&3; timeout 100 apt-get -qq -y -d -o Acquire::http::Timeout=20 install --no-install-recommends "${names[@]}" && break; done
  echo "packages: install" >&3; apt-get -qq -y install --no-install-recommends "${names[@]}"; echo "packages: done ($?)" >&3
elif command -v dnf >/dev/null; then dnf -q -y install acl attr at cronie btrfs-progs exfatprogs dosfstools git gcc tar xz psmisc openssl policycoreutils nftables || for p in acl attr at cronie dosfstools git gcc tar xz psmisc nftables; do dnf -q -y install $p; done
elif command -v zypper >/dev/null; then zypper -nq refresh; for p in acl attr at cron btrfsprogs exfatprogs dosfstools curl git gcc tar xz psmisc nftables; do zypper -nq install --no-recommends $p; done
elif command -v pacman >/dev/null; then pacman -Syu --noconfirm --needed acl attr at cronie btrfs-progs exfatprogs dosfstools git gcc python psmisc nftables; fi >/dev/null 2>&1
touch /etc/t3-lab-disposable
