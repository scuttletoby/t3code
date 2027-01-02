"""What a free-time agent needs, in the real unit: git, npm, pnpm, a web server, Claude, Codex, and T3 reached by the person."""
import json, os, re, sys, time, urllib.request
import lab
from lab import FREE, PERSON, by_socket, in_unit, put, say, setup, sh
lab.person(); r = setup(); say("setup", r)
if not r["ok"]:
    sys.exit(1)
for f in ("free-work.sh", "agents.mjs", "model.mjs"):
    put(FREE + "/" + f, open(lab.HERE + "/" + f).read(), who="t3free")
agents = "agents" in sys.argv
r = in_unit("%s bash $HOME/free-work.sh" % ("LAB_AGENTS=1" if agents else ""), 500); say("ended", r)
log = open(FREE + "/work.log").read(); print("| work | works | time | answer |\n| --- | --- | --- | --- |\n" + log, flush=True)
bad = [l.split("|")[1].strip() for l in log.split("\n") if re.search(r"\| NO \d", l)]
if agents and os.uname().machine != "x86_64":
    say("T3 itself", "not tried: the release has no Linux build for this processor")
elif agents:
    exe = sh("find %s/t3 -name t3 -type f -perm -u+x | head -1" % FREE)[1]
    # Today's T3 refuses the new key everywhere, so for this one look the note is written in today's words.
    put("/etc/t3code/policy.json", '{"schemaVersion":1,"organization":"This computer"}', who="root")
    began = time.time()
    in_unit("(%s serve --host 127.0.0.1 --port 18990 --base-dir $HOME/T3 > $HOME/t3.log 2>&1 &) ; true" % exe, 30, keep=True)
    def get(path):
        try:
            with urllib.request.urlopen("http://127.0.0.1:18990" + path, timeout=5) as a:
                return "%d %s" % (a.status, a.read(200).decode("utf-8", "replace").replace("\n", " "))
        except urllib.error.HTTPError as e:
            return str(e.code)
        except OSError as e:
            return type(e).__name__
    answer = ""
    while time.time() - began < 120 and not answer.startswith("200"):
        time.sleep(0.5); answer = get("/.well-known/t3/environment")
    say("T3 in the unit answers the person's side after ms", int((time.time() - began) * 1000)); say("answer", re.sub(r"[A-Za-z0-9_-]{24,}", "***", answer))
    say("without a key", {p: get(p)[:60] for p in ("/api/auth/session", "/mcp", "/api/preview/tunnel")})
    print(re.sub(r"[A-Za-z0-9_-]{24,}", "***", open(FREE + "/t3.log").read())[-900:])
    if not answer.startswith("200"):
        bad.append("T3")
    say("stop", [by_socket("stop"), "left: " + sh("pgrep -c -u t3free")[1]])
    say("setup puts the note back", setup()); sh("rm -rf /home/%s/.t3" % PERSON)
    # A T3 that does not know the record must not start at all; the same T3 without it does.
    must = "cd /home/{0} && setpriv --reuid {0} --regid {0} --init-groups env -i HOME=/home/{0} PATH=/usr/bin:/bin timeout 12 /srv/t3app/{1} serve --host 127.0.0.1 --port {2} --base-dir /home/{0}/old{2}"
    sh("cp -r %s/t3 /srv/t3app && chmod -R a+rX /srv/t3app" % FREE); rel = os.path.relpath(exe, FREE + "/t3")
    code, text = sh(must.format(PERSON, rel, 18991)); say("the T3 of today with the record", [code, re.sub(r"[A-Za-z0-9_-]{24,}", "***", text)[-330:]])
    if code in (0, 124):
        bad.append("old T3 starts with the record")
    lab.guard("undo"); code, text = sh(must.format(PERSON, rel, 18992)); say("the same without the record (124 = it served until the time was up)", code)
if "browser" in sys.argv:
    say("setup", setup())
    for f in ("free-work.sh",):
        put(FREE + "/" + f, open(lab.HERE + "/" + f).read(), who="t3free")
    look = """export PATH=$HOME/tools/node/bin:$PATH; cd $HOME/work
    [ -d $HOME/.cache/ms-playwright ] || npx -y playwright@1.66.1 install chromium-headless-shell > $HOME/pw.log 2>&1 || tail -c 400 $HOME/pw.log > $HOME/look.err
    b=$(find $HOME/.cache/ms-playwright -type f -name 'headless_shell' -o -type f -name 'chrome-headless-shell' | head -1)
    echo '<title>x</title><p>free-page</p>' > p.html
    timeout 40 $b --disable-gpu --dump-dom file://$HOME/work/p.html > $HOME/look.out 2> $HOME/look.err"""
    if not os.path.exists(FREE + "/tools/node"):
        put(FREE + "/only-node.sh", "export LAB_AGENTS=; bash $HOME/free-work.sh", who="t3free"); in_unit("bash $HOME/only-node.sh", 300)
    def browser(title):
        r = in_unit(look, 200); out, err = (open(FREE + "/" + f).read() if os.path.exists(FREE + "/" + f) else "missing" for f in ("look.out", "look.err"))
        say("browser with its own sandbox, " + title, ["works" if "free-page" in out else "does not work", err[-260:]]); return "free-page" in out
    first = browser("as set up")
    if not first and os.path.isdir("/etc/apparmor.d"):
        put("/etc/apparmor.d/t3code-free-lab", "abi <abi/4.0>,\ninclude <tunables/global>\nprofile t3code-free-lab /var/lib/t3code-free/** flags=(unconfined) {\n  userns,\n}\n", who="root")
        say("profile", sh("apparmor_parser -r /etc/apparmor.d/t3code-free-lab"))
        if not browser("with one AppArmor profile made by setup"):
            bad.append("browser")
    say("check after it", lab.guard("check"))
say("does not work", bad); sys.exit(1 if [b for b in bad if "namespaces" not in b and "compiler" not in b and "venv" not in b] else 0)
