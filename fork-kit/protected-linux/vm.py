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
began = time.time(); code, out = vin("sh -c 'if command -v bash; then bash /root/lab/pkgs.sh; else touch /etc/t3-lab-disposable; fi'", 1200)
print("## the packages took %d s (%d) %s" % (time.time() - began, code, out[-200:] if code else ""), flush=True)
PY = vin("command -v python3 || ls /usr/libexec/platform-python")[1].split("\n")[-1]
PROGRAM = PY + " -I /etc/t3code/protected/program.py "
DRIVE = PY + " -I /root/lab/drive.py /srv/t3app/program.raw.py "


def asks(command):
    """The one line of JSON the program answers with."""
    out = vin(command + " 2>/dev/null")[1]
    try:
        return json.loads(out.split("\n")[-1])
    except ValueError:
        return {"closed": False, "error": out[-300:]}


good = lambda r: bool(r.get("done") or r.get("closed"))
why = lambda r: json.dumps({k: r[k] for k in ("reason", "notPossible", "detail", "error", "told") if k in r})[:300]
failed = []
if parts[0].startswith("refuse="):
    # A computer that must be refused: the reason has to name it, and nothing may have changed.
    text = parts[0].split("=", 1)[1].replace("_", " ")
    print(vin(". /etc/os-release; echo $PRETTY_NAME; (systemctl --version || ps -o comm= -p 1 || cat /proc/1/comm) 2>/dev/null | head -1")[1])
    code, out = vin("(adduser -D p || useradd p) 2>/dev/null; mkdir -p /home/p/x; chown -R p /home/p; cat /etc/passwd > /tmp/b; %s -I /root/lab/program.raw.py setup --person p --account codex/codex /home/p/x; echo; cmp /etc/passwd /tmp/b && ls -d /etc/t3code /var/lib/t3code-free 2>&1" % PY)
    print(out); power_cut(); sys.exit(0 if text in out and '"closed": false' in out and "t3-free-time" not in out.replace("the name", "") and out.count("No such file") + out.count("cannot access") >= 1 else 1)
for part in parts:
    if part in ("boot", "restarts"):
        continue
    print("# %s" % part, flush=True)
    if vin("cd /root/lab && %s -u %s.py" % (PY, part), 1500, show=True)[0]:
        failed.append(part)
    vin(DRIVE + "undo --delete-free-time-files"); vin("umount /srv/*; rm -rf /srv/many /srv/open/many; systemctl daemon-reload"); vin("sync; reboot", 20); time.sleep(8); up()
def expect(title, ok, detail):
    print("| %s | %s | %s |" % (title, "yes" if ok else "**NO**", str(detail).replace("\n", " ")[-330:]), flush=True)
    if not ok:
        failed.append(title)


WANTS = "/etc/systemd/system/multi-user.target.wants/t3code-free.service"
# Lab only: systemd is asked to start Free time at every start, so a start without a good test would show.
ask = "mkdir -p /etc/systemd/system/multi-user.target.wants && ln -sf ../t3code-free.service %s && systemctl daemon-reload" % WANTS
start_file = "mkdir -p /var/lib/t3code-free; printf 'touch $HOME/was-here; sleep 9999' > /var/lib/t3code-free/start; chown t3-free-time /var/lib/t3code-free/start"
SETUP = DRIVE + "setup --input /srv/wanted.json"
UNDO = DRIVE + "undo --delete-free-time-files"
LOOK = DRIVE + "look"


def state():
    return vin("cat /proc/sys/kernel/random/boot_id | cut -c1-8; systemctl is-active t3code-free; test -e /var/lib/t3code-free/was-here && echo AGENTS-RAN")[1]


def restart():
    """Believed only when the computer really is in a new start: the old one still answers while it ends."""
    old = vin("cat /proc/sys/kernel/random/boot_id", 10)[1]; vin("sync; reboot", 20)
    for _ in range(300):
        new = vin("cat /proc/sys/kernel/random/boot_id", 10)
        if new[0] == 0 and new[1] != old:
            return
        time.sleep(0.5)
    print("LAB BROKE: no new start"); sys.exit(1)


def waits(test, most):
    began = time.time()
    while time.time() - began < most:
        if test():
            return time.time() - began
        time.sleep(0.5)
    return None


def prepare():
    vin(PY + " -c \"import sys;sys.path.insert(0,'/root/lab');import lab;lab.person();lab.wanted(lab.P,lab.P2)\"")


