"""The folder number of protectedSystem.ts on btrfs, in a virtual machine: before and after a real restart, for a swapped
folder, a copy, a subvolume and a snapshot, and against the number #3395's own program writes. Made-up folders only."""
import json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); url = sys.argv[1]
os.makedirs("/mnt/vm", exist_ok=True); os.chdir("/mnt/vm")
def must(cmd, t=600):
    r = subprocess.run(cmd, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=t)
    if r.returncode: raise SystemExit("LAB BROKE: %s\n%s" % (cmd, r.stdout.decode()[-800:]))
must("curl -fsSL --retry 3 -o base.img '%s' && qemu-img create -q -f qcow2 -b base.img -F qcow2 disk.img 24G && ssh-keygen -q -t ed25519 -N '' -f key" % url)
open("user-data", "w").write("""#cloud-config
disable_root: false
ssh_pwauth: false
users:
  - name: root
    lock_passwd: false
    ssh_authorized_keys: ["%s"]
bootcmd:
  - grep -q '^root:!' /etc/shadow && sed -i 's/^root:!*:/root:*:/' /etc/shadow; sync
""" % open("key.pub").read().strip())
open("meta-data", "w").write("instance-id: lab\nlocal-hostname: lab\n")
must("genisoimage -quiet -output seed.iso -volid cidata -joliet -rock user-data meta-data")
vm = subprocess.Popen("exec qemu-system-x86_64 -enable-kvm -cpu host -smp 4 -m 4096 -display none -serial file:serial.log -drive file=disk.img,if=virtio -drive file=seed.iso,media=cdrom -netdev user,id=n,hostfwd=tcp:127.0.0.1:2222-:22 -device virtio-net-pci,netdev=n", shell=True, stdin=subprocess.DEVNULL)
SSH = "-i key -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
def vin(cmd, t=120):
    try:
        r = subprocess.run(["ssh"] + SSH.split() + ["-p", "2222", "root@127.0.0.1", cmd], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=t)
    except subprocess.TimeoutExpired: return 255, "time is up"
    return r.returncode, r.stdout.decode("utf-8", "replace").strip()
def inside(cmd):
    code, out = vin(cmd)
    if code: raise SystemExit("LAB BROKE in the machine: %s\n%s" % (cmd, out[-800:]))
    return out
def up(old=""):
    began = time.time()
    while time.time() - began < 240:
        code, boot = vin("cat /proc/sys/kernel/random/boot_id", 10)
        if code == 0 and boot != old: return boot
        time.sleep(1)
    raise SystemExit("LAB BROKE: no answer\n" + open("serial.log", errors="replace").read()[-1500:])
boot = up(); vin("cloud-init status --wait", 200)
must("scp -q %s -P 2222 %s/node %s/number.bundle.mjs %s/program.raw.py %s/theirs.py root@127.0.0.1:/root/" % ((SSH,) + (HERE,) * 4))
def numbers(*names):
    out = json.loads(inside("/root/node /root/number.bundle.mjs " + " ".join("/srv/lab/" + n for n in names)).split("\n")[-1])
    return out, [out["folders"]["/srv/lab/" + n] for n in names]
failed = []
def expect(title, ok, detail=""):
    print("| %s | %s | %s |" % (title, "yes" if ok else "**NO**", detail), flush=True)
    if not ok: failed.append(title)
print(inside(". /etc/os-release; echo \"$PRETTY_NAME, kernel $(uname -r)\"; mkdir -p /srv/lab/app; stat -f -c 'drive: %T' /srv/lab"))
btrfs = "btrfs" in inside("stat -f -c %T /srv/lab")
print("| what | as wanted | answer |\n| --- | --- | --- |")
out, (first,) = numbers("app")
print("version: %s; the gate says: %s" % (json.dumps(out["version"]), out["gate"]))
expect("the drive is btrfs", btrfs); expect("a folder has a number", first is not None, json.dumps(first))
py = inside("command -v python3 || ls /usr/libexec/platform-python").split("\n")[-1]
theirs = json.loads(inside(py + " -I /root/theirs.py /srv/lab/app").split("\n")[-1])
expect("#3395's program writes the same number", theirs == first, json.dumps(theirs))
if btrfs:
    inside("command -v btrfs || dnf -q -y install btrfs-progs || zypper -nq install btrfsprogs || pacman -Sy --noconfirm btrfs-progs")
    inside("cd /srv/lab && btrfs subvolume create sub && mkdir sub/app && sync && btrfs subvolume snapshot sub snap")
    _, before = numbers("app", "sub", "sub/app", "snap", "snap/app")
    expect("a snapshot of the folder has another number", before[2] != before[4] and None not in before, "%s / %s" % (json.dumps(before[2]), json.dumps(before[4])))
    expect("its file number alone is the same, so the drive's part is what tells them apart", before[2]["file"] == before[4]["file"] and before[2]["volume"] != before[4]["volume"])
    inside("cd /srv/lab && mv app moved"); _, (moved,) = numbers("moved"); expect("renamed: the same number", moved == first)
    inside("cd /srv/lab && mkdir app && cp -a moved copy"); _, (swapped, copy) = numbers("app", "copy")
    expect("another folder in its place: another number", swapped != first, json.dumps(swapped)); expect("a copy: another number", copy != first)
    inside("cd /srv/lab && rmdir app && mv moved app && sync"); vin("sync; reboot", 20); new = up(boot)
    _, after = numbers("app", "sub", "sub/app", "snap", "snap/app")
    expect("after a real restart every number is the same", after == before, "start %s, then %s" % (boot[:8], new[:8]))
vm.kill(); print("failed: %s" % failed if failed else "all as wanted"); sys.exit(1 if failed else 0)
