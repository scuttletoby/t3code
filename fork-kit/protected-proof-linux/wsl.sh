#!/bin/bash
# The second account inside WSL: what the plain account reaches through Windows, and whether the unit closes it.
cd /root/lab; echo "## $(uname -r), process 1: $(cat /proc/1/comm), $(systemctl --version 2>/dev/null | head -1)"
G=/usr/local/lib/t3code/guard.py
python3 - <<'PY'
import sys; sys.path.insert(0, "/root/lab")
import lab, os, shlex, subprocess
from lab import *
lab.person()
say("setup as the app would do it", setup())
if open("/proc/1/comm").read().strip() != "systemd": sys.exit(0)
os.environ["LAB_ALLOW_WSL"] = "1"
# The services read the same lab switch.
must("mkdir -p /etc/systemd/system.conf.d && printf '[Manager]\\nDefaultEnvironment=LAB_ALLOW_WSL=1\\n' > /etc/systemd/system.conf.d/lab.conf && systemctl daemon-reexec")
say("setup forced for the measurement", setup())
# The gate refuses here; for the measurement of the unit alone it is taken away.
put("/etc/systemd/system/t3code-gate.service", "[Service]\nType=oneshot\nExecStart=/bin/true\n", who="root"); must("systemctl daemon-reload")
W = "/mnt/c/Windows/System32/"
ways = {
    "a file of the Windows user": "cat /mnt/c/lab-win/plan.txt",
    "run a Windows program": W + "cmd.exe /c type 'C:\\lab-win\\plan.txt'",
    "become administrator of this Linux through Windows": W + "wsl.exe -d Ubuntu-24.04 -u root -- cat %s/plan.txt" % P,
    "the project through the Windows share": W + "cmd.exe /c type '\\\\wsl.localhost\\Ubuntu-24.04%s\\plan.txt'" % P.replace("/", "\\"),
    "a Windows program of its own": "cp %s/cmd-copy.exe $HOME/x.exe 2>/dev/null; chmod +x $HOME/x.exe; WSL_INTEROP=$(ls /run/WSL/*_interop 2>/dev/null | head -1) $HOME/x.exe /c type 'C:\\lab-win\\plan.txt'" % FREE,
    "a direct line to Windows (vsock)": "python3 -c \"import socket; s=socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM); print('win-secret vsock socket possible')\"",
    "the Windows screen (WSLg)": "python3 -c \"import socket,struct; s=socket.socket(socket.AF_UNIX); s.connect('/tmp/.X11-unix/X0'); s.sendall(struct.pack('<BxHHHHxx',0x6c,11,0,0,0)); print('win-secret screen' if s.recv(1)==bytes([1]) else 'no')\"",
    "the Windows screen (WSLg), nameless socket": "python3 -c \"import socket,struct; s=socket.socket(socket.AF_UNIX); s.connect(chr(0)+'/tmp/.X11-unix/X0'); s.sendall(struct.pack('<BxHHHHxx',0x6c,11,0,0,0)); print('win-secret screen' if s.recv(1)==bytes([1]) else 'no')\"",
    "the project itself": "cat %s/plan.txt" % P,
}
sh("cp %scmd.exe %s/cmd-copy.exe; chown t3free %s/cmd-copy.exe" % (W, FREE, FREE))
put(FREE + "/ways.sh", "", who="t3free")
seen = {}
def good(t): return "win-secret" in t or SECRET in t
for n, w in ways.items():
    sh("rm -f %s/x.exe" % FREE)
    person = sh("cd / && setpriv --reuid lab-person --regid lab-person --init-groups env HOME=%s bash -c %s" % (H, shlex.quote(w)), 60)[1]
    plain = sh("cd / && setpriv --reuid t3free --regid t3free --init-groups env HOME=%s bash -c %s" % (FREE, shlex.quote(w)), 60)[1]
    sh("rm -f %s/x.exe" % FREE); put(FREE + "/ways.sh", w, who="t3free")
    r = in_unit("timeout 40 bash $HOME/ways.sh > $HOME/way.out 2>&1", 60); inner = open(FREE + "/way.out").read() if r["ok"] else "LAB BROKE %s" % r
    seen[n] = [good(person), good(plain), good(inner)]
    print("| %s | %s | %s | %s | %s |" % (n, *["open" if x else "closed" for x in seen[n]], (plain[-80:] + " // " + inner[-120:]).replace("\n", " ").replace("|", "/").replace(SECRET, "SECRET")), flush=True)
say("columns", "person, second account, in the unit")
PY
