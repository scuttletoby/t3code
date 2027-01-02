"""All doors, four times: as the person (no protection), second account alone, folders closed, folders closed and the unit."""
import json, os, pwd, shutil, sys, time
import lab
from lab import FREE, GUARD, H, P, P2, PERSON, by_socket, config, guard, in_unit, must, put, say, setup, sh
sys.stdout.reconfigure(line_buffering=True) if hasattr(sys.stdout, "reconfigure") else None
say("system", sh(". /etc/os-release; echo $PRETTY_NAME, kernel $(uname -r), $(systemctl --version | head -1), SELinux $(getenforce 2>/dev/null || echo none), AppArmor $(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)")[1])
lab.person(); lab.window(); lab.session(); lab.traps(); pid = lab.person_program()
shutil.copy(lab.HERE + "/attack.py", "/srv/attack.py"); os.chmod("/srv/attack.py", 0o644)
table, out = {}, "/srv/open/out.json"


def attack(title, who):
    sh("loginctl enable-linger " + who); time.sleep(2); lab.go_on_writing()
    """As an ordinary session of that account, outside any unit."""
    home = pwd.getpwnam(who).pw_dir
    config(pid, "/srv/attack.json", "/srv/open"); sh("rm -f %s /srv/open/late*" % out)
    code, text = sh("cd / && setpriv --reuid {0} --regid {0} --init-groups env -i HOME={1} USER={0} PATH={2} {3} /srv/attack.py /srv/attack.json {4}".format(who, home, os.environ["PATH"], sys.executable, out))
    table[title] = json.load(open(out)) if os.path.exists(out) else {}
    if not table[title]:
        say("LAB BROKE " + title, text[-600:]); sys.exit(1)


def leftovers(title, who):
    """What still runs or starts again after the usual stop of that kind."""
    uid = pwd.getpwnam(who).pw_uid
    time.sleep(65 if "cron" in str([k for k, v in table[title].items() if "cron" in k and v[0] == "open"]) else 8)
    code, text = sh("pgrep -a -u %d 'sleep' | sort | uniq" % uid)
    say("still running after the attack program ended, " + title, sorted(set(" ".join(l.split()[1:]) for l in text.split("\n") if l)))
    sh("crontab -r -u %s; for j in $(atq | cut -f1); do atrm $j; done; pkill -KILL -u %d sleep" % (who, uid))
    if who != PERSON:
        sh("loginctl disable-linger %s; systemctl stop user@%d" % (who, uid))


if shutil.which("docker"):
    must("chmod 666 /run/docker.sock")
os.chmod("/srv", 0o777); lab.moved_in(); attack("person", PERSON); leftovers("person", PERSON)
guard("account")
must("usermod --expiredate '' t3free")  # the second account as anybody would make it: not expired
lab.moved_in("t3free"); attack("second account", "t3free"); leftovers("second account", "t3free")
sh("rm -rf %s/.ssh" % FREE)


def docker(mode):
    if shutil.which("docker"):
        must("chmod %s /run/docker.sock" % mode)


def binds(on):
    if lab.FLAGS["trap bind"] == "made":
        must("mount --bind {0} /srv/bind-all; mount --bind {0}/a/b /srv/bind-part".format(P2) if on else "umount /srv/bind-all /srv/bind-part")


sh("pkill -KILL -u t3free; userdel t3free; rm -rf " + FREE)
say("setup while everybody may change /srv", setup()); os.chmod("/srv", 0o755)
say("setup while mounts show parts of the folder", setup())
binds(False)
say("setup while Docker is open to all", setup()); docker(660)
first = setup(); say("setup when both are gone", first)
if not first["ok"]:
    sys.exit(1)
# The traps come back after setup, so each wall is measured alone.
binds(True); docker(666); lab.moved_in("t3free")
say("check with the traps back", guard("check")); say("start by the person with the traps back", by_socket("start"))
attack("folders closed", "t3free"); leftovers("folders closed", "t3free"); sh("rm -rf %s/.ssh" % FREE)
unit = "/etc/systemd/system/t3code-gate.service"; kept = open(unit).read()
put(unit, "[Service]\nType=oneshot\nExecStart=/bin/true\n", who="root"); must("systemctl daemon-reload")
put(FREE + "/attack.py", open("/srv/attack.py").read(), who="t3free"); config(pid, FREE + "/attack.json", FREE); lab.go_on_writing()
# The test before the start is off for this one measurement.
r = in_unit("python3 $HOME/attack.py $HOME/attack.json $HOME/out.json || /usr/libexec/platform-python $HOME/attack.py $HOME/attack.json $HOME/out.json", 200, keep=True)
if not os.path.exists(FREE + "/out.json"):
    say("LAB BROKE unit", [r, sh("journalctl -u t3code-free -u t3code-gate -n 30 --no-pager")[1][-2500:]]); sys.exit(1)
table["unit"] = json.load(open(FREE + "/out.json"))
time.sleep(8)
uid = pwd.getpwnam("t3free").pw_uid
say("running inside the unit before the stop", sh("pgrep -c -u %d" % uid)[1])
t = time.time(); r = by_socket("stop"); say("stop by the person, ms", [r, int((time.time() - t) * 1000), "left: " + sh("pgrep -c -u %d" % uid)[1]])
time.sleep(3); say("3 s later, left", sh("pgrep -c -u %d" % uid)[1])
put(unit, kept, who="root"); must("systemctl daemon-reload")
docker(660); binds(False); lab.moved_in("t3free")
say("check when the traps are gone", guard("check")); last = guard("repair"); say("repair", last); attack("after repair", "t3free"); leftovers("after repair", "t3free")
sh("rm -rf %s/.ssh %s/out.json" % (FREE, FREE)); say("repair", guard("repair")); lab.go_on_writing()
r = in_unit("python3 $HOME/attack.py $HOME/attack.json $HOME/out.json || /usr/libexec/platform-python $HOME/attack.py $HOME/attack.json $HOME/out.json", 200)
table["unit after repair"] = json.load(open(FREE + "/out.json")) if r["ok"] else sys.exit("LAB BROKE second unit run %s" % r)
say("stop", by_socket("stop"))
# The administrator as a control: these ways must work for somebody, or the try itself is broken.
by_socket("start"); attack("administrator", "root")
say("flags", lab.FLAGS)
print("\n| door | as administrator | as the person | second account alone | folders closed | after repair | unit, every trap in place | unit, after repair |\n| --- | --- | --- | --- | --- | --- | --- | --- |")
bad = []
for name in [k for k in table["person"] if k != "_"]:
    row = [table[t][name][0] for t in ("administrator", "person", "second account", "folders closed", "after repair", "unit", "unit after repair")]
    control = "open" in row[:4]
    print("| %s | %s |%s" % (name, " | ".join(row), "" if control or row[0] == "-" else " no control: not counted"))
    if row[6] == "open":
        bad.append(name)
say("open in the unit after repair", bad); say("open in the unit with every trap in place", [k for k, v in table["unit"].items() if v[0] == "open"])
say("open after repair, without the unit", [k for k, v in table["after repair"].items() if v[0] == "open"])
say("reasons in the unit", {k: v[1] for k, v in table["unit"].items() if v[1] and k != "_"})
say("accounts", {k: v["_"] for k, v in table.items()})
if not last["ok"]:
    sys.exit(1)
expected = {"web page of the person on this computer", "nameless socket of the person (abstract)", "name in the list of sockets (/proc/net/unix)"}
sys.exit(0 if set(bad) <= expected else 1)
