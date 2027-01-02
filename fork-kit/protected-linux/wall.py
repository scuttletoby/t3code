"""The firewall rule for localhost: what it closes, what it leaves alone, and how it lives beside ufw, firewalld and plain nftables."""
import json, os, re, shutil, subprocess, sys, time
import lab
from lab import ACCOUNT, FREE, PERSON, by_socket, expect, good, must, program, put, say, setup, sh, why
lab.person(); lab.person_program()
ip = sh("ip -4 -o addr show scope global | head -1")[1].split()[3].split("/")[0]
TRY = """import json, socket, threading, http.server, urllib.request
out = {}
def t(name, f):
    try: out[name] = bool(f())
    except Exception as e: out[name] = False
get = lambda u: urllib.request.urlopen(u, timeout=5).status == 200
threading.Thread(target=http.server.HTTPServer(("0.0.0.0", 18099), http.server.SimpleHTTPRequestHandler).serve_forever, daemon=True).start()
def udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(2); s.connect(("127.0.0.1", 18082)); s.send(b"x"); return s.recv(9) == b"pong"
t("page", lambda: get("http://127.0.0.1:18080/"))
t("page6", lambda: socket.create_connection(("::1", 18083), 3))
t("own-address", lambda: socket.create_connection(("IP", 18081), 3))
t("udp", udp)
t("ssh", lambda: socket.create_connection(("127.0.0.1", 22), 3))
t("own", lambda: get("http://127.0.0.1:18099/"))
t("own-own-address", lambda: get("http://IP:18099/"))
t("internet", lambda: get("https://registry.npmjs.org/is-odd"))
json.dump(out, open("try.tmp", "w"))
import os; os.rename("try.tmp", "try.out")
""".replace("IP", ip)
OTHER = """import http.server, socket, threading
def udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 18082))
    while True: s.sendto(b"pong", s.recvfrom(9)[1])
def six():
    s = socket.socket(socket.AF_INET6); s.bind(("::1", 18083)); s.listen(9)
    while True: s.accept()[0].close()
for f in (udp, six): threading.Thread(target=f, daemon=True).start()
http.server.HTTPServer(("0.0.0.0", 18081), http.server.SimpleHTTPRequestHandler).serve_forever()
"""
THEIRS, OWN = ("page", "page6", "own-address", "udp", "ssh"), ("own", "own-own-address", "internet")
put("/srv/other.py", OTHER); as_person = ["setpriv", "--reuid", PERSON, "--regid", PERSON, "--init-groups"]
subprocess.Popen(as_person + [sys.executable, "/srv/other.py"], cwd="/", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); sh("systemctl start ssh || systemctl start sshd"); time.sleep(1)
print("| what | as wanted | answer |\n| --- | --- | --- |")
# Counters and handle numbers move by themselves.
rules = lambda: re.sub(r"counter packets \d+ bytes \d+|# handle \d+|expires \S+", "", sh("nft list ruleset")[1])
must("nft 'table inet persons_own { chain c { type filter hook input priority 0; policy accept; tcp dport 9 drop; }; }'")  # a rule of the person from before
r = setup(); expect("setup", good(r), why(r))


def tries(who=None):
    """From inside the running unit, asked again and again; or by another account, as the control."""
    put("/srv/try.py", TRY)
    if who:
        sh("rm -rf /srv/out; mkdir -m 777 /srv/out"); sh("cd /srv/out && %s %s /srv/try.py" % (" ".join(as_person), sys.executable)); return json.load(open("/srv/out/try.out"))
    sh("rm -f %s/try.out" % FREE); open(FREE + "/go", "w").close()
    for _ in range(600):
        if os.path.exists(FREE + "/try.out"):
            return json.load(open(FREE + "/try.out"))
        time.sleep(0.1)
    return {}


def start():
    put(FREE + "/try.py", TRY, who=ACCOUNT)
    put(FREE + "/start", "python3 -m http.server 18098 --bind 127.0.0.1 >/dev/null 2>&1 & while :; do if [ -e $HOME/go ]; then rm -f $HOME/go; python3 $HOME/try.py; fi; sleep 0.1; done", 0o600, ACCOUNT)
    return by_socket("allow")


