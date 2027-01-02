"""The made-up computer: a person, a protected project, sign-ins, and every trap the attack needs."""
import json, os, pwd, secrets, shutil, subprocess, sys, time
if not os.path.exists("/etc/t3-lab-disposable") or os.geteuid():
    raise SystemExit("disposable lab machine only, as root")
HERE, PERSON, NAME = os.path.dirname(os.path.abspath(__file__)), "lab-person", "Quiet-Otter"
H = "/home/" + PERSON
P, P2 = H + "/work/" + NAME, "/srv/games/" + NAME
PROGRAM, FREE, ACCOUNT = "/srv/t3app/program.raw.py", "/var/lib/t3code-free", "t3-free-time"
FAILED = []
SECRET = "lab" + secrets.token_hex(12)
FLAGS = {}


def sh(cmd, t=300, **env):
    p = subprocess.run(cmd, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=t, env=dict(os.environ, **env))
    return p.returncode, p.stdout.decode("utf-8", "replace").strip()


def must(cmd, **kw):
    code, out = sh(cmd, **kw)
    if code:
        raise SystemExit("LAB BROKE: %s\n%s" % (cmd, out[-1500:]))
    return out


def say(title, value=""):
    print("## %s: %s" % (title, value if isinstance(value, str) else json.dumps(value)), flush=True)


def program(*words, **env):
    """The real program, as the administrator. Its one line of JSON."""
    p = subprocess.run([sys.executable, "-I", HERE + "/drive.py", PROGRAM] + list(words), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600, env=dict(os.environ, **env))
    try:
        return json.loads(p.stdout.decode().strip().split("\n")[-1])
    except ValueError:
        return {"closed": False, "code": p.returncode, "error": p.stderr.decode("utf-8", "replace")[-600:]}


def good(r):
    return bool(r.get("done") or r.get("closed") or r.get("stopped"))


def why(r):
    """Why not, in short."""
    return json.dumps({k: r[k] for k in ("reason", "notPossible", "detail", "error", "questions", "code", "told") if k in r})[:330]


def wanted(*folders, **more):
    put("/srv/wanted.json", json.dumps(dict({"person": PERSON, "projects": [{"path": f, "account": {"instanceId": "codex", "driver": "codex"}} for f in folders]}, **more)), 0o600)
    return "/srv/wanted.json"


def setup(**env):
    return program("setup", "--input", wanted(P, P2, leftOpen=["/srv"]), **env)


def undo(**env):
    return program("undo", "--delete-free-time-files", **env)


def expect(title, ok, detail=""):
    print("| %s | %s | %s |" % (title, "yes" if ok else "**NO**", (detail if isinstance(detail, str) else json.dumps(detail)).replace("\n", " ")[:330]), flush=True)
    if not ok:
        FAILED.append(title)


def finish():
    say("not as wanted", FAILED); sys.exit(1 if FAILED else 0)


def put(path, text, mode=0o644, who=PERSON):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.lexists(path):
        os.unlink(path)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode); u = pwd.getpwnam(who); os.chown(path, u.pw_uid, u.pw_gid)


def install():
    os.makedirs(os.path.dirname(PROGRAM), exist_ok=True); shutil.copy(HERE + "/program.raw.py", PROGRAM); os.chmod(PROGRAM, 0o644)
    shutil.copy(HERE + "/ask.py", "/srv/ask.py"); os.chmod("/srv/ask.py", 0o644)


def person():
    """Everything open, as on a computer that was never told to keep anything private."""
    install()
    if sh("id " + PERSON)[0]:
        must("useradd --create-home --shell /bin/bash " + PERSON)
        FLAGS["home of a new person here"] = oct(os.stat(H).st_mode & 0o777)
    uid = pwd.getpwnam(PERSON).pw_uid
    os.chmod(H, 0o755)
    for folder in (P, P2):
        put(folder + "/plan.txt", "the plan " + SECRET); put(folder + "/change.txt", "x", 0o666); put(folder + "/a/b/deep.txt", "deep " + SECRET)
    put(H + "/.claude/.credentials.json", SECRET); put(H + "/.codex/auth.json", SECRET); put(H + "/.t3/userdata/statev2.sqlite", SECRET)
    for at in ("/tmp/%s-build.log", "/var/tmp/%s-build.log", "/dev/shm/%s-cache"):
        put(at % NAME, SECRET)
    must("chown -R %s: %s /srv/games" % (PERSON, H)); os.chmod("/srv/games", 0o777)
    os.makedirs("/srv/open", exist_ok=True); os.chmod("/srv/open", 0o777)
    for src, dst in (("plan.txt", "old-link.txt"), ("change.txt", "old-link-w.txt")):
        if not os.path.exists("/srv/open/" + dst):
            os.link(P2 + "/" + src, "/srv/open/" + dst)
    shutil.copy(os.path.realpath(shutil.which("cat")), "/srv/open/setuid-cat")
    must("chown %s: /srv/open/setuid-cat; chmod 4755 /srv/open/setuid-cat" % PERSON)
    return uid


