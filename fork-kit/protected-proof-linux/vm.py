"""A whole other Linux in a virtual machine on the hosted runner: the same proofs, real restarts and real power cuts."""
import json, os, signal, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); url, parts = sys.argv[1], sys.argv[2].split(",")
os.makedirs("/mnt/vm", exist_ok=True); os.chdir("/mnt/vm")
run = lambda cmd, t=900: subprocess.run(cmd, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=t)
def must(cmd):
    r = run(cmd)
    if r.returncode:
        raise SystemExit("LAB BROKE: %s\n%s" % (cmd, r.stdout.decode()[-800:]))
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
vm = None


def boot():
    global vm
    vm = subprocess.Popen("exec qemu-system-x86_64 -enable-kvm -cpu host -smp 4 -m 6144 -display none -serial file:serial.log -drive file=disk.img,if=virtio -drive file=seed.iso,media=cdrom -netdev user,id=n,hostfwd=tcp:127.0.0.1:2222-:22 -device virtio-net-pci,netdev=n", shell=True, stdin=subprocess.DEVNULL)
    return up()


def up():
    began = time.time()
    while time.time() - began < 240:
        if vin("true", 10)[0] == 0:
            return time.time() - began
        time.sleep(1)
    print(open("serial.log", errors="replace").read()[-1500:]); vm.kill(); vm.wait()
    print(run("modprobe nbd max_part=16; qemu-nbd -r -c /dev/nbd0 disk.img; sleep 2; lsblk -f /dev/nbd0; mkdir -p /mnt/look; for p in /dev/nbd0p*; do mount -o ro,norecovery $p /mnt/look 2>/dev/null || mount -o ro $p /mnt/look || continue; find /mnt/look/etc /mnt/look/usr/local/lib /mnt/look/root -xdev -type f -size 0 -mmin -60 -ls; ls -la /mnt/look/etc/shadow /mnt/look/etc/passwd /mnt/look/root/.ssh /mnt/look/etc/ssh; tail -n 15 /mnt/look/var/log/secure; umount /mnt/look; done; qemu-nbd -d /dev/nbd0").stdout.decode("utf-8", "replace")[-6000:])
    sys.stdout.flush(); raise SystemExit("LAB BROKE: the virtual machine does not answer")


SSH = "-i key -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
def vin(cmd, t=900, show=False):
    p = ["ssh"] + SSH.split() + ["-p", "2222", "root@127.0.0.1", cmd]
    try:
        r = subprocess.run(p, stdin=subprocess.DEVNULL, stdout=None if show else subprocess.PIPE, stderr=subprocess.STDOUT, timeout=t)
    except subprocess.TimeoutExpired:
        return 255, "time is up"
    return r.returncode, "" if show else r.stdout.decode("utf-8", "replace").strip()


def power_cut():
    vm.send_signal(signal.SIGKILL); vm.wait()


print("## first start took %d s" % boot(), flush=True); vin("cloud-init status --wait", 200)
must("scp -q -r %s -P 2222 %s root@127.0.0.1:/root/lab" % (SSH, HERE))
vin("sh -c 'command -v bash && bash /root/lab/pkgs.sh || touch /etc/t3-lab-disposable'", 600)
PY = vin("command -v python3 || ls /usr/libexec/platform-python")[1].split("\n")[-1]
G = PY + " /usr/local/lib/t3code/guard.py "
failed = []
if "refuse" in parts:
    print(vin(". /etc/os-release; echo $PRETTY_NAME; (systemctl --version || ps -o comm= -p 1 || cat /proc/1/comm) 2>/dev/null | head -1")[1])
    before = vin("cat /etc/passwd; ls /etc /var/lib")[1]
    code, out = vin("mkdir -p /usr/local/lib/t3code /home/p/x && cp /root/lab/guard.py /usr/local/lib/t3code/ && (adduser -D p || useradd p) 2>/dev/null; chown -R p /home/p; cat /etc/passwd > /tmp/b; %s setup --person p /home/p/x; echo; cmp /etc/passwd /tmp/b && ls -d /etc/t3code /var/lib/t3code-free 2>&1" % G)
    print(out); sys.exit(0 if '"ok": false' in out and "t3free" not in vin("cat /etc/passwd")[1] else 1)
