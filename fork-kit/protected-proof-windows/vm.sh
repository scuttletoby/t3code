#!/usr/bin/env bash
# Disposable hosted Linux runner only: Microsoft's own trial disk of Windows Server 2025 in a virtual machine, to see a real restart before anyone signs in.
set -euo pipefail
[ -n "${GITHUB_ACTIONS:-}" ] || { echo "hosted runner only"; exit 1; }
here=$(cd "$(dirname "$0")" && pwd); w=/mnt/lab; sudo mkdir -p $w; sudo chown "$USER" $w; cd $w; df -h / /mnt | cat
(sudo apt-get update -qq && sudo apt-get install -qq -y qemu-system-x86 qemu-utils ovmf ntfs-3g) > apt.log 2>&1 & apt=$!
curl -sSfLo node.zip https://nodejs.org/dist/v24.13.0/node-v24.13.0-win-x64.zip & node=$!
time curl -sSL --retry 3 -o base.vhdx 'https://go.microsoft.com/fwlink/p/?LinkID=2293215&clcid=0x409&culture=en-us&country=US'
wait $apt || { tail -20 apt.log; exit 1; }; wait $node; sudo chmod 666 /dev/kvm; unzip -q node.zip; qemu-img create -q -f qcow2 -b base.vhdx -F vhdx disk.qcow2
sudo modprobe nbd max_part=8
mnt() { sudo qemu-nbd -c /dev/nbd0 disk.qcow2; sleep 2; sudo partprobe /dev/nbd0 || true; sleep 1; p=$(lsblk -nbo NAME,SIZE,FSTYPE -l /dev/nbd0 | awk '$3=="ntfs"{print $2,$1}' | sort -n | tail -1 | cut -d' ' -f2); sudo mkdir -p /mnt/win; sudo ntfs-3g "$@" /dev/"$p" /mnt/win; }
umnt() { sync; sudo umount /mnt/win; sudo qemu-nbd -d /dev/nbd0 >/dev/null; }
mnt
sudo mkdir -p /mnt/win/lab-tools /mnt/win/Windows/Setup/Scripts /mnt/win/Windows/Panther
sudo cp -r "$here/account" "$here/work" /mnt/win/lab-tools/; sudo cp -r node-v24.13.0-win-x64 /mnt/win/lab-tools/node
sudo cp "$here/vm-unattend.xml" /mnt/win/Windows/Panther/unattend.xml; sudo cp "$here/vm-driver.ps1" /mnt/win/lab-tools/driver.ps1
printf 'schtasks /create /tn LabDriver /ru SYSTEM /rl HIGHEST /sc ONSTART /tr "powershell -NoProfile -ExecutionPolicy Bypass -File C:\\lab-tools\\driver.ps1" /f > C:\\lab-tools\\setup.log 2>&1\r\nshutdown /r /t 5 /f\r\n' | sudo tee /mnt/win/Windows/Setup/Scripts/SetupComplete.cmd >/dev/null
umnt
cp /usr/share/OVMF/OVMF_VARS_4M.fd vars.fd; began=$SECONDS
timeout 1500 qemu-system-x86_64 -enable-kvm -machine q35 -cpu host -smp 4 -m 8192 -display none -nic none -serial file:serial.log -qmp unix:qmp.sock,server,nowait \
  -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd -drive if=pflash,format=raw,file=vars.fd \
  -drive id=d,if=none,format=qcow2,file=disk.qcow2,cache=unsafe -device ide-hd,drive=d,bus=ide.0 || echo "the machine ended with $?"
echo "## machine ran $((SECONDS-began)) s"; tr -d '\000' < serial.log | tail -5 || true
mnt -o ro; for f in setup.log driver.log boot1.log; do echo "=== $f"; sudo cat /mnt/win/lab-tools/$f 2>/dev/null | tr -d '\000' | head -c 6000 || true; done
echo "=== after the restart, nobody signed in"; sudo cat /mnt/win/lab-work/out-boot.txt | python3 -m json.tool
