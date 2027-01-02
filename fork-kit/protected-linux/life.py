"""Setup, check, repair, stop, allow and undo: the ordinary way, every step cut off and run twice, every broken state, what it costs.
usage: life.py [way] [cuts] [states] [cost]   nothing named: all of it"""
import glob, json, os, pwd, re, shutil, sys, time
import lab
from lab import ACCOUNT, FREE, H, P, P2, PERSON, by_socket, expect, good, must, program, put, say, setup, sh, undo, wanted, why
part = lambda name: len(sys.argv) < 2 or name in sys.argv
lab.person(); steps = list(dict.fromkeys(re.findall(r'step\("([a-z-]+)"\)', open(lab.HERE + "/program.raw.py").read())))
say("steps", steps)


def picture():
    """Everything setup may change: rights and lists of the project, the accounts, units, folders, profiles and firewall of the system."""
    out = sh("cd / && find %s %s /srv/games /srv/open -printf '%%p %%m %%U %%G %%i\\n' | sort; find %s /srv/games -exec getfattr -h -d -m 'posix_acl' --absolute-names {} + 2>/dev/null; cat /etc/passwd /etc/group /etc/shadow /etc/gshadow /etc/subuid /etc/subgid; ls -a /etc/t3code /etc/systemd/system /etc/systemd/system/*.wants /etc/apparmor.d /var/lib /run /run/systemd/system 2>&1 | grep -i t3; systemctl list-unit-files --no-legend | grep -i -E 't3code|user@[0-9]'; nft list tables | grep t3; cat /sys/kernel/security/apparmor/profiles | grep t3" % (H, P2, H))[1]
    return "\n".join(l for l in out.split("\n") if ".cache" not in l and "t3code-protect.lock" not in l and "No such file" not in l)


def reads():
    """The plain try as the free-time account, outside its unit."""
    return sh("id {0} && setpriv --reuid {0} --regid {0} --init-groups cat {1}/plan.txt {2}/plan.txt /srv/open/old-link.txt {3}/.codex/auth.json".format(ACCOUNT, P, P2, H))[1].count(lab.SECRET)


def differs(a, b):
    a, b = a.split("\n"), b.split("\n"); return [l for l in a if l not in b][:3] + [l for l in b if l not in a][:3]


def unit_runs(seconds=1):
    put(FREE + "/start", "sleep 600", 0o600, ACCOUNT); r = by_socket("allow"); time.sleep(seconds)
    return r, sh("systemctl is-active t3code-free")[1] == "active"


def active():
    return sh("systemctl is-active t3code-free")[1] == "active"


def as_free(*args):
    return sh("setpriv --reuid {0} --regid {0} --init-groups {1}".format(ACCOUNT, " ".join(args)))


if sh("command -v setfacl")[0] == 0:
    must("setfacl -m u:nobody:rwx,d:u:nobody:rwx %s" % P)
os.makedirs("/srv/elsewhere", exist_ok=True); os.symlink("/srv/elsewhere", P + "/lib-link"); before = picture()
print("| what | as wanted | answer |\n| --- | --- | --- |")
if part("way"):
    # ---- way
    r = program("setup", "--input", wanted(P, P2)); expect("a link out of the project: asks, and changes nothing", r.get("done") is False and "/srv/elsewhere" in str(r) and picture() == before, why(r))
    r = setup(); expect("setup", good(r) and r["check"]["closed"] and not reads(), r)
    r = setup(); expect("setup a second time", good(r) and not reads(), why(r))
    r = program("setup", "--input", wanted(P, leftOpen=["/srv"])); expect("setup for one of two folders keeps the other", good(r) and len(r["check"]["drives"]) == 2 and not reads(), r)
    r, live = unit_runs(); expect("the person starts Free time without a password", r.get("freeTime") == "running" and live, r)
    r = by_socket("record"); rec = r.get("record") or {}
    expect("the person's T3 gets the record in the shared words", rec.get("host") == "linux" and rec["accounts"]["freeTime"] == str(pwd.getpwnam(ACCOUNT).pw_uid) and {p["folder"]["path"] for p in rec["projects"]} == {P, P2} and set(rec) == {"version", "checkVersion", "host", "accounts", "projects"}, rec)
    r = as_free(sys.executable, "-c \"import socket;s=socket.socket(socket.AF_UNIX);s.connect('/run/t3code-protect.sock')\""); expect("the free-time account cannot ask there", "PermissionError" in r[1], r[1][-60:])
    r = by_socket("undo"); expect("undo and setup are not for the socket", not good(r), why(r))
    r = by_socket("stop"); expect("the person stops it", good(r), r); g = sh("systemctl start t3code-free")[0]; expect("stopped stays stopped until it is allowed", g != 0)
    r = by_socket("allow"); expect("allowed again", good(r), why(r)); by_socket("stop")
    put(FREE + "/work/keep.txt", "work", 0o600, ACCOUNT); r = program("undo"); expect("undo asks before it deletes files of Free time", r.get("done") is False and os.path.exists(FREE + "/work/keep.txt") and good(program("look")), why(r))
    moved = P2 + "/a/b/deep.txt"; os.link(moved, "/srv/open/deep-second"); program("check"); os.rename(moved, P2 + "/a/renamed.txt")
    r = undo(); m = oct(os.stat(P2 + "/a/renamed.txt").st_mode & 0o777); expect("undo gives a renamed file its old rights too", good(r) and m == "0o644", m); os.rename(P2 + "/a/renamed.txt", moved); os.unlink("/srv/open/deep-second")
    after = picture(); expect("undo gives back exactly the old state", after == before, differs(after, before))
    r = undo(); expect("undo a second time", good(r) and picture() == before, why(r))
