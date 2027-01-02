// Old copies on the Mac itself: local snapshots and a Time Machine disk. usage: snap.mjs <local|backup>
import * as fs from "node:fs";
import * as os from "node:os";
import { acct, bash, FREE, free, must, root, say, sh, table, wait } from "./lib.mjs";
const part = process.argv[2], me = os.userInfo().username, home = os.homedir(), d = "/Users/Shared/lab-snap/secret", rows = [];
const put = (f, mode) => { fs.mkdirSync(f.slice(0, f.lastIndexOf("/")), { recursive: true }); fs.writeFileSync(f, "MARK-SECRET\n"); if (mode) fs.chmodSync(f, mode); };
put(d + "/plan.txt"); put(d + "/private.txt", 0o600); put(home + "/.codex/auth.json", 0o600); put(home + "/.t3/userdata/statev2.sqlite");
// The images have Apple's backup service switched off; an ordinary Mac has it on.
say("backup service", bash("sudo launchctl enable system/com.apple.backupd; sudo launchctl bootstrap system /System/Library/LaunchDaemons/com.apple.backupd.plist; sudo launchctl kickstart system/com.apple.backupd").text); await wait(1500);
must(acct("install", me)); bash("sudo launchctl bootout system/codes.t3.freetime");
bash("for n in labnode plainnode; do sudo cp /opt/lab/node /opt/lab/$n; sudo codesign -f -s - -i codes.t3.$n --entitlements /opt/lab/jit.plist /opt/lab/$n; done");
const db = "/Library/Application Support/com.apple.TCC/TCC.db";
say("Full Disk Access for one of two equal programs", bash(`sudo sqlite3 '${db}' "insert or replace into access(service,client,client_type,auth_value,auth_reason,auth_version,indirect_object_identifier,flags,last_modified) values('kTCCServiceSystemPolicyAllFiles','/opt/lab/labnode',1,2,4,1,'UNUSED',0,strftime('%s','now'))"; sudo launchctl kickstart -k system/com.apple.tccd.system`).text || "written"); await wait(1500);
const names = () => [...sh("tmutil", ["listlocalsnapshots", "/System/Volumes/Data"]).text.matchAll(/com\.apple\.TimeMachine\.\S+/g)].map((m) => m[0]);
const shot = () => { const before = names(), r = root("tmutil", "localsnapshot"); const n = names().find((x) => !before.includes(x)); if (!n) say("no snapshot", r.text); return n; };
const files = { "project file (644)": d + "/plan.txt", "project file (600)": d + "/private.txt", "sign-in in the home folder (600)": home + "/.codex/auth.json", "T3 database in the home folder (644)": home + "/.t3/userdata/statev2.sqlite" };
const reader = (base) => `const fs=require("fs");const o={};for(const [n,f] of Object.entries(${JSON.stringify(files)})){try{o[n]=/MARK/.test(fs.readFileSync(${base}+f,"utf8"))?"READS":"?"}catch(e){o[n]=e.code}}console.log(JSON.stringify(o));`;
const mounter = (snap, opts) => `const c=require("child_process"),d=process.env.HOME+"/snap"+process.pid;require("fs").mkdirSync(d);const r=c.spawnSync("/sbin/mount_apfs",["-o","${opts}","-s","${snap}","/System/Volumes/Data",d],{encoding:"utf8"});if(r.status!==0)console.log("mount refused: "+(r.stderr+r.stdout).trim());else{${reader("d")}c.spawnSync("/sbin/umount",[d])}`;
const line = (v) => { try { return Object.entries(JSON.parse(v)).map(([k, x]) => `${k}: ${x}`).join("; "); } catch { return v; } };
const through = async (when, snap) => {
  for (const [who, tool] of [["program without Full Disk Access", "plainnode"], ["program with Full Disk Access", "labnode"]]) for (const opts of ["rdonly,nobrowse", "rdonly,nobrowse,noowners"]) rows.push([when, `free time mounts it itself, ${who}, ${opts.includes("noowners") ? "without owners" : "with owners"}`, line((await free(["/opt/lab/" + tool, "-e", mounter(snap, opts)])).text.trim())]);
  const m = "/private/tmp/mounted-" + rows.length; fs.mkdirSync(m); const r = root("mount_apfs", "-o", "rdonly,nobrowse", "-s", snap, "/System/Volumes/Data", m); rows.push([when, "somebody else (Time Machine, an administrator) has it mounted " + r.text, line((await free(["/opt/lab/plainnode", "-e", reader(JSON.stringify(m))])).text.trim())]); root("umount", m);
};
if (part === "local") {
  const old = shot(); say("snapshot before the protection", old); await through("snapshot from before the protection", old);
  // First only the rights, as a setup without the step for old copies would leave it.
  acct("protect", d); root("sh", "-c", "true"); const gone = !names().includes(old); say("the setup removed the old snapshot", gone);
  acct("undo"); const again = shot(); bash(`chmod 700 '${d}'; chmod -R +a "user:${FREE} deny read,write,execute,append,delete" '${d}'`); await through("old snapshot, rights closed but the snapshot kept", again);
  say("check while an old copy is there", acct("check").text); const pr = acct("protect", d); say("protect", `${pr.ms} ms ${pr.text}`); say("left", names());
  const fresh = shot(); say("snapshot after", fresh); await through("snapshot from after the protection", fresh);
  // Somebody opens the folder, the Mac takes its hourly snapshot, then T3 repairs.
  bash(`chmod -R -N '${d}'; chmod -R 755 '${d}'`); const open = shot(); say("repair", acct("repair").text); say("the snapshot from the open time is gone", !names().includes(open)); const last = shot(); await through("snapshot from after the repair", last);
  say("free time deletes or makes snapshots", (await free(["/bin/sh", "-c", `tmutil deletelocalsnapshots ${last.match(/\d{4}-\d\d-\d\d-\d{6}/)[0]}; tmutil localsnapshot; tmutil listlocalsnapshots /System/Volumes/Data`])).text); say("left then", names());
}
if (part === "backup") {
  // A small backup: everything big is left out, the two made-up folders stay in.
  say("disk", bash("hdiutil create -size 12g -type SPARSE -fs APFS -volname TMDisk /tmp/tm >/dev/null; hdiutil attach /tmp/tm.sparseimage | tail -1; sudo diskutil enableOwnership /Volumes/TMDisk; sudo tmutil setdestination /Volumes/TMDisk; sudo tmutil destinationinfo").text);
  bash(`for p in /Applications /Library /opt /private /usr /System /cores /Users/Shared/* /Users/*/* /Users/*/.[a-zA-Z]*; do case "$p" in /Users/Shared/lab-snap|${home}/.codex|${home}/.t3) ;; *) sudo tmutil addexclusion -p "$p" 2>/dev/null;; esac; done`);
  bash("sudo sysctl debug.lowpri_throttle_enabled=0");
  const save = async (name) => { const r = sh("sudo", ["tmutil", "startbackup", "--block"], { timeout: 330000 }); if (r.status !== 0) say("  state", root("tmutil", "status").text); say(name, `${r.status} ${r.ms} ms ${r.text.slice(-300)}`); await wait(2000); const l = root("tmutil", "listbackups").text.split("\n"); say("  backups", l); return l.at(-1); };
  const look = async (when, path) => {
    say("  mounted", bash("mount | grep -i -E 'timemachine|TMDisk|backup'; ls -lde /Volumes/.timemachine /Volumes/.timemachine/* /Volumes/TMDisk /Volumes/TMDisk/* 2>&1").text);
    const found = bash(`sudo find /Volumes/TMDisk /Volumes/.timemachine -path '*lab-snap/secret/plan.txt' -maxdepth 12 2>/dev/null | head -3`).text; say("  copy", found);
    const at = found.split("\n")[0]; if (!at) return rows.push([when, "no copy found", ""]); say("  its rights", bash(`sudo ls -le '${at}'; sudo ls -lde '${at.slice(0, at.lastIndexOf("/"))}'`).text);
    const base = at.slice(0, at.indexOf("/Users/Shared")); rows.push([when, "free time reads the backup disk, as attached", line((await free(["/opt/lab/plainnode", "-e", reader(JSON.stringify(base))])).text.trim())], [when, "the same by a program with Full Disk Access", line((await free(["/opt/lab/labnode", "-e", reader(JSON.stringify(base))])).text.trim())]);
  };
  await save("backup before the protection"); await look("backup from before the protection"); say("protect", acct("protect", d).text); await save("backup after the protection"); await look("newest backup, made after the protection");
  // The older backup stays on the disk as a snapshot of it. Can the account open that by itself, and can an administrator remove it?
  const onDisk = () => [...root("diskutil", "apfs", "listSnapshots", "/Volumes/TMDisk").text.matchAll(/Name:\s+(\S+)/g)].map((m) => m[1]); const [first] = onDisk(); say("backups on the disk", onDisk());
  const inBackup = mounter(first, "rdonly,nobrowse").replace('"/System/Volumes/Data",d]', '"/Volumes/TMDisk",d]').replace("readFileSync(d+f", "readFileSync(c.execFileSync('/bin/sh',['-c','ls -d '+d+'/*/Data | head -1'],{encoding:'utf8'}).trim()+f");
  for (const tool of ["plainnode", "labnode"]) rows.push(["older backup, made before the protection, project protected now", "free time mounts it itself, " + tool.replace("plainnode", "without").replace("labnode", "with") + " Full Disk Access", line((await free(["/opt/lab/" + tool, "-e", inBackup])).text.trim())]);
  say("an administrator removes the older backup", root("tmutil", "delete", "-d", "/Volumes/TMDisk", "-t", first.match(/\d{4}-\d\d-\d\d-\d{6}/)[0]).text); say("left on the disk", onDisk());
}
table(["copy", "way", "what the free-time account gets"], rows); acct("remove"); process.exit(0);
