"""How long is a file open that arrives in the project? With the watcher, and without it."""
import json, os, pwd, statistics, sys, time
import lab
from lab import ACCOUNT, FREE, P2, PERSON, by_socket, expect, good, must, program, put, say, setup, sh, why
lab.person(); print("| what | as wanted | answer |\n| --- | --- | --- |")
r = setup(); expect("setup, and it tells nothing about the watcher", good(r) and "watcher-off" not in str(r), why(r))
put(FREE + "/start", "echo $$ > $HOME/pid; sleep 99999", 0o600, ACCOUNT); r = by_socket("allow"); expect("Free time runs", r.get("freeTime") == "running", r)
pid = lambda: sh("systemctl show t3code-free -p MainPID --value")[1]
main = pid()


# Only inside one volume can a file be moved or get a second name; Fedora keeps /var and /srv apart.
GIFTS = FREE if os.stat(FREE).st_dev == os.stat(P2).st_dev else "/srv/gifts"
os.makedirs(GIFTS, exist_ok=True); account = pwd.getpwnam(ACCOUNT); os.chown(GIFTS, account.pw_uid, account.pw_gid)


def until(test, most=20.0):
    began = time.perf_counter()
    while time.perf_counter() - began < most:
        if test():
            return (time.perf_counter() - began) * 1000
        time.sleep(0.0002)
    return None


def arrives(n, move=False, size=10):
    mine, there = GIFTS + "/gift%d" % n, P2 + "/gift%d" % n
    put(mine, "x" * size, 0o644, ACCOUNT); old = os.stat(mine).st_ino
    os.link(mine, there)
    if move:
        os.unlink(mine)
    took = until(lambda: os.stat(there).st_ino != old)
    return took, there, mine


def numbers(title, tries):
    all_ = []
    for took in tries:
        all_.append(took)
        if took is None:
            break
    ok = None not in all_; some = sorted(x for x in all_ if x is not None)
    expect(title, ok, "middle %.1f ms, longest %.1f ms of %d" % (statistics.median(some), some[-1], len(some)) if some else "never closed")


time.sleep(1); numbers("a file of Free time with a second name in its home gets a copy", (arrives(n)[0] for n in range(50)))
numbers("a file of Free time moved in whole", (arrives(100 + n, True)[0] for n in range(20)))
numbers("the same with 50 MB", (arrives(200 + n, False, 50_000_000)[0] for n in range(3)))
took, there, mine = arrives(300)
with open(there, "r+") as f:
    f.write(lab.SECRET)
expect("what the person writes there afterwards does not reach the second name", lab.SECRET not in open(mine).read() and lab.SECRET in open(there).read())
expect("its rights: only the person", oct(os.stat(there).st_mode & 0o777) == "0o600" and os.stat(there).st_uid == pwd.getpwnam(PERSON).pw_uid, oct(os.stat(there).st_mode))
put("/srv/open/w", "x", 0o666); os.link("/srv/open/w", P2 + "/w")
t = until(lambda: os.stat("/srv/open/w").st_mode & 0o077 == 0); expect("a second name of the person's own file is closed", t is not None, "%s ms" % t)
expect("nobody stopped Free time for any of this", pid() == main)
for i in range(3):
    os.makedirs(P2 + "/store%d" % i, exist_ok=True)
t = sh("systemctl show t3code-watch -p CPUUsageNSec --value")[1]; before = int(t) if t.isdigit() else 0; began = time.time()
os.makedirs("/srv/open/store", exist_ok=True)
for i in range(10000):
    put_at = "/srv/open/store/%d" % i; open(put_at, "w").close(); os.link(put_at, P2 + "/store%d/%d" % (i % 3, i))
