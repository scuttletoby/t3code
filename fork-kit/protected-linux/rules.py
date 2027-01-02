"""Is each rule really what holds? One rule at a time is taken out of the program, and the part that guards it has to go red.
usage: rules.py GROUP      The good program is never changed: each part runs with a copy."""
import os, re, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); GOOD = open(HERE + "/program.raw.py").read()
# group: [(rule, [(old, new)...], part, the line that has to say NO)]
RULES = {
    "files": [
        ("no link is followed on the way", [("LOOK = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC", "LOOK = os.O_PATH | os.O_CLOEXEC"), ("FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC", "FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC"), ("    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)", "    return True")], "race", "the program is never fooled"),
        ("a file of Free time is replaced by a copy, not only given away", [("                if private_copy(folder, name, fd, s, person):\n                    done.append(path)", "                own(fd, person); done.append(path)")], "watch", "what the person writes there afterwards"),
        ("a second name is closed", [('return "second" if stat.S_ISREG(s.st_mode) and s.st_nlink > 1 else None', "return None")], "watch", "a second name of the person's own file is closed"),
        ("the watcher follows folders that arrive later", [("            if stat.S_ISDIR(s.st_mode):\n                round_of(path + \"/\" + name)", "            pass")], "watch", "10,000 second names at once"),
    ],
    "localhost": [
        ("connections to this computer are refused", [('  iif lo meta mark 0x74336672 ct state new reject comment "T3 Code: Free time and localhost"\n', "")], "wall", "with the rule"),
        ("only its own table is touched", [('return """table {0}\ndelete table {0}\n', 'return """flush ruleset\n')], "wall", "undo takes only its own table away"),
        ("its own web server is allowed", [('mine = \'  meta mark', "mine = '  # meta mark")], "wall", "with the rule"),
        ("somebody else's change of the firewall is heard", [("fire.bind((0, 1 << 6))", "fire.bind((0, 0))")], "wall", "somebody empties the whole firewall"),
    ],
    "refusals": [
        ("a link in the path", [('                if stat.S_ISLNK(os.fstat(fd).st_mode):\n                    raise OSError(errno.ELOOP, "a link", at)\n', ""), ("LOOK = os.O_PATH | os.O_NOFOLLOW", "LOOK = os.O_PATH")], "refuse", "a link"),
        ("a drive that is a file", [('os.path.exists("/sys/dev/block/%s/loop" % row["dev"])', "False")], "refuse", "ext4 in a file"),
        ("a drive type that is not on the list", [('if row["fs"] not in DRIVES:', "if False:")], "refuse", "a drive in memory"),
        ("a network drive", [('if row["fs"] in NETWORK:', "if False:"), ('if row["fs"] not in DRIVES:', "if False:")], "refuse", "a network drive (NFS)"),
        ("mounts in the folder", [('if inside(other["at"], path):', "if False:")], "refuse", "another drive is mounted inside"),
        ("mounts of the folder", [('inside(other["root"], here):', "False:")], "refuse", "a part is also shown elsewhere"),
        ("a system nobody tested", [('if about.get("ID") not in PROVEN:\n        raise', 'if about.get("ID") not in PROVEN:\n        return\n        raise')], "refuse", "a system nobody tested"),
        ("a version nobody tested", [("if versions and not any(", "if False and not any(")], "refuse", "a newer version of a tested system"),
    ],
    "check": [
        ("the account is in no other group", [("    if names or grp", "    if False or grp")], "life states", "the account is put into group disk"),
        ("additions to the unit are seen", [('    if [p for p in got.get("DropInPaths"', '    if False and [p for p in got.get("DropInPaths"'), ("        if got.get(k, \"\") != v:", "        if False:"), ("    if extra:", "    if False:")], "life states", "something is added to the unit (drop-in)"),
        ("the running programs are looked at", [("    processes = running(record[\"uid\"])\n", "    return\n")], "life states", "a program of the account outside the unit"),
        ("the folder is the same one", [('        if number != f["number"]:', "        if False:")], "life states", "the folder is swapped for another"),
        ("the account really tries", [("    real_try(record); assert_running(record)", "    assert_running(record)")], "life states", "Docker listens on its network port"),
        ("every old right is kept", [("            self.all[key] = {\"path\": path, \"mode\": stat.S_IMODE(s.st_mode)", "            self.all[key] = {\"path\": path, \"mode\": 0o700")], "life way", "undo gives back exactly the old state"),
    ],
    "order": [
        ("'protected' is written last", [('"checkVersion": CHECK_VERSION, "state": "setting up"', '"checkVersion": CHECK_VERSION, "state": "protected"')], "life cuts", "setup cut off at 'units'"),
        ("stopped stays stopped", [("        if os.path.exists(STOPPED):\n            raise", "        if False:\n            raise")], "life way", "stopped stays stopped until it is allowed"),
        ("the test comes before the start", [("Requires={gate}\n", ""), ('    if GATE not in got.get("Requires", "").split():', "    if False:")], "life cuts", "setup cut off at 'units'"),
        ("the unit has a root folder of its own", [("RootDirectory={root}\n", ""), ('"RootDirectory": ROOT, ', "")], "doors", "nothing but what is told is open in the unit"),
    ],
}
bad = []; print("| rule taken out | part | went red at the right line |\n| --- | --- | --- |", flush=True)
for rule, changes, part, line in RULES[sys.argv[1]]:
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
        red = [l for l in out.split("\n") if "**NO**" in l]; ok = any(l.startswith("| " + line) for l in red)
        print("| %s | %s | %s |" % (rule, part, "yes: " + next(l for l in red if l.startswith("| " + line))[:260].replace("|", "/") if ok else "**NO** " + " // ".join(l[:160] for l in red)[:700] + (out[-900:] if not red else "")), flush=True)
        if not ok:
            bad.append(rule)
        # Back to a clean computer, with the good program.
        open(HERE + "/program.raw.py", "w").write(GOOD)
        subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import lab; lab.install(); lab.setup(); print(lab.undo())" % HERE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run("rm -rf /etc/t3code; for m in /srv/bind-all /srv/bind-part /srv/btrfs /srv/vfat /srv/exfat /srv/d /srv/mem /srv/shown; do umount $m; done; pkill -f /srv/person.py; pkill -f /srv/other.py; userdel -f t3-free-time; systemctl daemon-reload; sysctl -q fs.inotify.max_user_watches=65536; userdel -rf lab-person; rm -rf /srv/games /srv/open /srv/victim /srv/games-other /srv/elsewhere", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print("## not as wanted: %s" % bad); sys.exit(1 if bad else 0)