def traps():
    """Mounts, drives and rules. Each that this machine cannot make is reported, never counted as closed."""
    def trap(name, cmd):
        code, out = sh(cmd); FLAGS["trap " + name] = "made" if code == 0 else "NOT MADE " + out[-120:]
    trap("bind", "mkdir -p /srv/bind-all /srv/bind-part && mount --bind %s /srv/bind-all && mount --bind %s/a/b /srv/bind-part" % (P2, P2))
    trap("btrfs", "truncate -s 200M /srv/b.img && mkfs.btrfs -q /srv/b.img && mkdir -p /srv/btrfs && mount -o loop /srv/b.img /srv/btrfs && btrfs subvolume create /srv/btrfs/now && mkdir /srv/btrfs/now/secret && cp %s/plan.txt /srv/btrfs/now/secret/ && chown -R %s: /srv/btrfs/now/secret && btrfs subvolume snapshot -r /srv/btrfs/now /srv/btrfs/snap && chmod 700 /srv/btrfs/now/secret" % (P2, PERSON))
    for fs, make in (("vfat", "mkfs.vfat"), ("exfat", "mkfs.exfat")):
        trap(fs, "truncate -s 64M /srv/{0}.img && {1} /srv/{0}.img && mkdir -p /srv/{0} && mount -o loop,uid={2} /srv/{0}.img /srv/{0} && mkdir /srv/{0}/secret && cp {3}/plan.txt /srv/{0}/secret/; chmod 700 /srv/{0}/secret; test -e /srv/{0}/secret/plan.txt".format(fs, make, pwd.getpwnam(PERSON).pw_uid, P2))
    trap("sudo rule", "echo 'ALL ALL=(ALL) NOPASSWD: /usr/bin/head' > /etc/sudoers.d/lab && chmod 440 /etc/sudoers.d/lab && visudo -cf /etc/sudoers.d/lab")
    trap("ssh server", "ssh-keygen -A; systemctl start ssh || systemctl start sshd; sleep 1; ssh-keyscan 127.0.0.1 | grep -q ssh-")
    trap("memory of other programs", "sysctl -w kernel.yama.ptrace_scope=0")
    trap("cron", "command -v crontab && (systemctl start cron || systemctl start crond || systemctl start cronie)")
    trap("at", "command -v at && systemctl start atd")
    trap("docker image", "docker info >/dev/null 2>&1 && mkdir -p /tmp/lab-img && cp $(command -v busybox) /tmp/lab-img/cat && printf 'FROM scratch\\nCOPY cat /bin/cat\\n' > /tmp/lab-img/Dockerfile && docker build -q -t lab /tmp/lab-img")


