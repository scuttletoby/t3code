"""Folders, drives and computers that must be refused: with a plain reason, and nothing changed. `refuse.py KEY TEXT` for a whole computer."""
import json, os, sys
import lab
from lab import H, P, P2, PERSON, expect, must, program, put, sh, wanted, why
lab.person(); print("| what | as wanted | answer |\n| --- | --- | --- |")
traces = lambda: sh("ls -d /etc/t3code /var/lib/t3code-* /etc/systemd/system/t3code*; id t3-free-time; cat /etc/passwd /etc/group | cksum; stat -c '%%a %%n' %s %s %s" % (H, P, P2))[1]
before = traces()


def refused(title, folder, *texts):
    r = program("setup", "--input", wanted(folder)); said = json.dumps(r, ensure_ascii=False)
    expect(title, not r.get("done") and "error" not in r and all(t in said for t in texts) and traces() == before, why(r))


if len(sys.argv) > 1:
    refused("this computer", P, *sys.argv[1:]); lab.finish()
refused("a whole home", H, "home folder"); refused("the folder of all homes", "/home", "home folder"); refused("the whole computer", "/", "home folder")
refused("not there", P + "-no", "folder-missing"); refused("a file", P + "/plan.txt", "not a folder"); refused("not a full path", "work", "full path"); refused("dots in the path", P + "/../x", "full path")
os.symlink(P, H + "/short"); refused("a link", H + "/short", "goes through a link", P); os.symlink(H + "/work", H + "/w"); refused("a link in the middle", H + "/w/Quiet-Otter", "goes through a link"); must("rm %s/short %s/w" % (H, H))
must("mkdir -p /srv/others/p; chown %s: /srv/others/p; chown nobody /srv/others" % PERSON); refused("a folder above belongs to somebody else", "/srv/others/p", "somebody else")
must("chown root /srv/others; chmod 777 /srv/others"); refused("everybody may rename things above", "/srv/others/p", "swap the project"); must("chmod 755 /srv/others; chown root /srv/others/p"); refused("it belongs to the administrator", "/srv/others/p", "does not belong to")
must("mkdir -p %s/inner && mount -t tmpfs none %s/inner" % (P, P)); refused("another drive is mounted inside", P, "mounted inside"); must("umount %s/inner; rmdir %s/inner" % (P, P))
must("mkdir -p /srv/shown && mount --bind %s/a /srv/shown" % P); refused("a part is also shown elsewhere", P, "also shown at /srv/shown"); must("umount /srv/shown")
must("mkdir -p /srv/mem && mount -t tmpfs none /srv/mem && mkdir /srv/mem/p && chown %s: /srv/mem/p" % PERSON); refused("a drive in memory (tmpfs)", "/srv/mem/p", "drive-cannot-hold", "tmpfs"); must("umount /srv/mem")
uid = sh("id -u " + PERSON)[1]
for fs, make in (("vfat", "mkfs.vfat"), ("exfat", "mkfs.exfat"), ("ext4", "mkfs.ext4 -q -F")):
    code, out = sh("truncate -s 80M /srv/d.img && {1} /srv/d.img && mkdir -p /srv/d && mount -o loop{2} /srv/d.img /srv/d && mkdir /srv/d/p && (chown {3}: /srv/d/p || true)".format(fs, make, ",uid=" + uid if fs != "ext4" else "", PERSON))
    if code == 0:
        refused("%s in a file" % fs, "/srv/d/p", "itself a file")
    else:
        lab.say("could not make " + fs, out[-100:])
    sh("umount /srv/d; rm -f /srv/d.img")
must("command -v exportfs || apt-get -qq -y install nfs-kernel-server"); before = traces()  # the package makes accounts of its own
code, out = sh("mkdir -p /srv/nfs/p /srv/nfs-seen && chown {0}: /srv/nfs/p && echo '/srv/nfs 127.0.0.1(rw,no_root_squash,insecure)' > /etc/exports && systemctl restart nfs-server && exportfs -ra && mount -t nfs 127.0.0.1:/srv/nfs /srv/nfs-seen".format(PERSON))
if code == 0:
    refused("a network drive (NFS)", "/srv/nfs-seen/p", "folder-not-local", "network drive"); sh("umount /srv/nfs-seen; systemctl stop nfs-server")
else:
    lab.say("could not make NFS", out[-100:])
r = program("setup", "--input", wanted(P, person="root")); expect("the person is the administrator", "built-in-administrator" in str(r) and traces() == before, why(r))
r = program("setup", "--input", wanted(P, person="nobody-there")); expect("no such person", "no account" in str(r) and traces() == before, why(r))
for text in ("", "[]", "{}", '{"projects":[{}]}', '{"projects":[{"path":5,"account":{}}]}', '{"projects":5}', '{"projects":["x"]}', '{"projects":[{"path":"/x","account":"codex"}]}', '{"projects":[{"path":"/x","account":{"instanceId":"codex","driver":"codex"},"linkedFolders":"/y"}]}', "x"):
    put("/srv/wanted.json", text, 0o600); r = program("setup", "--input", "/srv/wanted.json", "--person", PERSON); expect("input %r" % text, not r.get("done") and "error" not in r and traces() == before, why(r))
release = open("/etc/os-release").read(); real = os.path.realpath("/etc/os-release")
for title, text, key in (("a system nobody tested", 'ID=mintlike\nPRETTY_NAME="Mintlike 1"\n', "system-not-proven"), ("a newer version of a tested system", 'ID=ubuntu\nVERSION_ID="99.04"\nPRETTY_NAME="Ubuntu 99.04"\n', "version-not-proven"), ("no name at all", "", "system-not-proven")):
    open(real, "w").write(text); refused(title, P, key)
open(real, "w").write(release)
r = lab.setup(); expect("and the good one is accepted", r.get("done") is True, why(r))
open(real, "w").write(release.replace("VERSION_ID=", "VERSION_ID=9")); c = program("look"); g = sh("systemctl start t3code-free")[0]; expect("the system was updated to a version nobody tested: not protected, Free time does not start, the folder stays closed", "version-not-proven" in str(c) and g != 0 and os.stat(P).st_mode & 0o77 == 0, why(c)); open(real, "w").write(release)
r = lab.undo(); expect("undo", lab.good(r), why(r)); lab.finish()
