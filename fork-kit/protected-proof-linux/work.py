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
say("does not work", bad); sys.exit(1 if [b for b in bad if "namespaces" not in b and "compiler" not in b and "venv" not in b] else 0)