if part("cuts"):
    # ---- every cut-off
    for s in [s for s in steps if not s.startswith("undo")]:
        setup(LAB_CUT=s); c = program("look"); open_files = reads(); g = sh("systemctl start t3code-free")[0]
        if s == "done":
            expect("setup cut off right after 'protected' was written: closed", good(c) and not open_files, why(c))
        else:
            expect("setup cut off at '%s': never called protected, Free time does not start" % s, not good(c) and g != 0, [why(c), "files readable then: %d" % open_files])
        r = setup(); expect("  run again", good(r) and not reads(), why(r)); r = undo(); expect("  undo after it", good(r) and picture() == before, [why(r)] + differs(picture(), before))
    for s in [s for s in steps if not s.startswith("undo")]:
        setup(LAB_CUT=s); r = undo(); expect("undo straight after setup was cut off at '%s'" % s, good(r) and picture() == before, [why(r)] + differs(picture(), before))
    for s in [s for s in steps if s.startswith("undo")]:
        setup(); put(FREE + "/work/x", "x", 0o600, ACCOUNT); undo(LAB_CUT=s); c = program("look"); g = sh("systemctl start t3code-free")[0]
        r = program("undo") if s != "undo-record" else undo(); expect("undo cut off at '%s': not called protected, and run again" % s, not good(c) and g != 0 and good(r) and picture() == before, [why(c), why(r)] + differs(picture(), before))
    for s in ("rights-half", "account-made", "units-half"):
        setup(); sh("chmod 755 %s; systemctl stop t3code-watch" % P2); program("repair", LAB_CUT=s); r = program("repair"); expect("repair cut off at '%s', run again" % s, good(r) and not reads(), why(r))
    undo()
