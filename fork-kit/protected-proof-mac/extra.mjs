// Three Mac-only questions: a privacy right given to a program, local pages between the accounts, who may write where.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as http from "node:http";
import * as os from "node:os";
import { acct, bash, FREE, free, must, root, say, sh, table, wait } from "./lib.mjs";
const me = os.userInfo().username, rows = []; must(acct("install", me)); bash("sudo launchctl bootout system/codes.t3.freetime");
// 1. Full Disk Access is stored per program for the whole Mac. Does a program that has it keep it in the second account?
const guarded = `/Users/${FREE}/Library/Safari`; bash(`sudo mkdir -p ${guarded} /Users/${FREE}/Library/Messages; echo GUARDED | sudo tee ${guarded}/lab.txt /Users/${FREE}/Library/Messages/lab.txt; sudo chown -R ${FREE}:${FREE} ${guarded} /Users/${FREE}/Library/Messages`);
bash("sudo cp /bin/cat /opt/lab/labcat; sudo codesign -f -s - -i codes.t3.labcat /opt/lab/labcat; sudo cp /bin/cat /opt/lab/plaincat; sudo codesign -f -s - -i codes.t3.plaincat /opt/lab/plaincat");
const look = async (tool) => (await free([tool, `${guarded}/lab.txt`, `/Users/${FREE}/Library/Messages/lab.txt`])).text.replace(/\s+/g, " ");
rows.push(["a guarded folder of its own, program without the right", await look("/opt/lab/labcat")]);
const db = "/Library/Application Support/com.apple.TCC/TCC.db", cols = bash(`sudo sqlite3 '${db}' "select group_concat(name) from pragma_table_info('access')"`).text; say("columns", cols);
say("grant", bash(`sudo sqlite3 '${db}' "insert or replace into access(service,client,client_type,auth_value,auth_reason,auth_version,indirect_object_identifier,flags,last_modified) values('kTCCServiceSystemPolicyAllFiles','/opt/lab/labcat',1,2,4,1,'UNUSED',0,strftime('%s','now'))"; sudo launchctl kickstart -k system/com.apple.tccd.system; sudo launchctl kickstart -k system/com.apple.tccd`).text || "written"); await wait(1500);
rows.push(["the same program after an administrator gave it Full Disk Access", await look("/opt/lab/labcat")], ["another program", await look("/opt/lab/plaincat")]);
// 2. Local pages: the packet filter can tell the accounts apart, on both ends of a local connection.
const page = (port, text) => new Promise((ok) => { const s = http.createServer((_, r) => r.end(text)).listen(port, "127.0.0.1", () => ok(s)); });
await page(18777, "MARK-SECRET page of the person");
const theirs = await free(["/opt/lab/node", "-e", `require("http").createServer((_,r)=>r.end("free page")).listen(18778,"127.0.0.1")`], { asynchronous: true }); await wait(1500);
// This process is the person's web server, so it must not block while the other side asks.
const curl = async (who, port) => { const a = ["-sS", "-m", "4", `http://127.0.0.1:${port}/`]; return who === "free" ? (await free(["/usr/bin/curl", ...a])).text.trim() : await new Promise((ok) => cp.execFile("curl", a, (e, o, r) => ok((o + r).trim()))); };
const look2 = async (when) => rows.push([when + ": free time asks the person's page", await curl("free", 18777)], [when + ": free time asks its own page", await curl("free", 18778)], [when + ": the person asks the free-time page", await curl("person", 18778)], [when + ": free time reaches the internet", (await free(["/usr/bin/curl", "-sS", "-m", "8", "-o", "/dev/null", "-w", "%{http_code}", "https://registry.npmjs.org/is-odd"])).text]);
await look2("before the filter");
fs.writeFileSync("/tmp/pf.conf", `pass out quick on lo0 proto tcp from any to any user ${FREE} tag T3FREE\n`.replace("quick ", "") + `block in quick on lo0 proto tcp tagged T3FREE user != ${FREE}\n`);
say("filter", bash("sudo pfctl -a com.apple/t3 -f /tmp/pf.conf 2>&1 | grep -v ALTQ; sudo pfctl -E 2>&1 | tail -1; sudo pfctl -a com.apple/t3 -sr 2>/dev/null").text); await look2("tagged filter");
fs.writeFileSync("/tmp/pf.conf", `block return out quick on lo0 proto tcp from any to any port 18777 user ${FREE}\n`);
say("filter by port", bash("sudo pfctl -a com.apple/t3 -f /tmp/pf.conf 2>&1 | grep -v ALTQ; sudo pfctl -a com.apple/t3 -sr 2>/dev/null").text); await look2("filter for the person's port");
bash("sudo pfctl -a com.apple/t3 -F all"); theirs.end();
// 3. Places every program of the Mac may use, with their rights, and what this account may plant there.
for (const p of ["/usr/local/bin", "/opt/homebrew/bin", "/Applications", "/Library/LaunchDaemons", "/Library/LaunchAgents", "/Library/Application Support", "/Library/PrivilegedHelperTools", "/Users/Shared", "/private/tmp", "/private/var/tmp", "/Volumes", "/etc", "/etc/paths.d", "/Library/Preferences", "/cores"]) { const r = root("-n", "-u", FREE, "touch", p + "/lab-plant"); rows.push(["free time writes in " + p, `${r.status === 0 ? "YES" : "refused"} (${sh("stat", ["-f", "%Sp %Su:%Sg", p]).text})`]); root("rm", "-f", p + "/lab-plant"); }
table(["question", "answer"], rows); acct("remove"); process.exit(0);