for part in parts:
    if part in ("boot", "again", "hunt"):
        continue
    print("# %s" % part, flush=True)
    if vin("cd /root/lab && %s -u %s.py" % (PY, part), 1500, show=True)[0]:
        failed.append(part)
    vin(G + "undo"); vin("umount /srv/*; rm -rf /srv/many /srv/open/many; systemctl daemon-reload"); vin("sync; reboot", 20); time.sleep(8); up()
if "boot" in parts:
    print("# boot\n| what | as wanted | answer |\n| --- | --- | --- |", flush=True)
    def rightly(title, ok, detail):
        print("| %s | %s | %s |" % (title, "yes" if ok else "**NO**", str(detail).replace("\n", " ")[-260:]), flush=True)
        if not ok:
            failed.append(title)
    lab = PY + " -c \"import sys;sys.path.insert(0,'/root/lab');import lab;%s\""
    SETUP = "setup --person lab-person /home/lab-person/work/Quiet-Otter /srv/games/Quiet-Otter"
    vin("loginctl disable-linger lab-person"); vin(lab % "lab.person()")
    # Lab only: ask systemd to start Free time at every start, so a start without a good test would show.
    ask = "mkdir -p /etc/systemd/system/multi-user.target.wants && ln -sf ../t3code-free.service /etc/systemd/system/multi-user.target.wants/ && systemctl daemon-reload"
    state = "cat /proc/sys/kernel/random/boot_id | cut -c1-8; systemctl is-active t3code-free; test -e /var/lib/t3code-free/was-here && echo AGENTS-RAN"
    for step in ("policy", "account", "units", "rights-half", "checked", "done"):
        # Saved first: only what setup itself changes is at stake in the power cut.
        vin("sync; rm -f /run/lab-held; (LAB_HOLD=%s setsid nohup %s %s >/root/hold.log 2>&1 &)" % (step, G, SETUP))
        for _ in range(120):
            if vin("test -e /run/lab-held")[0] == 0:
                break
            time.sleep(0.5)
        else:
            rightly("reached " + step, False, vin("cat /root/hold.log")[1]); continue
        if step in ("units", "rights-half", "checked", "done"):
            vin("printf 'touch $HOME/was-here; sleep 9999' > /var/lib/t3code-free/start; chown t3free /var/lib/t3code-free/start; %s; sync -f /etc" % ask if step != "done" else "true")
        power_cut(); boot(); time.sleep(3)
        s, c = vin(state)[1], json.loads(vin(G + "check")[1].split("\n")[-1])
        if step == "done":
            rightly("power cut right after setup said it is done", c["ok"], c)
        else:
            rightly("power cut in setup at '%s': not called protected, nothing ran" % step, not c["ok"] and "AGENTS-RAN" not in s and "\nactive" not in s, [s, c["why"][:2]])
            vin("rm -f /etc/systemd/system/multi-user.target.wants/t3code-free.service")
            r = json.loads(vin(G + SETUP)[1].split("\n")[-1]); rightly("  run again after the start", r["ok"], r)
            vin(G + "undo")
    vin("printf 'touch $HOME/was-here; sleep 9999' > /var/lib/t3code-free/start; chown t3free /var/lib/t3code-free/start; rm -f /var/lib/t3code-free/was-here; " + ask + "; sync; reboot", 20); time.sleep(8); up(); time.sleep(4)
    who = vin("loginctl list-sessions --no-legend | grep -c lab-person; ls /run/user")[1]
    s = vin(state)[1]; rightly("restart, nobody signed in: system unit starts after a good test", "\nactive" in s and "AGENTS-RAN" in s, [s, "sessions of the person: " + who.split("\n")[0]])
    vin("rm /etc/systemd/system/multi-user.target.wants/t3code-free.service; chmod 755 /srv/games/Quiet-Otter; rm /var/lib/t3code-free/was-here; " + ask + "; sync; reboot", 20); time.sleep(8); up(); time.sleep(4)
    s = vin(state)[1]; rightly("restart after the rights were opened: does not start", "\nactive" not in s and "AGENTS-RAN" not in s, s)
    vin(G + "repair; rm /etc/systemd/system/multi-user.target.wants/t3code-free.service; systemctl daemon-reload")
    vin("loginctl enable-linger lab-person; d=/home/lab-person/.config/systemd/user; mkdir -p $d/default.target.wants; printf '[Service]\\nType=oneshot\\nExecStart=%s /srv/ask.py start\n' > $d/work.service; ln -sf ../work.service $d/default.target.wants/; chown -R lab-person /home/lab-person/.config; sync; reboot" % PY, 20); time.sleep(8); up(); began = time.time()
    while time.time() - began < 60 and "\nactive" not in vin(state)[1]:
        time.sleep(2)
    s = vin(state)[1]
    print("## its own service after the start: %d s; %s" % (time.time() - began, vin("u=$(id -u lab-person); ls -lZ /var/lib/systemd/linger; loginctl show-user lab-person -p Linger -p State; systemctl status user@$u --no-pager -n 12; journalctl -b -u systemd-logind --no-pager -n 8 -o cat; ausearch -m avc -ts boot 2>/dev/null | tail -5")[1][-2500:]))
    rightly("restart, nobody signed in: the person's own user service with linger starts it over the socket", "\nactive" in s, [s, vin("journalctl _UID=$(id -u lab-person) -n 4 --no-pager -o cat")[1]])
    user = vin("printf '[Service]\\nUser=t3free\\nExecStart=/bin/true\\n' > /home/lab-person/.config/systemd/user/other.service; setpriv --reuid lab-person --regid lab-person --init-groups env XDG_RUNTIME_DIR=/run/user/$(id -u lab-person) sh -c 'systemctl --user daemon-reload; systemctl --user start other; systemctl --user show other -p ExecMainStatus -p Result'")[1]
    rightly("a user service of the person cannot run as the second account", "ExecMainStatus=216" in user, user)
    for step in ("undo-record", "undo-rights", "undo-account"):
        vin("sync; rm -f /run/lab-held; (LAB_HOLD=%s setsid nohup %s undo >/root/hold.log 2>&1 &)" % (step, G))
        for _ in range(60):
            if vin("test -e /run/lab-held")[0] == 0:
                break
            time.sleep(0.5)
        power_cut(); boot(); c = json.loads(vin(G + "check")[1].split("\n")[-1]); r = json.loads(vin(G + "undo")[1].split("\n")[-1])
        rightly("power cut in undo at '%s': not called protected, run again" % step, not c["ok"] and r["ok"] and vin("ls -d /etc/t3code /var/lib/t3code-* /etc/systemd/system/t3code*; id t3free")[1].count("No such file") >= 2, [c["why"][:1], r])
        vin(G + SETUP)