must("chown -R %s: /srv/open/store" % PERSON); made = time.time() - began
t = until(lambda: not any(os.stat(P2 + "/store%d/%d" % (i % 3, i)).st_mode & 0o077 for i in (0, 5000, 9999)), 60); time.sleep(3)
spent = (int(sh("systemctl show t3code-watch -p CPUUsageNSec --value")[1]) - before) / 1e9 if before else -1
expect("10,000 second names at once, as a package manager makes them (made in %.1f s)" % made, t is not None and pid() == main, "closed %s ms after the last, %.1f s of processor time" % (t and int(t), spent))
t0 = int(sh("systemctl show t3code-watch -p CPUUsageNSec --value")[1]); time.sleep(20); idle = (int(sh("systemctl show t3code-watch -p CPUUsageNSec --value")[1]) - t0) / 1e6
expect("with nothing to do it sleeps", idle < 20, "%.1f ms of processor time in 20 s" % idle)
os.chmod(P2, 0o755); t = until(lambda: os.stat(P2).st_mode & 0o077 == 0, 30); expect("the folder opened by its owner is closed again", t is not None, "%s ms" % (t and int(t)))
back = until(lambda: sh("systemctl is-active t3code-free")[1] == "active" and pid() not in ("0", main), 60); expect("for that Free time was stopped and started again", back is not None, "%s ms" % (back and int(back))); main = pid()
put(GIFTS + "/dir/in.txt", "x", 0o644, ACCOUNT); must("chown -R %s: %s/dir" % (ACCOUNT, GIFTS)); os.rename(GIFTS + "/dir", P2 + "/dir")
t = until(lambda: os.stat(P2 + "/dir").st_uid == pwd.getpwnam(PERSON).pw_uid and os.stat(P2 + "/dir/in.txt").st_uid == pwd.getpwnam(PERSON).pw_uid, 30); expect("a whole folder of Free time moved in becomes the person's", t is not None, "%s ms" % (t and int(t)))
until(lambda: sh("systemctl is-active t3code-free")[1] == "active", 30); r = by_socket("check"); expect("all closed again", good(r), why(r))
sh("systemctl stop t3code-watch"); took, there, mine = arrives(400); r = program("look")
expect("control: without the watcher it stays open, and the check says both", took is None and not good(r), why(r))
r = by_socket("check"); expect("the next test closes it, and tells that nobody watches", good(r) and "watcher-off" in str(r) and os.stat(there).st_ino != os.stat(mine).st_ino, why(r))
program("test"); expect("the regular test starts the watcher again", sh("systemctl is-active t3code-watch")[1] == "active")
most = open("/proc/sys/fs/inotify/max_user_watches").read().strip(); [os.makedirs(P2 + "/crowd/%d" % i) for i in range(600)]; sh("systemctl stop t3code-watch"); others = int(sh("for p in /proc/[0-9]*; do [ $(stat -c %u $p) = 0 ] && cat $p/fdinfo/*; done 2>/dev/null | grep -c '^inotify wd'")[1]); folders = int(sh("find %s %s -type d | wc -l" % (lab.P, P2))[1])
MORE = "import ctypes, tempfile; c = ctypes.CDLL(None); f = c.inotify_init1(0); print(sum(c.inotify_add_watch(f, tempfile.mkdtemp().encode(), 256) >= 0 for _ in range(10)))"
# The first limit would let it watch every folder, were it not for the half.
for limit, title in ((2 * folders - 40, "it takes no more than half"), (others + 60, "it gives back when others already have most")):
    sh("sysctl -q fs.inotify.max_user_watches=%d; systemctl restart t3code-watch; sleep 3" % limit); r = by_socket("check")
    taken = int(sh("cat /proc/$(systemctl show t3code-watch -p MainPID --value)/fdinfo/* | grep -c '^inotify wd'")[1]); free = sh("%s -c '%s'" % (sys.executable, MORE))[1]
    expect("too many folders to watch: said", good(r) and "watcher-off" in str(r), why(r)); expect("  " + title, 0 < taken <= limit // 2 and free == "10", "%d of %d taken, %s of 10 more possible" % (taken, limit, free))
text = lambda: open("/run/t3code-protect/watching").read(); was = text(); os.makedirs(P2 + "/later"); t = until(lambda: text() != was, 10); expect("  a folder that arrives later is counted too", t is not None, [was, text()])
sh("sysctl -q fs.inotify.max_user_watches=" + most)  # with too few nobody can sign in any more
r = lab.undo(); expect("undo", good(r), why(r)); lab.finish()
