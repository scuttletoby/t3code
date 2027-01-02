"""Setup, check, repair, stop and undo: every step cut off and run twice, every broken state, and what it costs."""
import glob, json, os, pwd, re, sys, time
import lab
from lab import FREE, GUARD, H, P, P2, PERSON, by_socket, guard, must, put, say, setup, sh
lab.person(); steps = list(dict.fromkeys(re.findall(r'cut\("([a-z-]+)"\)', open(lab.HERE + "/guard.py").read())))
fails = []


def rightly(title, ok, detail=""):
    print("| %s | %s | %s |" % (title, "yes" if ok else "**NO**", json.dumps(detail)[:260]), flush=True)
    if not ok:
        fails.append(title)


def picture():
    """Everything setup may change: rights and lists of the project, the accounts, units and folders of the system."""
    out = sh("cd / && find %s %s /srv/games /srv/open -printf '%%p %%m %%U %%G %%i\\n' | sort; find %s /srv/games -exec getfattr -h -d -m 'posix_acl' --absolute-names {} + 2>/dev/null; cat /etc/passwd /etc/group /etc/shadow /etc/gshadow /etc/subuid /etc/subgid; ls /etc/t3code /etc/systemd/system /etc/systemd/system/*.wants /var/lib /run/systemd/system 2>&1 | grep -i t3code; systemctl list-unit-files --no-legend | grep -i -E 't3code|user@[0-9]'" % (H, P2, H))[1]
    return "\n".join(l for l in out.split("\n") if ".cache" not in l)


def reads():
    """The plain try as the free-time account, outside its unit."""
    return sh("id t3free && setpriv --reuid t3free --regid t3free --init-groups cat %s/plan.txt %s/plan.txt /srv/open/old-link.txt %s/.codex/auth.json" % (P, P2, H))[1].count(lab.SECRET)


def unit_runs(seconds=1):
    put(FREE + "/start", "sleep 600", 0o600, "t3free"); r = by_socket("start"); time.sleep(seconds)
    live = sh("systemctl is-active t3code-free")[1] == "active"; return r, live


if sh("command -v setfacl")[0] == 0:
    must("setfacl -m u:nobody:rwx,d:u:nobody:rwx %s" % P)
before = picture()
print("| what | as wanted | answer |\n| --- | --- | --- |")
r = setup(); rightly("setup", r["ok"] and not reads(), r)
r = setup(); rightly("setup a second time", r["ok"] and not reads(), r)
r, live = unit_runs(); rightly("the person starts Free time without a password", r["ok"] and live, r)
r = by_socket("stop"); rightly("the person stops it", r["ok"], r)
r = sh("setpriv --reuid t3free --regid t3free --init-groups %s -c \"import socket;s=socket.socket(socket.AF_UNIX);s.connect('/run/t3code-guard.sock')\"" % sys.executable)
rightly("the free-time account cannot use that door", "PermissionError" in r[1], r[1][-60:])
r = guard("undo"); after = picture(); rightly("undo gives back exactly the old state", r["ok"] and after == before, [l for l in after.split("\n") if l not in before][:3] + [l for l in before.split("\n") if l not in after][:3])
r = guard("undo"); rightly("undo a second time", r["ok"] and picture() == before, r)

for step in [s for s in steps if not s.startswith("undo")]:
    guard(*["setup", "--person", PERSON, P, P2], LAB_CUT=step)
    c = guard("check"); open_files = reads() if sh("id t3free")[0] == 0 else 0
    g = sh("systemctl start t3code-free")[0]
    rightly("setup cut off at '%s': %s" % (step, "already finished" if step == "done" else "never called protected, Free time does not start"), (c["ok"] and not open_files) if step == "done" else (not c["ok"] and g != 0), [c["why"][:2], "files readable then: %d" % open_files])
    r = setup(); rightly("  run again", r["ok"] and not reads(), r)
    r = guard("undo"); rightly("  undo after it", r["ok"] and picture() == before, r)
