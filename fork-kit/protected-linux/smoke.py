"""The ordinary way once, in about a minute, with the journal when something is not as wanted. For looking at a new system first."""
import os, sys, time
import lab
from lab import ACCOUNT, FREE, by_socket, expect, good, program, put, setup, sh, why
lab.person(); print("| what | as wanted | answer |\n| --- | --- | --- |")
r = setup(); expect("setup", good(r), why(r))
put(FREE + "/start", "sleep 600", 0o600, ACCOUNT); r = by_socket("allow"); expect("Free time starts", r.get("freeTime") == "running", why(r) + " " + str(r)[:200])
pid = sh("systemctl show t3code-free -p MainPID --value")[1]
r = by_socket("check"); expect("check while it runs", good(r), why(r)); r = by_socket("stop"); expect("stop", good(r), why(r)); r = program("repair"); expect("repair", good(r), why(r))
if lab.FAILED:
    print(sh("journalctl -u 't3code*' --no-pager -o short-monotonic | tail -60")[1])
    print(sh("systemd-run --wait --pipe -q -p User=%s -p PrivateIPC=yes -p PrivateTmp=yes -p NoNewPrivileges=yes -p CapabilityBoundingSet= sh -c 'cat /proc/self/status /proc/self/cgroup /proc/self/mountinfo; ls -l /proc/self/ns'" % ACCOUNT)[1][:6000])
r = lab.undo(); expect("undo", good(r), why(r)); lab.finish()
