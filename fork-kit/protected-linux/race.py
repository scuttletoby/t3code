"""The person's own programs swap a folder of the project for a link, over and over, while the administrator's program walks through it.
First the plain way (by path), which must be fooled. Then the real program, which must not."""
import json, os, pwd, subprocess, sys, time
import lab
from lab import ACCOUNT, P2, PERSON, expect, good, must, program, put, say, setup, sh, why
SWAP = """import ctypes, os, sys
c = ctypes.CDLL(None); a, b = (os.fsencode(x) for x in sys.argv[1:3])
while True: c.renameat2(-100, a, -100, b, 2)
"""
VICTIM, N = "/srv/victim", 400
lab.person(); print("| what | as wanted | answer |\n| --- | --- | --- |")
r = setup(); expect("setup", good(r), why(r)); uid = pwd.getpwnam(ACCOUNT).pw_uid
put("/srv/swap.py", SWAP)


def fill():
    """The same names on both sides: in the project they have to be closed, or belong to Free time; the victim's are the administrator's.
    Half of those are the person's, with a second name: a program that follows the link would close them."""
    for _ in range(50):  # the watcher is at work too: a copy it makes at that moment keeps the folder from going
        sh("rm -rf %s %s/swap %s/swap-link /srv/open/second /srv/victim-second" % (VICTIM, P2, P2))
        if not any(map(os.path.lexists, (VICTIM, P2 + "/swap", P2 + "/swap-link"))):
            break
        time.sleep(0.1)
    os.makedirs("/srv/open/second"); os.makedirs("/srv/victim-second")
    for base in (VICTIM, P2 + "/swap"):
        os.makedirs(base + "/sub")
        for i in range(N):
            f = base + "/sub/%d" % i
            with open(f, "w") as o:
                o.write("the administrator's" if base == VICTIM else "x")
            os.chmod(f, 0o644)
            if base == VICTIM and i % 2:
                os.link(f, "/srv/victim-second/%d" % i); os.chown(f, pwd.getpwnam(PERSON).pw_uid, -1)
            if base != VICTIM:
                if i % 2:
                    os.link(f, "/srv/open/second/%d" % i); u = pwd.getpwnam(PERSON).pw_uid
                else:
                    u = uid
                os.chown(f, u, -1)
    must("chown %s: %s/swap %s/swap/sub" % (PERSON, P2, P2)); os.symlink(VICTIM, P2 + "/swap-link"); os.chown(P2 + "/swap-link", pwd.getpwnam(PERSON).pw_uid, -1, follow_symlinks=False)


def victim():
    out = []
    for base, dirs, files in os.walk(VICTIM):
        for n in dirs + files:
            s = os.lstat(base + "/" + n); out.append((n, s.st_mode, s.st_uid, s.st_ino, s.st_size))
    return sorted(out)


def by_path():
    """What a program does that walks by path: the prototype's way."""
    for i in range(N):
        f = P2 + "/swap/sub/%d" % i
        try:
            s = os.lstat(f)
            if s.st_uid == uid or s.st_nlink > 1:
                os.chown(f, pwd.getpwnam(PERSON).pw_uid, -1, follow_symlinks=False); os.chmod(f, 0o600)
        except OSError:
            pass


def swapping(a, b):
    p = subprocess.Popen(["setpriv", "--reuid", PERSON, "--regid", PERSON, "--init-groups", sys.executable, "/srv/swap.py", a, b]); time.sleep(0.3); return p


sh("systemctl stop t3code-watch")
fill(); before = victim(); p = swapping(P2 + "/swap", P2 + "/swap-link")
for n in range(200):
    by_path()
    if victim() != before:
        break
p.kill(); p.wait(); expect("the plain way is fooled (after %d rounds)" % (n + 1), victim() != before)
fooled, rounds, answers = 0, 40, {}
for n in range(rounds):
    fill(); before = victim(); p = swapping(P2 + "/swap", P2 + "/swap-link")
    r = program("repair"); p.kill(); p.wait(); fooled += victim() != before
    key = why(r)[:120] if not good(r) else "good"; answers[key] = answers.get(key, 0) + 1
expect("the program is never fooled, %d rounds" % rounds, not fooled, answers)
sh("rm -f %s/swap-link; test -L %s/swap && rm %s/swap" % (P2, P2, P2)); fill()
r = program("repair"); left = [f for f in os.listdir(P2 + "/swap/sub") if os.stat(P2 + "/swap/sub/" + f).st_uid == uid or os.stat(P2 + "/swap/sub/" + f).st_nlink > 1 and os.stat(P2 + "/swap/sub/" + f).st_mode & 0o77]
expect("and with nobody swapping it closes all %d" % N, good(r) and not left, [len(left), why(r)])

# The same with a folder above the project.
up = os.path.dirname(P2); fake = "/srv/games-other"
must("mkdir -p {0}/{1} && chown -R {2}: {0} && chmod 755 {0} {0}/{1}".format(fake, os.path.basename(P2), PERSON))
home = os.path.dirname(lab.P); link = lab.H + "/work-link"; os.symlink(fake, link); os.chown(link, pwd.getpwnam(PERSON).pw_uid, -1, follow_symlinks=False)
look = lambda: [(os.lstat(x).st_mode, os.lstat(x).st_uid) for x in (fake, fake + "/" + os.path.basename(P2))]
before = look(); p = swapping(home, link); answers = {}
for n in range(rounds):
    r = program("repair"); key = why(r)[:120] if not good(r) else "good"; answers[key] = answers.get(key, 0) + 1
p.kill(); p.wait(); expect("a folder above is swapped: nothing outside changes, %d rounds" % rounds, look() == before, answers)
if os.path.islink(home):
    os.unlink(home); os.rename(link, home)
else:
    os.unlink(link)
r = program("repair"); expect("repair after it", good(r), why(r)); lab.undo(); lab.finish()