def hold(step, command, before=""):
    """The power goes at exactly this step."""
    vin("sync; rm -f /run/lab-held; (LAB_HOLD=%s setsid nohup %s >/root/hold.log 2>&1 &)" % (step, command))
    if waits(lambda: vin("test -e /run/lab-held")[0] == 0, 60) is None:
        expect("reached " + step, False, vin("cat /root/hold.log")[1]); return False
    vin(before or "true"); power_cut(); boot(); return True


if "boot" in parts:
    print("# boot\n| what | as wanted | answer |\n| --- | --- | --- |", flush=True)
    vin("loginctl disable-linger lab-person"); prepare()
    rights = lambda: vin("find /home/lab-person /srv/games -printf '%p %m %U\\n' | grep -v cache | sort | cksum")[1]
    old_rights = rights()
    for step in ("note", "account", "units", "rights-half", "checked", "done"):
        if not hold(step, SETUP, "%s; %s; sync -f /etc" % (start_file, ask) if step in ("units", "rights-half", "checked") else ""):
            continue
        time.sleep(3); s, c = state(), asks(LOOK)
        if step == "done":
            expect("power cut right after setup wrote 'protected'", good(c), why(c)); continue
        expect("power cut in setup at '%s': not called protected, nothing ran" % step, not good(c) and "AGENTS-RAN" not in s and "\nactive" not in s, [s, why(c)])
        vin("rm -f " + WANTS); r = asks(SETUP); expect("  run again after the start", good(r), why(r)); asks(UNDO); expect("  undo: the old rights", rights() == old_rights, "")
    asks(SETUP); vin(start_file + "; rm -f /var/lib/t3code-free/was-here; " + ask); restart()
    took = waits(lambda: "AGENTS-RAN" in state(), 60); who = vin("loginctl list-sessions --no-legend | grep -c lab-person")[1]
    expect("restart, nobody signed in: starts after a good test", took is not None and who == "0", [state(), "sessions: " + who])
    c = asks(PROGRAM + "check"); expect("  closed, and the watcher and the firewall rule are back", good(c) and ("told" not in c or not vin("command -v nft")[1]), why(c))
    vin("systemctl disable t3code-watch; rm %s; %s; rm /var/lib/t3code-free/was-here; usermod -aG disk t3-free-time" % (WANTS, ask)); restart(); time.sleep(12)
    s = state(); expect("restart after the account got a strong group: does not start", "\nactive" not in s and "AGENTS-RAN" not in s, s)
    asks(PROGRAM + "repair"); vin("rm -f %s; systemctl daemon-reload" % WANTS); restart(); asks(UNDO); expect("undo after two more starts: every old right, also where a drive has another number now", rights() == old_rights, "")
    asks(SETUP)
    for step in ("undo-record", "undo-rights", "undo-account"):
        if hold(step, UNDO):
            c = asks(LOOK); r = asks(UNDO); left = vin("ls -d /etc/t3code /var/lib/t3code-* /etc/systemd/system/t3code* 2>/dev/null; id t3-free-time 2>/dev/null")[1]
            expect("power cut in undo at '%s': not called protected, run again" % step, not good(c) and good(r) and not left and rights() == old_rights, [why(c), why(r), left])
        asks(SETUP)
    asks(UNDO)
if "restarts" in parts:
    # Nobody signs in: the person's own service, kept by linger, asks for Free time over the socket.
    prepare(); r = asks(SETUP); expect("setup", good(r), why(r)); late = []
    vin("mkdir -p /var/log/journal; systemctl restart systemd-journald; " + start_file)
    for n in range(25):
        vin("loginctl disable-linger lab-person; sleep 1; loginctl enable-linger lab-person; d=/home/lab-person/.config/systemd/user; mkdir -p $d/default.target.wants; printf '[Service]\\nType=oneshot\\nExecStart=%s /srv/ask.py allow\\n' > $d/work.service; ln -sf ../work.service $d/default.target.wants/; chown -R lab-person /home/lab-person/.config" % PY)
        restart(); took = waits(lambda: vin("systemctl is-active t3code-free")[1] == "active", 90); late.append(took)
        print("| restart %d | %s |" % (n + 1, "started %.1f s after the answer" % took if took is not None else "**NOT STARTED**"), flush=True)
        if took is None:
            print(vin("systemctl list-jobs --no-pager; journalctl -b --no-pager -o short-monotonic | grep -v ' kernel: ' | tail -200")[1][-20000:], flush=True)
    expect("Free time came back after each of %d restarts" % len(late), None not in late, "longest %.1f s" % max(t or 0 for t in late))
power_cut()
print("## not as wanted: %s" % failed); sys.exit(1 if failed else 0)
