"""Group memberships that make an account as strong as the administrator: each one used for real, then the same inside the unit."""
import json, os, sys, time
import lab
from lab import ACCOUNT, FREE, P, by_socket, good, in_unit, must, program, put, say, setup, sh, why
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
    must("usermod -aG %s t3-free-time" % g)
    opens = (lambda t: "root:" in t) if g == "shadow" else (lambda t: lab.SECRET in t)
    run = "setpriv --reuid t3-free-time --regid t3-free-time --init-groups env HOME=%s bash -c %s"
    import shlex
    text = sh(run % (FREE, shlex.quote("cd; " + way)), 120)[1]; out_ = opens(text)
    sh("lxc delete -f c; virsh pool-destroy lab; rm -f %s/v" % FREE)
    sh("systemctl stop t3code-watch"); c, s = program("look"), by_socket("allow")
    put(gate, "[Service]\nType=oneshot\nExecStart=/bin/true\n", who="root"); must("systemctl daemon-reload")
    put(FREE + "/way.sh", way, who=ACCOUNT); r = in_unit("(cd; bash $HOME/way.sh) > $HOME/way.out 2>&1", 90, tested=False)
    inner = open(FREE + "/way.out").read() if os.path.exists(FREE + "/way.out") else "LAB BROKE %s" % r
    put(gate, kept, who="root"); must("systemctl daemon-reload"); by_socket("stop")
    fixed = program("repair"); text2 = sh(run % (FREE, shlex.quote("cd; " + way)), 120)[1]
    sh("lxc delete -f c; virsh pool-destroy lab; rm -f %s/v" % FREE)
    print("| %s | %s | %s | %s | %s | %s |" % (g, "yes" if code == 0 else "NO " + out[-80:], "open" if out_ else "closed: " + text[-90:].replace("\n", " "), "refused: " + why(c)[:80] if not good(c) and not good(s) else "**STARTS**", "open" if opens(inner) else "closed: " + inner[-60:].replace("\n", " ").replace("|", "/"), "closed" if good(fixed) and not opens(text2) else "**OPEN** %s" % fixed), flush=True)
    # The unit shows /etc, so this one group is closed by the test before the start alone.
    if good(c) or good(s) or (opens(inner) and g != "shadow") or not good(fixed) or opens(text2):
        bad.append(g)
say("not as wanted", bad); sys.exit(1 if bad else 0)
