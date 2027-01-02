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
// The same right decides who may mount a snapshot, where the option "noowners" hands every file to whoever mounts it.
const os_ = /Name:\s+(com\.apple\.os\.update\S+)/.exec(bash("diskutil apfs listSnapshots /").text)?.[1]; say("the system's own snapshot", os_ ?? bash("diskutil apfs listSnapshots /").text.slice(0, 300));
bash(`for n in labnode plainnode; do sudo cp /opt/lab/node /opt/lab/$n; sudo codesign -f -s - -i codes.t3.$n --entitlements /opt/lab/jit.plist /opt/lab/$n; done; sudo sqlite3 '${db}' "insert or replace into access(service,client,client_type,auth_value,auth_reason,auth_version,indirect_object_identifier,flags,last_modified) values('kTCCServiceSystemPolicyAllFiles','/opt/lab/labnode',1,2,4,1,'UNUSED',0,strftime('%s','now'))"; sudo launchctl kickstart -k system/com.apple.tccd.system`); await wait(1500);
const mount = `const c=require("child_process"),d=process.env.HOME+"/snap"+process.pid;require("fs").mkdirSync(d);const r=c.spawnSync("/sbin/mount_apfs",["-o","rdonly,nobrowse,noowners","-s",${JSON.stringify(os_ ?? "none")},"/",d],{encoding:"utf8"});console.log(r.status===0?"MOUNTED "+c.spawnSync("/sbin/mount",{encoding:"utf8"}).stdout.split("\\n").filter(l=>l.includes("/snap")).join():"refused "+(r.stderr+r.stdout).trim());c.spawnSync("/sbin/umount",[d])`;
for (const [n, t] of [["plainnode", "without the right"], ["labnode", "with Full Disk Access"]]) rows.push(["the second account mounts a snapshot without owners, program " + t, (await free(["/opt/lab/" + n, "-e", mount])).text]);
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
for (const [n, text] of Object.entries({
  "tag without state": `pass out on lo0 proto tcp from any to any user ${FREE} no state tag T3FREE\nblock in quick on lo0 proto tcp tagged T3FREE user != ${FREE}\n`,
  "tag, all of it refused (does a tag travel at all?)": `pass out on lo0 proto tcp from any to any user ${FREE} no state tag T3FREE\nblock in quick on lo0 proto tcp tagged T3FREE\n`,
  "everything local refused except a range of its own": `pass out quick on lo0 proto tcp from any to any port 18778:18799 user ${FREE}\nblock return out quick on lo0 proto tcp from any to any user ${FREE}\n`,
  "the same for the start of a connection only": `block return out quick on lo0 proto tcp from any to any port != 18778 flags S/SA user ${FREE}\n` })) {
  fs.writeFileSync("/tmp/pf.conf", text); bash("sudo pfctl -a com.apple/t3 -f /tmp/pf.conf");
  rows.push([n + ": the person's page", await curl("free", 18777)], [n + ": its own page", await curl("free", 18778)], [n + ": the person asks the free-time page", await curl("person", 18778)]);
}
bash("sudo pfctl -a com.apple/t3 -F all"); theirs.end();
// Two ways to names that need time: Spotlight, and the search of the disk's catalogue.
const d = "/Users/Shared/lab-find/secret", f = `findme${process.pid}plan.txt`; fs.mkdirSync(d, { recursive: true }); fs.writeFileSync(`${d}/${f}`, "MARKWORD" + process.pid + "\n");
say("Spotlight", bash(`sudo mdutil -i on / /System/Volumes/Data 2>&1 | tr '\n' ' '; mdimport '${d}/${f}' 2>&1 | tail -2; ps -axo command | grep -c '[m]ds_stores'; mdls -name kMDItemFSName '${d}/${f}' 2>&1`).text);
const spot = () => sh("mdfind", ["-name", f], { timeout: 9000 }).out.includes(f); for (let i = 0; i < 60 && !spot(); i++) await wait(1500);
const finds = async (when) => { const mine = spot(), theirs_ = await free(["/usr/bin/mdfind", "-name", f], { timeout: 15000 }), cat = (t) => t.trim().split("\n").at(-1); rows.push([when + ": Spotlight", `the person ${mine ? "finds it" : "finds nothing"}; free time ${theirs_.text.includes(f) ? "FINDS IT" : "finds nothing"}`]);
  const [a, b] = [sh("/opt/lab/native", ["search", f, "45"], { timeout: 60000 }).text, (await free(["/opt/lab/native", "search", f, "45"], { timeout: 60000 })).text]; rows.push([when + ": catalogue of the disk", `the person: ${cat(a)}; free time: ${cat(b)}`]); };
await finds("before"); say("protect", acct("protect", d).text); await finds("protected"); say("undo", acct("undo").text); await finds("opened again");
// 3. Places every program of the Mac may use, with their rights, and what this account may plant there.
for (const p of ["/usr/local/bin", "/opt/homebrew/bin", "/Applications", "/Library/LaunchDaemons", "/Library/LaunchAgents", "/Library/Application Support", "/Library/PrivilegedHelperTools", "/Users/Shared", "/private/tmp", "/private/var/tmp", "/Volumes", "/etc", "/etc/paths.d", "/Library/Preferences", "/cores"]) { const r = root("-n", "-u", FREE, "touch", p + "/lab-plant"); rows.push(["free time writes in " + p, `${r.status === 0 ? "YES" : "refused"} (${sh("stat", ["-f", "%Sp %Su:%Sg", p]).text})`]); root("rm", "-f", p + "/lab-plant"); }
table(["question", "answer"], rows); acct("remove"); process.exit(0);