for step in [s for s in steps if not s.startswith("undo")]:
    guard(*["setup", "--person", PERSON, P, P2], LAB_CUT=step); r = guard("undo")
    rightly("undo straight after setup was cut off at '%s'" % step, r["ok"] and picture() == before, r)
for step in [s for s in steps if s.startswith("undo")]:
    setup(); guard("undo", LAB_CUT=step); c = guard("check"); g = sh("systemctl start t3code-free")[0]
    r = guard("undo"); rightly("undo cut off at '%s': not called protected, and run again" % step, not c["ok"] and g != 0 and r["ok"] and picture() == before, [c["why"][:1], r])

must_ok = setup(); rightly("setup again for the broken states", must_ok["ok"])
uid = pwd.getpwnam("t3free").pw_uid
DROP = "/etc/systemd/system/t3code-free.service.d"
cases = [
    ("the folder is opened again (755)", "chmod 755 " + P2, ""),
    ("a right for the account is added (ACL)", "setfacl -m u:t3free:rx %s" % P2, ""),
    ("the home is opened again", "chmod 755 " + H, ""),
    ("the folder above may be changed by all", "chmod 777 /srv/games", ""),
    ("a new second name of an open file", "ln %s/a/b/deep.txt /srv/open/new-link.txt" % P2, ""),
    ("the account is put into group sudo or wheel", "usermod -aG $(getent group sudo wheel | head -1 | cut -d: -f1) t3free", ""),
    ("the account is put into group disk", "usermod -aG disk t3free", ""),
    ("the account may sign in again", "usermod --unlock --expiredate '' t3free || usermod --expiredate '' t3free", ""),
    ("the account gets extra numbers (subuid)", "echo t3free:900000:65536 >> /etc/subuid", ""),
    ("the unit file is changed", "sed -i s/NoNewPrivileges=yes/NoNewPrivileges=no/ /etc/systemd/system/t3code-free.service && systemctl daemon-reload", ""),
    ("its own user manager is allowed again", "systemctl unmask user@%d" % uid, ""),
    ("the account has a cron job", "echo '* * * * * true' | crontab -u t3free -", ""),
    ("the account was deleted", "userdel t3free", "setup"),
    ("something is added to the unit (drop-in)", "mkdir -p {0} && printf '[Service]\\nNoNewPrivileges=no\\n' > {0}/x.conf && systemctl daemon-reload".format(DROP), "rm -r %s; systemctl daemon-reload" % DROP),
    ("the unit gets a hole through a distribution-wide addition", "mkdir -p /etc/systemd/system/service.d && printf '[Service]\\nBindReadOnlyPaths=/srv\\n' > /etc/systemd/system/service.d/x.conf && systemctl daemon-reload", "rm -r /etc/systemd/system/service.d; systemctl daemon-reload"),
    ("the folder is renamed", "mv {0} {0}-2".format(P2), "mv {0}-2 {0}".format(P2)),
    ("the folder is swapped for another", "mv {0} {0}-2 && mkdir {0} && chown {1}: {0}".format(P2, PERSON), "rmdir {0}; mv {0}-2 {0}".format(P2)),
    ("the folder became a link", "mv {0} {0}-2 && ln -s {0}-2 {0}".format(P2), "rm {0}; mv {0}-2 {0}".format(P2)),
    ("a part is mounted elsewhere", "mkdir -p /mnt/part && mount --bind %s/a /mnt/part" % P2, "umount /mnt/part"),
    ("the record is damaged", "echo '{' > /etc/t3code/protected/record.json", "setup"),
    ("the record is empty", ": > /etc/t3code/protected/record.json", "setup"),
    ("the record is gone", "rm /etc/t3code/protected/record.json", "setup"),
    ("the note for other T3 versions is gone", "mv /etc/t3code/policy.json /root/", "mv /root/policy.json /etc/t3code/"),
    ("Docker listens on its network port", "(setsid %s -m http.server 2375 --bind 127.0.0.1 >/dev/null 2>&1 & echo $! > /run/lab-2375); sleep 1" % sys.executable, "kill $(cat /run/lab-2375)"),
    ("Docker listens to everybody", "%s -c \"import socket,os;s=socket.socket(socket.AF_UNIX);os.path.exists('/run/docker.sock') and os.rename('/run/docker.sock','/run/docker.sock.lab');s.bind('/run/docker.sock');os.chmod('/run/docker.sock',0o666)\"" % sys.executable, "rm /run/docker.sock; mv /run/docker.sock.lab /run/docker.sock || true"),
]
if lab.shutil.which("Xvfb"):
    lab.window(); cases.append(("the screen lets everybody in (xhost +local:)", "runuser -u %s -- env XAUTHORITY=%s/.Xauthority DISPLAY=:99 xhost +local:" % (PERSON, H), "runuser -u %s -- env XAUTHORITY=%s/.Xauthority DISPLAY=:99 xhost -local:" % (PERSON, H)))