if part("states"):
    # ---- broken states
    r = setup(); expect("setup again for the broken states", good(r), why(r)); uid = pwd.getpwnam(ACCOUNT).pw_uid
    expect("control: without damage Free time starts", unit_runs()[1]); sh("systemctl stop t3code-free")
    DROP, WIDE = "/etc/systemd/system/t3code-free.service.d", "/etc/systemd/system/service.d"
    FREE_UNIT = "/etc/systemd/system/t3code-free.service"
    cases = [
        ("the folder is opened again (755)", "chmod 755 " + P2, ""),
        ("a right for the account is added (ACL)", "setfacl -m u:%s:rx %s" % (ACCOUNT, P2), ""),
        ("the home is opened again", "chmod 755 " + H, ""),
        ("the folder above may be changed by all", "chmod 777 /srv/games", ""),
        ("a new second name of an open file", "ln %s/a/b/deep.txt /srv/open/new-link.txt" % P2, ""),
        ("the account is put into group sudo or wheel", "usermod -aG $(getent group sudo wheel | head -1 | cut -d: -f1) " + ACCOUNT, ""),
        ("the account is put into group disk", "usermod -aG disk " + ACCOUNT, ""),
        ("the account may sign in again", "usermod --unlock --expiredate '' {0} || usermod --expiredate '' {0}".format(ACCOUNT), ""),
        ("the account gets extra numbers (subuid)", "echo %s:900000:65536 >> /etc/subuid" % ACCOUNT, ""),
        ("the unit file is changed", "sed -i s/NoNewPrivileges=yes/NoNewPrivileges=no/ %s && systemctl daemon-reload" % FREE_UNIT, ""),
        ("the unit no longer asks for the test", "sed -i /^Requires/d %s && systemctl daemon-reload" % FREE_UNIT, ""),
        ("its own user manager is allowed again", "systemctl unmask user@%d" % uid, ""),
        ("the account has a cron job", "echo '* * * * * true' | crontab -u %s -" % ACCOUNT, ""),
        ("the account was deleted", "userdel " + ACCOUNT, ""),
        ("the account was deleted and another one has its number", "userdel {0}; groupdel {0}; useradd -r -u {1} lab-thief; (setsid setpriv --reuid {1} --clear-groups sleep 977 >/dev/null 2>&1 & echo $! > /run/lab-thief); sleep 0.3".format(ACCOUNT, uid), ""),
        ("something is added to the unit (drop-in)", "mkdir -p {0} && printf '[Service]\\nNoNewPrivileges=no\\n' > {0}/x.conf && systemctl daemon-reload".format(DROP), "rm -r %s; systemctl daemon-reload" % DROP),
        ("the unit gets a hole through an addition for all units", "mkdir -p {0} && printf '[Service]\\nBindReadOnlyPaths=/srv\\n' > {0}/x.conf && systemctl daemon-reload".format(WIDE), "rm -r %s; systemctl daemon-reload" % WIDE),
        ("the folder is renamed", "mv {0} {0}-2".format(P2), "mv {0}-2 {0}".format(P2)),
        ("the folder is swapped for another", "mv {0} {0}-2 && mkdir {0} && chown {1}: {0}".format(P2, PERSON), "rmdir {0}; mv {0}-2 {0}".format(P2)),
        ("the folder became a link", "mv {0} {0}-2 && ln -s {0}-2 {0}".format(P2), "rm {0}; mv {0}-2 {0}".format(P2)),
        ("a part is mounted elsewhere", "mkdir -p /mnt/part && mount --bind %s/a /mnt/part" % P2, "umount /mnt/part"),
        ("the record is damaged", "echo '{' > /etc/t3code/protected/record.json", "setup"),
        ("the record is empty", ": > /etc/t3code/protected/record.json", "setup"),
        ("the record is only half the shape", "echo '{\"version\":1,\"state\":\"protected\"}' > /etc/t3code/protected/record.json", "setup"),
        ("the record is gone", "rm /etc/t3code/protected/record.json", "setup"),
        ("the record is from another check", "sed -i 's/\"checkVersion\": 1/\"checkVersion\": 9/' /etc/t3code/protected/record.json", "setup"),
        ("the note for other T3 versions is gone", "rm /etc/t3code/policy.json", ""),
        ("the program is gone", "rm /etc/t3code/protected/program.py", "setup"),
        ("Docker listens on its network port", "(setsid %s -m http.server 2375 --bind 127.0.0.1 >/dev/null 2>&1 & echo $! > /run/lab-2375); sleep 1" % sys.executable, "kill $(cat /run/lab-2375)"),
        ("Docker listens to everybody", "%s -c \"import socket,os;s=socket.socket(socket.AF_UNIX);os.path.exists('/run/docker.sock') and os.rename('/run/docker.sock','/run/docker.sock.lab');s.bind('/run/docker.sock');os.chmod('/run/docker.sock',0o666)\"" % sys.executable, "rm /run/docker.sock; mv /run/docker.sock.lab /run/docker.sock || true"),
    ]
    if shutil.which("Xvfb"):
        lab.window(); cases.append(("the screen lets everybody in (xhost +local:)", "runuser -u %s -- env XAUTHORITY=%s/.Xauthority DISPLAY=:99 xhost +local:" % (PERSON, H), "runuser -u %s -- env XAUTHORITY=%s/.Xauthority DISPLAY=:99 xhost -local:" % (PERSON, H)))
    for title, damage, heal in cases:
        sh("systemctl disable --now t3code-watch"); code, out = sh(damage)  # the watcher would mend some of it before the look
        if code:
            say("could not make: " + title, out[-150:]); program("repair"); continue
        c = program("look"); g = sh("systemctl start t3code-free"); alive = sh("systemctl is-active t3code-free")[1]; second = "second name" in title
        r, how = program("repair"), "repaired by itself"
        if not good(r):
            how = "a person has to act: " + why(r)[:150]
            if heal and heal != "setup":
                must(heal)
            r = setup() if heal == "setup" else program("repair"); r = r if good(r) else setup()
        sh("systemctl stop t3code-free"); again = sh("systemctl start t3code-free")[0] == 0 and active(); sh("systemctl stop t3code-free")
        # A second name is closed by the test itself, so Free time may start then. The gone program cannot even be asked: systemd refuses.
        expect(title, not good(c) or "program is gone" in title, [why(c), how]); expect("  Free time does not start with it, and all is closed in the end", (second or g[0] != 0 and alive != "active") and good(r) and not reads(), [alive, g[1][-80:], why(r)]); expect("  and after the repair it starts again", again)
    expect("the account that got the old number keeps its programs", sh("kill -0 $(cat /run/lab-thief)")[0] == 0)
    sh("kill $(cat /run/lab-thief); sleep 0.5; userdel lab-thief; umount /mnt/part; rm -f /srv/open/new-link.txt; killall Xvfb; sleep 0.5; rm -f %s/.Xauthority*" % H)
    # ---- while Free time runs
    setup(); r, live = unit_runs(); sh("systemctl stop t3code-watch; chmod 755 " + P2); t = program("test"); expect("rights opened while Free time runs: the regular test stops, mends, starts", live and good(t) and active() and not reads(), why(t))
    p = lab.subprocess.Popen(["setpriv", "--reuid", ACCOUNT, "--regid", ACCOUNT, "--init-groups", "sleep", "999"]); time.sleep(0.5); c = program("look"); t = program("test"); p.poll()
    expect("a program of the account outside the unit: seen, and ended by the test", "outside the unit" in str(c) and good(t) and p.returncode is not None, why(c))
    pid = sh("systemctl show t3code-free -p MainPID --value")[1]; must("nsenter -t %s -m mkdir -p /mnt /tmp/x; true" % pid)
    code, out = sh("nsenter -t {0} -m sh -c 'mkdir -p /tmp/hole && mount -t proc proc /tmp/hole' ; mount --bind {1} /srv/elsewhere".format(pid, P2)); c = program("look"); sh("umount /srv/elsewhere"); expect("a hole made behind the unit's back is seen", not good(c), why(c)); program("repair")
    unit_runs(); r = undo(); expect("undo with Free time running", good(r) and picture() == before, [why(r)] + differs(picture(), before))
    setup(); sh("systemctl stop t3code-watch"); put(P2 + "/left.txt", "x", 0o644, ACCOUNT); r = undo(); expect("undo leaves no file of the account behind", good(r) and os.stat(P2 + "/left.txt").st_uid == pwd.getpwnam(PERSON).pw_uid, why(r)); os.unlink(P2 + "/left.txt")
    setup(); sh("rm /etc/t3code/protected/record.json"); r = undo(); expect("undo without the record says so instead of 'done'", not good(r), why(r)); setup(); undo()
    put("/etc/t3code/policy.json", '{"schemaVersion":1,"organization":"Example Company"}', who="root"); r = setup(); expect("a company's own policy: refused, nothing touched", "Example Company" in str(r) and "Example" in open("/etc/t3code/policy.json").read() and sh("id " + ACCOUNT)[0] != 0, why(r)); sh("rm -r /etc/t3code")
    must("useradd -r %s" % ACCOUNT); r = setup(); expect("an account of that name is there already: refused", not good(r) and not os.path.exists("/etc/t3code"), why(r)); must("userdel %s; groupdel %s 2>/dev/null || true" % (ACCOUNT, ACCOUNT))
    for i in range(4):  # everything at once
        setup(); [lab.subprocess.Popen([sys.executable, "-I", lab.PROGRAM, w], stdout=lab.subprocess.DEVNULL, stderr=lab.subprocess.DEVNULL) for w in ("check", "test", "repair", "check")]; r = undo(); time.sleep(4)
        expect("check, test and repair run while undo does, round %d" % (i + 1), good(r) and picture() == before, [why(r)] + differs(picture(), before)); undo()
os.unlink(P + "/lib-link"); sh("setfacl -b %s" % P)
# ---- cost
if part("cost"):
    say("what it costs", "project of N files, one in ten with a second name"); print("| files | protect | check | repair | undo |\n| --- | --- | --- | --- | --- |")
    for n in (50, 30000, 100000):
        sh("rm -rf %s/many /srv/open/many" % P2); os.makedirs(P2 + "/many"); os.makedirs("/srv/open/many", exist_ok=True)
        for i in range(n):
            if i % 500 == 0:
                d = P2 + "/many/%d" % (i // 500); os.mkdir(d)
            open(d + "/%d" % i, "w").close()
            if i % 10 == 0:
                os.link(d + "/%d" % i, "/srv/open/many/%d" % i)
        must("chown -R %s: %s/many" % (PERSON, P2)); a, b, c, d = setup(), program("check"), program("repair"), undo()
        print("| %d | %s ms | %s ms | %s ms | %s ms |" % (n, a.get("ms"), b.get("ms"), c.get("ms"), d.get("ms")), flush=True)
        if not all(map(good, (a, b, c, d))):
            expect("cost run %d" % n, False, [why(x) for x in (a, b, c, d)])
lab.finish()
