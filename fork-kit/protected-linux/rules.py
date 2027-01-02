"""Is each rule really what holds? One rule at a time is taken out of the program, and the part that guards it has to go red.
usage: rules.py GROUP [SHARE/OF]      The line that guards the rule has to be the first one that says NO: later ones can be its echo."""
import os, re, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); GOOD = open(HERE + "/program.raw.py").read()
# group: [(rule, [(old, new)...], part, the line that has to say NO)]
RULES = {
    "files": [
        ("no link is followed on the way", [("LOOK = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC", "LOOK = os.O_PATH | os.O_CLOEXEC"), ("FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC", "FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC"), ("    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)", "    return True")], "race", "the program is never fooled"),
        ("a file of Free time is replaced by a copy, not only given away", [("                if private_copy(folder, name, fd, s, person):\n                    done.append(path)", "                own(fd, person); done.append(path)")], "watch", "a file of Free time with a second name in its home gets a copy"),
        ("a second name is closed", [('return "second" if stat.S_ISREG(s.st_mode) and s.st_nlink > 1 else None', "return None")], "watch", "a second name of the person's own file is closed"),
        ("the watcher leaves half of root's watches free", [('max_user_watches") or 8192) // 2', 'max_user_watches") or 8192)')], "watch", "too many folders to watch: said"),
        ("the watcher gives back when others need the watches", [("            most = len(known)\n", ""), ("for other in sorted(known)[len(known) // 2:]:", "for other in ():")], "watch", "  it gives back when others already have most"),
        ("the watcher follows folders that arrive later", [("            if stat.S_ISDIR(s.st_mode):\n                round_of(path + \"/\" + name)", "            pass")], "watch", "10,000 second names at once"),
    ],
    "localhost": [
        ("connections to this computer are refused", [('  iif lo meta mark 0x74336672 ct state new reject comment "T3 Code: Free time and localhost"\n', "")], "wall", "with the rule"),
        ("only its own table is touched", [('return """table {0}\ndelete table {0}\n', 'return """flush ruleset\n')], "wall", "the person's own rule from before is still there"),
        ("its own web server is allowed", [('mine = \'  meta mark', "mine = '  # meta mark")], "wall", "with the rule"),
        ("somebody else's change of the firewall is heard", [("fire.bind((0, 1 << 6))", "fire.bind((0, 0))")], "wall", "somebody empties the whole firewall"),
    ],
    "refusals": [
        ("a link in the path", [('                if stat.S_ISLNK(os.fstat(fd).st_mode):\n                    raise OSError(errno.ELOOP, "a link", at)\n', ""), ("LOOK = os.O_PATH | os.O_NOFOLLOW", "LOOK = os.O_PATH")], "refuse", "a link"),
        ("a drive that is a file", [('os.path.exists("/sys/dev/block/%s/loop" % row["dev"])', "False")], "refuse", "vfat in a file"),
        ("a drive type that is not on the list", [('if row["fs"] not in DRIVES:', "if False:")], "refuse", "a drive in memory"),
        ("a network drive", [('if row["fs"] in NETWORK:', "if False:"), ('if row["fs"] not in DRIVES:', 'if row["fs"] not in DRIVES + ("nfs4",):')], "refuse", "a network drive (NFS)"),
        ("mounts in the folder", [('if inside(other["at"], path):', "if False:")], "refuse", "another drive is mounted inside"),
        ("mounts of the folder", [('inside(other["root"], here):', "False:")], "refuse", "a part is also shown elsewhere"),
        ("a system nobody tested", [('if about.get("ID") not in PROVEN:\n        raise', 'if about.get("ID") not in PROVEN:\n        return\n        raise')], "refuse", "a system nobody tested"),
        ("a version nobody tested", [("if versions and not any(", "if False and not any(")], "refuse", "a newer version of a tested system"),
    ],
    "check": [
        ("a number that went to another account is left alone", [("filter(still_ours, free_numbers(record))", "free_numbers(record)")], "life states", "the account that got the old number keeps its programs"),
        ("the account is in no other group", [("    if names or grp", "    if False or grp")], "life states", "the account is put into group sudo or wheel"),
        ("additions to the unit are seen", [('    if [p for p in got.get("DropInPaths"', '    if False and [p for p in got.get("DropInPaths"'), ("        if got.get(k, \"\") != v:", "        if False:"), ("    if extra:", "    if False:")], "life states", "something is added to the unit (drop-in)"),
        ("the running programs are looked at", [("    processes = running(record[\"uid\"])\n", "    return\n")], "life states", "a program of the account outside the unit"),
        ("the folder is the same one", [('        if number != f["number"]:', "        if False:")], "life states", "the folder is swapped for another"),
        ("the account really tries", [("    real_try(record); assert_running(record)", "    assert_running(record)")], "life states", "Docker listens on its network port"),
        ("every old right is kept", [("            self.all[key] = {\"path\": path, \"mode\": stat.S_IMODE(s.st_mode)", "            self.all[key] = {\"path\": path, \"mode\": 0o700")], "life way", "undo gives a renamed file its old rights too"),
    ],
    "order": [
        ("'protected' is written last", [('    make_units(record); step("units")', '    make_units(record); record["state"] = "protected"; save_record(record); step("units")'), ('check(record, "setting up")', "check(record)")], "life cuts", "setup cut off at 'rights'"),
        ("stopped stays stopped", [("        if os.path.exists(STOPPED):\n            raise", "        if False:\n            raise")], "life way", "stopped stays stopped until it is allowed"),
        ("the test comes before the start", [("Requires={gate}\n", ""), ('    if GATE not in got.get("Requires", "").split():', "    if False:")], "life states", "  Free time does not start with it"),
        ("the unit has a root folder of its own", [("RootDirectory={root}\n", ""), ('"RootDirectory": ROOT, "RootDirectoryStartOnly": "yes", ', ""), ("RootDirectoryStartOnly=yes\nExecStartPost=+/usr/bin/nsenter --target 1 --mount -- {look}\n", ""), ("    processes = running(record[\"uid\"])\n", "    return\n")], "doors", "nothing but what is told is open in the unit"),
    ],
}
SCRUB = """kill $(cat /run/lab-thief); kill $(cat /run/lab-2375); systemctl disable --now t3code-watch t3code-test.timer t3code-protect.socket; systemctl stop t3code-free t3code-gate t3code-test; pkill -KILL -u t3-free-time
for n in 1 2; do for m in $(awk '$5 ~ "^/(srv|mnt)/|^/home/lab-person/" {print $5}' /proc/self/mountinfo | sort -r); do umount -l $m; done; done
pkill -KILL -u lab-person; pkill -KILL Xvfb; loginctl disable-linger lab-person; sleep 1; systemctl unmask user@$(id -u t3-free-time); nft delete table inet t3code_free; nft delete table inet persons_own; ufw --force disable
userdel -f t3-free-time; groupdel t3-free-time; userdel -rf lab-person; groupdel lab-person; userdel lab-thief; apparmor_parser -R /etc/apparmor.d/t3code-free
rm -rf /etc/systemd/system/t3code* /etc/systemd/system/*.wants/t3code* /etc/systemd/system/service.d /etc/apparmor.d/t3code-free /etc/t3code /var/lib/t3code-* /run/t3code-* /srv/* /home/lab-person /tmp/Quiet-Otter* /var/tmp/Quiet-Otter* /dev/shm/Quiet-Otter* /etc/sudoers.d/lab /run/lab-*
ls /run/docker.sock.lab && mv /run/docker.sock.lab /run/docker.sock; chmod 660 /run/docker.sock; chmod 755 /srv; sysctl -q fs.inotify.max_user_watches=65536; systemctl daemon-reload; systemctl reset-failed"""
LEFT = "ls -d /etc/t3code /var/lib/t3code-* /etc/systemd/system/t3code* /home/lab-person /srv/* 2>/dev/null; getent passwd t3-free-time lab-person lab-thief; getent group t3-free-time; nft list tables | grep t3code; grep -E ' /(srv|mnt)/' /proc/self/mountinfo"
OS_RELEASE = os.path.realpath("/etc/os-release"); RELEASE = open(OS_RELEASE).read()


