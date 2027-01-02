#!/bin/bash
# Programs the traps need. What a system does not have is reported by the lab as "not made".
if command -v apt-get >/dev/null; then export DEBIAN_FRONTEND=noninteractive; apt-get -qq update; for p in acl attr at cron btrfs-progs exfatprogs dosfstools curl git gcc libc6-dev python3-venv xz-utils psmisc $*; do apt-get -qq -y install --no-install-recommends $p; done
elif command -v dnf >/dev/null; then dnf -q -y install acl attr at cronie btrfs-progs exfatprogs dosfstools git gcc tar xz psmisc openssl policycoreutils nftables || for p in acl attr at cronie dosfstools git gcc tar xz psmisc nftables; do dnf -q -y install $p; done
elif command -v zypper >/dev/null; then zypper -nq refresh; for p in acl attr at cron btrfsprogs exfatprogs dosfstools curl git gcc tar xz psmisc nftables; do zypper -nq install --no-recommends $p; done
elif command -v pacman >/dev/null; then pacman -Syu --noconfirm --needed acl attr at cronie btrfs-progs exfatprogs dosfstools git gcc python psmisc nftables; fi >/dev/null 2>&1
touch /etc/t3-lab-disposable