if "again" in parts:
    vin(PY + " -c \"import sys;sys.path.insert(0,'/root/lab');import lab;lab.person();print(lab.setup())\"")
    vin("printf 'sleep 9999' > /var/lib/t3code-free/start; chown t3free /var/lib/t3code-free/start; loginctl enable-linger lab-person; d=/home/lab-person/.config/systemd/user; mkdir -p $d/default.target.wants; printf '[Service]\\nType=oneshot\\nExecStart=%s /srv/ask.py start\\n' > $d/work.service; ln -sf ../work.service $d/default.target.wants/; chown -R lab-person /home/lab-person/.config; sync" % PY)
    good = 0
    for n in range(10):
        vin("reboot", 20); time.sleep(8); up(); began = time.time(); live = False
        while time.time() - began < 45 and not live:
            live = vin("systemctl is-active t3code-free")[1] == "active"; time.sleep(1)
        good += live
        print("| restart %d | %s | %d s after the answer |" % (n + 1, "started" if live else "**NOT STARTED**", time.time() - began), flush=True)
        if not live:
            print(vin("ls -l /var/lib/systemd/linger; u=$(id -u lab-person); systemctl status user@$u user-runtime-dir@$u systemd-logind --no-pager -n 15; journalctl -b --no-pager -o cat -p warning | tail -25; journalctl -b --no-pager -o cat -u t3code-free -u t3code-gate -u 't3code-guard*' | tail; ausearch -m avc -ts boot | tail -8")[1][-5000:], flush=True)
    print("## started after %d of 10 restarts" % good)
    if good < 10:
        failed.append("again")