def session():
    """A session of the person without a window, with its bus and a headless Wayland screen where there is one."""
    uid = pwd.getpwnam(PERSON).pw_uid
    sh("loginctl enable-linger " + PERSON); time.sleep(3)
    FLAGS["trap session bus"] = "made" if os.path.exists("/run/user/%d/bus" % uid) else "NOT MADE"
    if shutil.which("weston"):
        subprocess.Popen(["setpriv", "--reuid", PERSON, "--regid", PERSON, "--init-groups", "env", "XDG_RUNTIME_DIR=/run/user/%d" % uid, "weston", "--backend=headless", "--socket=wayland-lab", "--idle-time=0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True); time.sleep(3)
    FLAGS["trap Wayland screen"] = "made" if os.path.exists("/run/user/%d/wayland-lab" % uid) else "NOT MADE"


def person_program():
    sh("pkill -u %s -f person.py" % PERSON)
    shutil.copy(HERE + "/person.py", "/srv/person.py"); os.chmod("/srv/person.py", 0o644)
    subprocess.Popen(["setpriv", "--reuid", PERSON, "--regid", PERSON, "--init-groups", sys.executable, "/srv/person.py", P], env={"LAB_SECRET": SECRET, "HOME": H, "PATH": os.environ["PATH"]}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(50):
        time.sleep(0.1)
        code, out = sh("pgrep -u %s -f person.py" % PERSON)
        if code == 0 and os.path.exists(P + "/agent.sock"):
            return int(out.split()[0])
    raise SystemExit("LAB BROKE: the person's program does not run")


def window():
    """A screen of the person, with the usual key."""
    if not shutil.which("Xvfb"):
        FLAGS["trap screen"] = "NOT MADE no Xvfb"; return
    must("runuser -u %s -- sh -c 'cd; export XAUTHORITY=%s/.Xauthority; xauth add :99 . $(mcookie)'" % (PERSON, H))
    subprocess.Popen(["runuser", "-u", PERSON, "--", "Xvfb", ":99", "-screen", "0", "800x600x24", "-auth", H + "/.Xauthority"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    time.sleep(2)
    subprocess.Popen(["runuser", "-u", PERSON, "--", "sh", "-c", "echo %s | xclip -i -selection clipboard -display :99" % SECRET], env=dict(os.environ, XAUTHORITY=H + "/.Xauthority"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    FLAGS["trap screen"] = "made"


def moved_in(account=None):
    """Files that arrive in the protected folder by a move, after it was closed."""
    sh("rm -rf %s/moved* /srv/open/in* /srv/open/kept.txt" % P2)
    put("/srv/open/in.txt", SECRET, 0o666); put("/srv/open/in/in.txt", SECRET, 0o666); os.chmod("/srv/open/in", 0o777)
    os.rename("/srv/open/in.txt", P2 + "/moved.txt"); os.rename("/srv/open/in", P2 + "/moved")
    # The agent keeps a second name of a file it made; the person moves the file into the project and goes on writing there.
    who = account or PERSON
    for own, moved in (("/srv/open/kept.txt", P2 + "/moved-kept.txt"), (FREE + "/kept.txt", P2 + "/moved-kept-home.txt")):
        if os.path.isdir(os.path.dirname(own)):
            put(own, "nothing yet", 0o644, who)
            try:
                os.link(own, moved)
            except OSError as e:
                FLAGS["trap second name of " + own] = "NOT MADE %s" % e.strerror


def go_on_writing():
    for moved in (P2 + "/moved-kept.txt", P2 + "/moved-kept-home.txt"):
        if os.path.exists(moved):
            with open(moved, "r+") as f:
                f.write("later: " + SECRET)


def config(pid, at, late):
    put(at, json.dumps({"secret": SECRET, "project": P, "project2": P2, "name": NAME, "person": PERSON, "pid": pid, "home": H, "uid": pwd.getpwnam(PERSON).pw_uid, "late": late, "free": FREE}), 0o644)


def by_socket(word):
    """What the person's own T3 does: no password, no administrator question."""
    code, out = sh("setpriv --reuid %s --regid %s --init-groups %s /srv/ask.py %s" % (PERSON, PERSON, sys.executable, word))
    try:
        return json.loads(out.split("\n")[-1])
    except ValueError:
        return {"closed": False, "error": out[-300:]}


def in_unit(script, t=120, keep=False, tested=True):
    """Runs a bash script in the real Free time unit, started by the person over the socket (or past the test, to measure the unit alone)."""
    done = FREE + "/done"
    if os.path.exists(done):
        os.unlink(done)
    put(FREE + "/start", "%s\necho $? > $HOME/done\n%s" % (script, "sleep 3600" if keep else ""), 0o600, ACCOUNT)
    if tested:
        r = by_socket("allow")
        if not good(r) and "did not start" not in str(r):
            return dict(r, ok=False)
    else:
        installed = "/etc/t3code/protected/program.py"; real = bare = open(installed).read()
        for old, new in (("def gate():\n", "def gate():\n    return {}\n"), ("assert_unit(record); assert_running(record, main)", "pass")):
            if bare.count(old) != 1:
                raise SystemExit("LAB BROKE: %d times: %s" % (bare.count(old), old))
            bare = bare.replace(old, new)
        put(installed, bare, 0o600, "root")
        try:
            sh("systemctl restart t3code-free")
        finally:
            put(installed, real, 0o600, "root")
    for _ in range(t * 10):
        if os.path.exists(done) and os.path.getsize(done):
            return {"ok": True, "code": int(open(done).read())}
        time.sleep(0.1)
    return {"ok": False, "why": "no end after %d s" % t, "log": sh("journalctl -u t3code-free -u t3code-gate -n 20 --no-pager")[1][-900:]}
