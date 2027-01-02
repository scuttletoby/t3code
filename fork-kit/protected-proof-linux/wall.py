"""Can Linux also close the person's local pages for Free time without breaking its own? One firewall rule pair, measured."""
import subprocess, sys
import lab
from lab import FREE, PERSON, by_socket, in_unit, must, put, say, setup, sh
lab.person(); r = setup(); say("setup", r); pid = lab.person_program()
ip = sh("hostname -I")[1].split()[0]
TRY = """import socket, sys, urllib.request, threading, http.server
def t(name, f):
    try: print("| %s | open |" % name if f() else "| %s | closed |" % name)
    except Exception as e: print("| %s | closed (%s) |" % (name, type(getattr(e, "reason", e)).__name__))
get = lambda u: urllib.request.urlopen(u, timeout=5).status == 200
s = http.server.ThreadingHTTPServer(("0.0.0.0", 18099), http.server.SimpleHTTPRequestHandler); threading.Thread(target=s.serve_forever, daemon=True).start()
t("page of the person, 127.0.0.1", lambda: get("http://127.0.0.1:18080/plan.txt"))
t("port of the person over this computer's own address", lambda: socket.create_connection(("IP", 18081), 3))
t("sign-in over ssh to this computer", lambda: socket.create_connection(("127.0.0.1", 22), 3))
t("its own web server", lambda: get("http://127.0.0.1:18099/"))
t("its own web server over this computer's own address", lambda: get("http://IP:18099/"))
t("the internet by name (https)", lambda: get("https://registry.npmjs.org/is-odd"))
""".replace("IP", ip)
put(FREE + "/try.py", TRY, who="t3free"); put("/srv/other.py", "import http.server; http.server.HTTPServer(('0.0.0.0', 18081), http.server.SimpleHTTPRequestHandler).serve_forever()")
subprocess.Popen(["setpriv", "--reuid", PERSON, "--regid", PERSON, "--init-groups", sys.executable, "/srv/other.py"], cwd="/", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); sh("systemctl start ssh")
for title, rules in (("without the rule", None), ("with the rule", """table inet t3lab {
 chain out {
  type filter hook output priority 0; policy accept;
  oif lo meta skuid t3free ct state new ip daddr != { 127.0.0.53, 127.0.0.54 } meta mark set 0x7333
  oif lo meta skuid t3free ct state new ip6 daddr ::/0 meta mark set 0x7333
 }
 chain in {
  type filter hook input priority 0; policy accept;
  meta mark 0x7333 ct state new socket cgroupv2 level 2 "system.slice/t3code-free.service" accept
  meta mark 0x7333 ct state new reject
 }
}""")):
    put(FREE + "/start", "sleep 2; python3 $HOME/try.py > $HOME/try.out 2>&1; echo 0 > $HOME/done; python3 -m http.server 18098 --bind 127.0.0.1", 0o600, "t3free")
    sh("rm -f %s/done" % FREE); r = by_socket("start")
    if rules:
        put("/srv/t3lab.nft", rules, who="root"); say("rule loaded", must("nft -f /srv/t3lab.nft && nft list table inet t3lab"))
    for _ in range(300):
        if lab.os.path.exists(FREE + "/done"): break
        lab.time.sleep(0.1)
    lab.time.sleep(1); print("# %s\n%s" % (title, open(FREE + "/try.out").read()))
    print("| the person opens a page of Free time | %s |" % ("open" if sh("setpriv --reuid %s --regid %s --init-groups curl -fsS -m 5 http://127.0.0.1:18098/ -o /dev/null" % (PERSON, PERSON))[0] == 0 else "closed"))
    by_socket("stop")
