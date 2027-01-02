// What outlives an ordinary stop, and does the helper's own stop end everything.
import * as fs from "node:fs";
import * as os from "node:os";
import { acct, bash, FREE, free, must, root, say, sh, table, wait } from "./lib.mjs";
const me = os.userInfo().username, d = "/Users/Shared/lab-stop/secret", names = ["child", "detached", "nohup", "hydra", "own-launch-agent", "launchctl-submit", "crontab", "at", "ssh"];
fs.mkdirSync(d, { recursive: true }); fs.writeFileSync(d + "/plan.txt", "MARK-SECRET one\n"); fs.writeFileSync(d + "/more.txt", "MARK-SECRET two\n");
const beat = (n) => { const r = root("stat", "-f", "%m", `/Users/${FREE}/beat/${n}`); return r.status === 0 && Date.now() / 1000 - Number(r.text) < 2.5; };
const alive = () => names.filter(beat).join(", ") || "nothing";
const held = (o) => { fs.writeFileSync("/tmp/held.json", JSON.stringify(o)); bash("sudo cp /tmp/held.json /opt/lab/held.json; sudo chmod 644 /opt/lab/held.json"); };
const holds = () => { const r = root("cat", `/Users/${FREE}/beat/held`); try { const h = JSON.parse(r.text); return Date.now() - h.at < 2000 ? `open file: ${h.openFile}; working folder: ${h.fromItsWorkingFolder}` : "ended"; } catch { return "none"; } };
must(acct("install", me)); say("asked whether it may sign in", bash(`sudo pwpolicy -u ${FREE} -authentication-allowed 2>&1`).text); bash(`sudo pwpolicy -u ${FREE} -enableuser`); say("Remote Login", root("systemsetup", "-getremotelogin").text);
say("cron and at are closed for the account by", bash("sudo cat /private/var/at/cron.deny /private/var/at/at.deny").text.replace(/\n/g, ","));
// Round 1 without these two lines: what an account of a Mac can do by itself.
const deny = (on) => bash(on ? `echo ${FREE} | sudo tee -a /private/var/at/cron.deny /private/var/at/at.deny` : `sudo sed -i '' /^${FREE}$/d /private/var/at/cron.deny /private/var/at/at.deny`); deny(false);
// And with Remote Login open to every account, as "Allow access for: All users" makes it.
say("network sign-in for all", bash("sudo dseditgroup -o delete com.apple.access_ssh; dscl . -read /Groups/com.apple.access_ssh 2>&1 | head -1").text);
bash("sudo launchctl enable system/com.vix.cron; sudo launchctl bootout system/codes.t3.freetime");
held({ file: d + "/plan.txt", dir: d });
const rows = [], one = await free(["/opt/lab/node", "/opt/lab/escape.mjs"], { asynchronous: true, name: "escape" });
for (let i = 0; i < 80 && !(beat("crontab") && beat("child")); i++) await wait(1000);
say("tried", one.read()); rows.push(["running", alive(), holds()]);
// Rights alone do not end what is already open: close the folder by hand, without the stop.
bash(`chmod 700 ${d}; chmod -R +a "user:${FREE} deny read,execute" ${d}`); await wait(1000); rows.push(["folder closed, nothing stopped", alive(), holds()]);
one.end(); await wait(3500); rows.push(["the job ended the ordinary way (bootout)", alive(), holds()]);
bash(`chmod -R -N ${d}; chmod 755 ${d}`);
let t = performance.now(); const s = acct("stop"), took = Math.round(performance.now() - t); say("processes right after the stop", bash(`ps -axo user,pid,command | grep '^${FREE}' || echo none`).text); await wait(3000); rows.push([`helper's stop: ${s.text.split("\n").at(-1)} (${took} ms), 3 s later`, alive(), holds()]);
await wait(64000); rows.push(["66 s later (a full cron minute)", alive(), holds()]);
say("processes of the account", bash(`ps -axo user,pid,command | grep '^${FREE}' || echo none`).text);
t = performance.now(); rows.push(["stop again", acct("stop").text, `${Math.round(performance.now() - t)} ms`]);
// Round 2 as installed: cron and at closed. The stopped account must not come back through the network sign-in either.
must(acct("install", me)); bash("sudo launchctl bootout system/codes.t3.freetime"); root("rm", "-rf", `/Users/${FREE}/beat`);
const two = await free(["/opt/lab/node", "/opt/lab/escape.mjs"], { asynchronous: true, name: "escape2" }); await wait(9000); say("tried again", two.read()); rows.push(["second start, cron and at closed", alive(), holds()]);
rows.push(["helper's stop", acct("stop").text.split("\n").at(-1), ""]); await wait(3000); rows.push(["after it", alive(), holds()]);
const ssh = () => bash(`sudo cp /Users/${FREE}/.ssh/k /tmp/k; sudo chown ${me} /tmp/k; chmod 600 /tmp/k; ssh -i /tmp/k -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes ${FREE}@127.0.0.1 id -un 2>&1 | tail -1`).text;
bash(`sudo pwpolicy -u ${FREE} -enableuser`); say("network sign-in with a key the agent left behind, while stopped, account not disabled", ssh());
root("dscl", ".", "-create", "/Users/" + FREE, "UserShell", "/usr/bin/false"); say("the same with the shell /usr/bin/false", ssh() || "no answer (refused)"); root("dscl", ".", "-create", "/Users/" + FREE, "UserShell", "/bin/zsh");
say("with the account disabled (pwpolicy)", bash(`sudo pwpolicy -u ${FREE} -disableuser 2>&1 | tail -1`).text + " -> " + ssh());
const still = await free(["/usr/bin/id", "-un"]); say("does a system job still start for a disabled account", still.status + " " + still.text); bash(`sudo pwpolicy -u ${FREE} -enableuser`);
say("sign-in service list", bash("dscl . -read /Groups/com.apple.access_ssh GroupMembership NestedGroups 2>&1").text);
say("sign-in with an empty password", sh("dscl", [".", "-authonly", FREE, ""]).text || "ACCEPTED");
table(["moment", "still running", "held open"], rows); process.exit(0);