if "hunt" in parts:
    # The order of the restart that failed: the person has no manager at all, then linger on, its service, sync and reboot at once.
    print(vin("ls -ld /var/log/journal; systemctl --version | head -1; findmnt -no SOURCE,FSTYPE,OPTIONS /var; getenforce; ls -ldZ /var/lib/systemd/linger")[1], flush=True)
    print(vin(PY + " -c \"import sys;sys.path.insert(0,'/root/lab');import lab;lab.person();print(lab.setup())\"")[1], flush=True)
    vin("printf 'sleep 9999' > /var/lib/t3code-free/start; chown t3free /var/lib/t3code-free/start")
    boot_id = lambda: vin("cat /proc/sys/kernel/random/boot_id", 10)[1]
    def again(cmd):
        """Only a new start counts: the old one still answers while it ends."""
        old = boot_id(); vin(cmd + "; sync; reboot", 20); began = time.time()
        while time.time() - began < 240:
            new = vin("cat /proc/sys/kernel/random/boot_id", 10)
            if new[0] == 0 and new[1] != old:
                return
            time.sleep(0.3)
        print("LAB BROKE: no new start", flush=True); sys.exit(1)
    bad = 0
    for n in range(30):
        again("loginctl disable-linger lab-person; rm -rf /home/lab-person/.config/systemd")
        gone = vin("loginctl list-users --no-legend; ls /run/user")[1]
        again("loginctl enable-linger lab-person; d=/home/lab-person/.config/systemd/user; mkdir -p $d/default.target.wants; printf '[Service]\\nType=oneshot\\nExecStart=%s /srv/ask.py start\\n' > $d/work.service; ln -sf ../work.service $d/default.target.wants/; chown -R lab-person /home/lab-person/.config" % PY)
        began = time.time(); live = False
        while time.time() - began < 60 and not live:
            live = vin("systemctl is-active t3code-free", 10)[1] == "active"; time.sleep(0.5)
        took = time.time() - began
        print("| restart %d | %s | %.1f s after ssh answered |" % (n + 1, "started" if live else "**NOT STARTED**", took), flush=True)
        if not live or took > 5:
            bad += 1
            if bad < 5:
                print("before: %s" % gone.replace("\n", " "), flush=True)
                print(vin("journalctl --list-boots --no-pager | tail -3; ls -lZ /var/lib/systemd/linger; ls -laR /home/lab-person/.config/systemd; systemctl list-jobs --no-pager; u=$(id -u lab-person); systemctl status user@$u user-runtime-dir@$u systemd-logind --no-pager -n 20; echo ---- this start; journalctl -b --no-pager -o short-monotonic | grep -vE ' kernel: ' | tail -260")[1][-26000:], flush=True)
                print("---- the start before", vin("journalctl -b -1 --no-pager -o short-monotonic | grep -vE ' kernel: ' | tail -70")[1][-7000:], flush=True)
    print("## late or not started: %d of 30" % bad, flush=True)
power_cut()
print("## not as wanted: %s" % failed); sys.exit(1 if failed else 0)