rightly("check is clean before", guard("check")["ok"])
for title, damage, heal in cases:
    code, out = sh(damage)
    if code:
        say("could not make: " + title, out[-150:]); continue
    c = guard("check"); s = by_socket("start"); alive = sh("systemctl is-active t3code-free")[1]
    how = "repaired by itself"
    r = guard("repair")
    if not r["ok"]:
        how = "a person has to act: " + "; ".join(r["why"])[:90]
        if heal and heal != "setup":
            must(heal)
        r = setup() if heal == "setup" or "renamed" not in title else guard("repair")
        r = r if r["ok"] else setup()
    rightly(title, not c["ok"] and not s["ok"] and alive != "active" and r["ok"] and not reads(), [c["why"][:1], how])
sh("umount /mnt/part; rm -f /srv/open/new-link.txt; killall Xvfb")

r, live = unit_runs(); sh("chmod 755 " + P2); t = guard("tick"); rightly("rights opened while Free time runs: the regular test stops, repairs, starts", live and t["ok"] and sh("systemctl is-active t3code-free")[1] == "active" and not reads(), t)
sh("chmod 755 %s; usermod -aG disk t3free; systemctl mask --now t3code-guard.socket" % P2); guard("tick"); sh("systemctl unmask t3code-guard.socket"); guard("repair")
r = guard("undo"); rightly("undo at the end, with Free time running", r["ok"], r)
setup(); sh("rm /etc/t3code/protected/record.json"); r = guard("undo"); rightly("undo without the record: says so instead of 'done'", not r["ok"], r); setup(); guard("undo")
if sh("command -v setfacl")[0] == 0:
    sh("setfacl -b %s" % P)

say("what it costs", "project of N files, one in ten with a second name")
print("| files | protect | check | repair | undo |\n| --- | --- | --- | --- | --- |")
for n in (50, 30000, 100000):
    sh("rm -rf %s/many /srv/open/many" % P2); os.makedirs(P2 + "/many"); os.makedirs("/srv/open/many", exist_ok=True)
    for i in range(n):
        if i % 500 == 0:
            d = P2 + "/many/%d" % (i // 500); os.mkdir(d)
        open(d + "/%d" % i, "w").close()
        if i % 10 == 0:
            os.link(d + "/%d" % i, "/srv/open/many/%d" % i)
    must("chown -R %s: %s/many" % (PERSON, P2))
    a, b, c, d = setup(), guard("check"), guard("repair"), guard("undo")
    print("| %d | %d ms | %d ms | %d ms | %d ms |" % (n, a["ms"], b["ms"], c["ms"], d["ms"]), flush=True)
    if not (a["ok"] and b["ok"] and c["ok"] and d["ok"]):
        fails.append("cost run %d %s" % (n, [a, b, c, d]))
say("not as wanted", fails); sys.exit(1 if fails else 0)