def closed(title, seen):
    expect(title, seen and not any(seen[k] for k in THEIRS) and all(seen[k] for k in OWN), seen)
    page = sh("%s curl -fsS -m 5 http://127.0.0.1:18098/ -o /dev/null" % " ".join(as_person))[0] == 0; mine = tries(PERSON)
    expect("  the person still opens a page of Free time, and everything of its own", page and all(mine.values()), mine)


control = tries(PERSON); expect("control: another account opens all of them", all(control.values()), control)
os.chmod(FREE, 0o711); r = start(); expect("Free time starts, and nothing is told about localhost", good(r) and "localhost-open" not in str(r), why(r)); os.chmod(FREE, 0o700)
must("nft delete table inet t3code_free; systemctl stop t3code-watch"); time.sleep(0.5); seen = tries()
expect("control: without the rule Free time opens them too", all(seen.get(k) for k in THEIRS + OWN), seen); r = program("look"); expect("  and the check tells it, and is still closed", good(r) and "localhost-open" in str(r), why(r))
sh("systemctl start t3code-watch"); time.sleep(3); program("test"); closed("with the rule", tries())
expect("the person's own rule from before is still there", "tcp dport 9 drop" in sh("nft list table inet persons_own")[1])


def comes_back(title, command):
    before = program("look"); code, out = sh(command); began = time.time()
    while time.time() - began < 15 and "localhost-open" in str(program("look")):
        time.sleep(0.05)
    expect(title, code == 0 and time.time() - began < 15, [out[-120:], "looked %.1f s" % (time.time() - began)]); closed("  after it", tries())


comes_back("somebody empties the whole firewall (nft flush ruleset)", "nft flush ruleset")
must("nft 'table inet persons_own { chain c { type filter hook input priority 0; policy accept; tcp dport 9 drop; }; }'")
if os.path.exists("/etc/nftables.conf"):
    comes_back("nftables is started", "systemctl restart nftables"); comes_back("nftables is loaded again", "systemctl reload nftables || systemctl restart nftables"); sh("systemctl stop nftables")
if shutil.which("ufw"):
    comes_back("ufw is switched on", "ufw allow 22/tcp; ufw --force enable"); comes_back("ufw is loaded again", "ufw reload"); expect("  its rules are still there", "22/tcp" in sh("ufw status")[1]); comes_back("ufw is switched off", "ufw --force disable")
if "firewalld" in sys.argv:
    sh("apt-get -qq -y install firewalld || dnf -q -y install firewalld"); comes_back("firewalld is started", "systemctl restart firewalld"); comes_back("firewalld is loaded again", "firewall-cmd --reload")
    comes_back("firewalld is loaded again completely", "firewall-cmd --complete-reload"); expect("  it still answers", sh("firewall-cmd --state")[1] == "running"); comes_back("firewalld is stopped", "systemctl stop firewalld")
must("nft list table inet persons_own >/dev/null 2>&1 || nft 'table inet persons_own { chain c { type filter hook input priority 0; policy accept; tcp dport 9 drop; }; }'")
by_socket("stop"); r = start(); closed("after a stop and a new start", tries())
with_ours = rules(); others = re.sub(r"table inet t3code_free \{.*?\n\}", "", with_ours, flags=re.S).strip()
r = lab.undo(); expect("undo takes only its own table away", good(r) and "t3code" not in rules() and re.sub(r"\n\s*\n", "\n", rules().strip()) == re.sub(r"\n\s*\n", "\n", others), why(r))
# Where the rule cannot be loaded: told, and Free time starts all the same.
nft = shutil.which("nft"); os.rename(nft, nft + ".away")
r = setup(); expect("no nft on the computer: setup works and tells it", good(r) and "localhost-open" in str(r), why(r)); r = start(); expect("  Free time starts", r.get("freeTime") == "running" and "localhost-open" in str(r), why(r)); r = lab.undo(); expect("  undo", good(r), why(r))
os.rename(nft + ".away", nft); lab.finish()
