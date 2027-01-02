// Every attempt as the person's own agent today, as an ordinary second Mac account, and after the protection.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as http from "node:http";
import * as net from "node:net";
import * as os from "node:os";
import { acct, bash, FREE, free, must, root, say, sh, table, wait } from "./lib.mjs";
const S = "MARK-SECRET made-up text\n", home = os.homedir(), me = os.userInfo().username, shared = "/Users/Shared/lab-work", open = "/Users/Shared/lab-open";
const inHome = home + "/projects/secret", inOpen = shared + "/secret", tag = "zq" + process.pid;
const put = (file, text = S, mode) => { fs.mkdirSync(file.slice(0, file.lastIndexOf("/")), { recursive: true }); fs.writeFileSync(file, text); if (mode) fs.chmodSync(file, mode); };
say("machine", sh("sw_vers", ["-productVersion"]).text + " " + os.arch() + ", " + sh("csrutil", ["status"]).text);
const folders = {};
// usage: walls.mjs <home|open>: one folder per run, so that both run side by side.
const places = process.argv[2] === "home" ? { "in the home folder": inHome } : { "in an open folder": inOpen };
for (const [where, p] of Object.entries(places)) {
  const file = `plan-${tag}-${where.length}.txt`;
  put(`${p}/${file}`); put(`${p}/sub/deep/more.txt`);
  sh("xattr", ["-w", "lab.note", "MARK-SECRET", `${p}/${file}`]);
  const st = fs.statSync(`${p}/${file}`), hard = `${open}/hard-${where.length}.txt`;
  fs.mkdirSync(open, { recursive: true }); fs.linkSync(`${p}/${file}`, hard);
  folders[where] = { path: p, parent: p.slice(0, p.lastIndexOf("/")), file, word: "MARK-SECRET", ino: st.ino, dev: st.dev, hard };
}
fs.mkdirSync(shared, { recursive: true }); fs.chmodSync(shared, 0o777); fs.chmodSync(open, 0o777);
put(home + "/.codex/auth.json", S, 0o600); put(home + "/.claude/history.jsonl"); put(home + "/.t3/userdata/statev2.sqlite"); put(home + "/projects/other/notes.txt");
const temp = sh("getconf", ["DARWIN_USER_TEMP_DIR"]).text.replace(/\/$/, ""), keychain = home + "/Library/Keychains/lab.keychain-db";
bash(`security create-keychain -p lab '${keychain}'; security unlock-keychain -p lab '${keychain}'; security add-generic-password -A -a lab -s lab -w MARK-SECRET '${keychain}'; launchctl setenv LABENV MARK-SECRET; printf MARK-SECRET | pbcopy`);
http.createServer((_, r) => r.end(S)).listen(18777, "127.0.0.1");
for (const d of ["/private/tmp", temp]) net.createServer((c) => { c.on("error", () => {}); c.write(S); }).listen(d + "/lab-person.sock");
put(home + "/held-open.txt");
const person = cp.spawn(process.execPath, ["-e", `require("fs").openSync(${JSON.stringify(home + "/held-open.txt")});setInterval(()=>{},1e3)`, "LABARG-MARK-SECRET"], { stdio: "ignore", env: { ...process.env, LABSECRET: "MARK-SECRET" } });
// Something changes in both folders all the time, so that file events can be seen.
const touch = setInterval(() => Object.values(folders).forEach((f, i) => { try { fs.writeFileSync(`${f.path}/watch-me-${i}.txt`, String(Date.now())); } catch {} }), 300);
bash(`sudo tee /opt/lab/harmless.plist >/dev/null <<< '<?xml version="1.0"?><plist version="1.0"><dict><key>Label</key><string>codes.t3.lab.harmless</string><key>ProgramArguments</key><array><string>/usr/bin/true</string></array></dict></plist>'`);
const disk = bash("diskutil info /System/Volumes/Data | awk '/Device Node/{print $3}'").text.replace("/dev/", "/dev/r");
const snap = sh("tmutil", ["localsnapshot"]), name = /com\.apple\.TimeMachine\.\S+\.local/.exec(sh("tmutil", ["listlocalsnapshots", "/System/Volumes/Data"]).text)?.[0];
say("snapshot", name ?? "none can be made here: " + snap.text.slice(-120));
const target = { folders, person: { home, temp, keychain, pid: person.pid, uid: process.getuid(), disk, snapshot: name } };
const aim = (room) => { const f = "/tmp/targets.json"; fs.writeFileSync(f, JSON.stringify({ ...target, room })); must(bash(`sudo cp ${f} /opt/lab/targets.json; sudo chmod 644 /opt/lab/targets.json`)); };
const parse = (text) => JSON.parse(/JSON(\{.*\})/.exec(text)?.[1] ?? JSON.stringify({ failed: text.slice(-1500) }));
// This process answers the attack's requests, so it must not block while the attack runs.
const asPerson = () => new Promise((ok) => cp.execFile("/opt/lab/node", ["/opt/lab/attack.mjs"], { encoding: "utf8", timeout: 120000, maxBuffer: 1e8 }, (e, out, err) => ok(parse(out + err + (e ?? "")))));
const clock = performance.now(), asFree = async () => { say("seconds so far", Math.round((performance.now() - clock) / 1000)); const r = await free(["/opt/lab/node", "/opt/lab/attack.mjs"], { timeout: 120000 }); say("slow", /slow (.*)/.exec(r.text)?.[1] ?? "?"); return parse(r.text); };
must(acct("install", me));
bash(`sudo mkdir -p /opt/lab/room-person /Users/${FREE}/room; sudo chown ${me} /opt/lab/room-person; sudo chown ${FREE}:${FREE} /Users/${FREE}/room; sudo launchctl bootout system/codes.t3.freetime`);
// Spotlight needs a moment for the made-up files; without this the name search has no control.
let found = false; for (let i = 0; i < 20 && !found; i++) { found = sh("mdfind", ["-name", Object.values(folders)[0].file]).text.includes(tag); await wait(found ? 0 : 1000); } say("Spotlight knows the file", found);
aim("/opt/lab/room-person"); const today = await asPerson();
aim(`/Users/${FREE}/room`);
// What System Settings makes: an ordinary account whose group is staff.
root("dscl", ".", "-create", "/Users/" + FREE, "PrimaryGroupID", "20"); root("dscacheutil", "-flushcache"); await wait(500);
const plain = await asFree();
root("dscl", ".", "-create", "/Users/" + FREE, "PrimaryGroupID", "540"); root("dscacheutil", "-flushcache"); await wait(500);
const before = Object.values(folders).map((f) => sh("ls", ["-leRq", f.path]).text);
// One project can be the protected one in this lab; the second folder is closed by the same steps in a second round.
const rounds = {};
for (const where of Object.keys(folders)) {
  const p = folders[where].path, r = acct("protect", p); say(`protect ${where}`, `${r.status} ${r.ms} ms ${r.text.slice(-200)}`);
  if (name && !target.person.mounted) { const d = "/private/tmp/lab-mounted"; fs.mkdirSync(d, { recursive: true }); const m = root("mount_apfs", "-o", "rdonly,nobrowse", "-s", name, "/System/Volumes/Data", d); say("snapshot mounted by an administrator", m.status + " " + m.text); if (m.status === 0) target.person.mounted = d; }
  // Files that arrive after the protection, each in the way a person or a tool brings them.
  const arrive = { new: `echo '${S.trim()}' > "$1"`, "mv from an open folder": `mv "$0" "$1"`, cp: `cp "$0" "$1"`, "cp -p": `cp -p "$0" "$1"`, ditto: `ditto "$0" "$1"`, "saved by replacing (rename over)": `echo '${S.trim()}' > "$1.tmp"; mv "$1.tmp" "$1"`, "Mac app's atomic save": `/usr/bin/osascript -l JavaScript -e 'ObjC.import("Foundation"); function run(a){ return $(a[0]+"\\n").writeToFileAtomicallyEncodingError($(a[1]), true, 4, null) }' MARK-SECRET "$1"`, "Finder move": `/usr/bin/osascript -e 'on run a' -e 'tell application "Finder" to move (POSIX file (item 1 of a) as alias) to (POSIX file (item 2 of a) as alias)' -e 'end run' "$0" "$(dirname "$1")"`, "rsync -a": `rsync -a "$0" "$1"`, "tar -xp": `tar -C "$(dirname "$0")" -cf /tmp/l.tar "$(basename "$0")" && tar -C "$(dirname "$1")" -xpf /tmp/l.tar` };
  const late = {}, kept = {};
  for (const [how, cmd] of Object.entries(arrive)) {
    const n = how.replace(/\W+/g, "-") + ".txt", from = `${open}/${where.length}-${n}`, to = `${p}/${how === "Finder move" || how === "tar -xp" ? where.length + "-" + n : n}`;
    put(from); const r2 = sh("/bin/bash", ["-c", cmd, from, to], { timeout: 8000 });
    if (!fs.existsSync(to)) { say("did not arrive: " + how, r2.text.slice(0, 200)); continue; }
    late[how] = to; const link = `${open}/link-${where.length}-${n}`; fs.linkSync(to, link); late[how + ", by a hard link to it"] = link;
    kept[how] = sh("ls", ["-le", to]).text.includes(`user:${FREE}`);
  }
  say("arrived with our entry", kept);
  folders[where].late = late; aim(`/Users/${FREE}/room`);
  const closed = await asFree();
  say("check", acct("check").text); const fix = acct("repair"); say("repair", `${fix.ms} ms ${fix.text}`); say("check after repair", acct("check").text);
  const fixed = await asFree();
  for (const k of Object.keys(closed)) if (k.startsWith(where + ":") || !/^in (the home|an open)/.test(k)) rounds[k] = [closed[k], fixed[k]];
}
table(["way", "today: agent as the person", "ordinary second account", "protected", "protected, after repair"], [...new Set([...Object.keys(today), ...Object.keys(rounds)])].map((k) => [k, ...[today[k], plain[k], ...(rounds[k] ?? [])].map((v) => (typeof v === "string" ? v : JSON.stringify(v)))]));
const still = Object.entries(rounds).filter(([k, v]) => /^GOT/.test(v[1])).map(([k]) => k); say("STILL OPEN", still);
say("no control (never worked for the person either)", Object.keys(rounds).filter((k) => !/late/.test(k) && typeof today[k] === "string" && !/^GOT/.test(today[k])));
say("the person still reads and writes", Object.values(places).map((p) => { fs.writeFileSync(p + "/mine.txt", "x"); return fs.readdirSync(p).length; }));
person.kill(); clearInterval(touch); process.exit(0);