def scrub():
    """Back to a clean computer, whatever a broken program left. Not clean: the next rule would go red for the wrong reason."""
    subprocess.run(SCRUB, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); open(OS_RELEASE, "w").write(RELEASE)
    left = subprocess.run(LEFT, shell=True, stdout=subprocess.PIPE).stdout.decode().strip()
    if left:
        raise SystemExit("LAB BROKE: not clean: " + left[:900])


scrub(); bad = []; print("| rule taken out | part | went red at the right line |\n| --- | --- | --- |", flush=True)
share, of = map(int, (sys.argv + ["1/1"])[2].split("/"))
for rule, changes, part, line in RULES[sys.argv[1]][share - 1::of]:
    text = GOOD
    for old, new in changes:
        if text.count(old) != 1:
            print("LAB BROKE: %s: %d times: %s" % (rule, text.count(old), old)); bad.append(rule); break
        text = text.replace(old, new)
    else:
        open(HERE + "/program.raw.py", "w").write(text)
        try:
            p = subprocess.run([sys.executable, "-u"] + [HERE + "/" + part.split()[0] + ".py"] + part.split()[1:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900); out = p.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode("utf-8", "replace")
        red = [l for l in out.split("\n") if "**NO**" in l]; ok = bool(red) and red[0].startswith("| " + line)
        print("| %s | %s | %s |" % (rule, part, "yes: " + red[0][:300].replace("|", "/") if ok else "**NO**, first red: " + " // ".join(l[:260] for l in red)[:900] + (out[-900:] if not red else "")), flush=True)
        if not ok:
            bad.append(rule)
        open(HERE + "/program.raw.py", "w").write(GOOD); scrub()
print("## not as wanted: %s" % bad); sys.exit(1 if bad else 0)
