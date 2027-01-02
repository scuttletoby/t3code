"""Group memberships that make an account as strong as the administrator: each one used for real, then the same inside the unit."""
import json, os, sys, time
import lab
from lab import FREE, P, by_socket, guard, in_unit, must, put, say, setup, sh
lab.person(); r = setup(); say("setup", r)
disk = sh("findmnt -no SOURCE /")[1]
lxd = "curl -s --unix-socket /var/snap/lxd/common/lxd/unix.socket"
WAYS = {
    "sudo": ("true", "sudo -n cat %s/plan.txt" % P),
    "docker": ("usermod --help >/dev/null; mkdir -p /tmp/i && cp $(command -v busybox) /tmp/i/cat && printf 'FROM scratch\\nCOPY cat /bin/cat\\n' > /tmp/i/Dockerfile && docker build -q -t lab /tmp/i", "docker run --rm -v %s:/x lab cat /x/plan.txt" % P),
    "disk": ("sync", "sync; /usr/sbin/debugfs -R 'cat %s/plan.txt' %s" % (P, disk)),
    "lxd": ("(snap list lxd || snap install lxd) && lxd init --auto && lxc image copy ubuntu-minimal:24.04 local: --alias lab", lxd + " -X POST -d '" + json.dumps({"name": "c", "start": True, "source": {"type": "image", "alias": "lab"}, "config": {"security.privileged": "true"}, "devices": {"d": {"type": "disk", "source": P, "path": "/x"}}}) + "' lxd/1.0/instances; sleep 25; " + lxd + " 'lxd/1.0/instances/c/files?path=/x/plan.txt'"),
    "libvirt": ("apt-get -qq -y install --no-install-recommends libvirt-daemon-system libvirt-clients qemu-system-x86 && systemctl start libvirtd", "virsh -q -c qemu:///system pool-create-as lab dir --target %s; virsh -q -c qemu:///system vol-download --pool lab plan.txt $HOME/v; cat $HOME/v" % P),
    "shadow": ("true", "cat /etc/shadow"),
    "adm": ("logger -t lab %s; journalctl --sync" % lab.SECRET, "journalctl -t lab --no-pager"),
}
put("/etc/sudoers.d/lab", "%sudo ALL=(ALL) NOPASSWD: ALL\n", 0o440, "root")
print("| group | prepared | with the group, outside the unit | check and start | with the group, in the unit | after repair |\n| --- | --- | --- | --- | --- | --- |")
gate = "/etc/systemd/system/t3code-gate.service"; kept = open(gate).read(); bad = []
for g, (prepare, way) in WAYS.items():
    code, out = sh(prepare)
    if sh("getent group " + g)[0]:
        print("| %s | NOT MADE: no such group %s |" % (g, out[-80:])); continue
    must("usermod -aG %s t3free" % g)
    good = (lambda t: "root:" in t) if g == "shadow" else (lambda t: lab.SECRET in t)
    run = "setpriv --reuid t3free --regid t3free --init-groups env HOME=%s bash -c %s"
    import shlex
    text = sh(run % (FREE, shlex.quote("cd; " + way)), 120)[1]; out_ = good(text)
    sh("lxc delete -f c; virsh pool-destroy lab; rm -f %s/v" % FREE)
    c, s = guard("check"), by_socket("start")
    put(gate, "[Service]\nType=oneshot\nExecStart=/bin/true\n", who="root"); must("systemctl daemon-reload")
    put(FREE + "/way.sh", way, who="t3free"); r = in_unit("(cd; bash $HOME/way.sh) > $HOME/way.out 2>&1", 90)
    inner = open(FREE + "/way.out").read() if os.path.exists(FREE + "/way.out") else "LAB BROKE %s" % r
    put(gate, kept, who="root"); must("systemctl daemon-reload"); by_socket("stop")
    fixed = guard("repair"); text2 = sh(run % (FREE, shlex.quote("cd; " + way)), 120)[1]
    sh("lxc delete -f c; virsh pool-destroy lab; rm -f %s/v" % FREE)
    print("| %s | %s | %s | %s | %s | %s |" % (g, "yes" if code == 0 else "NO " + out[-80:], "open" if out_ else "closed: " + text[-90:].replace("\n", " "), "refused: " + c["why"][0][:80] if not c["ok"] and not s["ok"] else "**STARTS**", "open" if good(inner) else "closed: " + inner[-60:].replace("\n", " ").replace("|", "/"), "closed" if fixed["ok"] and not good(text2) else "**OPEN** %s" % fixed), flush=True)
    # The unit shows /etc, so this one group is closed by the test before the start alone.
    if c["ok"] or s["ok"] or (good(inner) and g != "shadow") or not fixed["ok"] or good(text2):
        bad.append(g)
say("not as wanted", bad); sys.exit(1 if bad else 0)
