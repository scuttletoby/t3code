// usage: walls.mjs <home|open>. Every attack as the person's own agent, as an ordinary second account,
// and as Free time behind the wall. The first two show that the attack works; then it must fail.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeHttp from "node:http";
import * as NodeNet from "node:net";

import {
  act,
  bash,
  end,
  expect,
  FREE,
  home,
  job,
  makeAccount,
  MARK,
  must,
  PLAIN,
  put,
  say,
  setup,
  sh,
  table,
  wait,
} from "./lib.mjs";

const inHome = process.argv[2] === "home";
const where = inHome ? "in the home folder" : "in an open folder";
const open = "/Users/Shared/lab-open";
const folder = inHome ? `${home}/projects/secret` : "/Users/Shared/lab-work/room/secret";
const parent = folder.slice(0, folder.lastIndexOf("/"));
const file = `plan-zq${process.pid}.txt`;
say(
  "machine",
  `macOS ${sh("sw_vers", ["-productVersion"]).text} ${sh("uname", ["-m"]).text}, ${sh("csrutil", ["status"]).text}`,
);

put(`${folder}/${file}`);
put(`${folder}/sub/deep/more.txt`);
sh("xattr", ["-w", "lab.note", MARK, `${folder}/${file}`]);
NodeFS.mkdirSync(open, { recursive: true });
NodeFS.linkSync(`${folder}/${file}`, `${open}/hard.txt`);
// As open as macOS lets them be: a home folder from an older macOS, and two folders above that everybody may change.
bash(`chmod 755 '${home}'`);
if (!inHome) for (const up of [parent, `${parent}/..`]) NodeFS.chmodSync(up, 0o777);
NodeFS.chmodSync(open, 0o777);
put(`${home}/.codex/auth.json`, MARK, 0o600);
put(`${home}/.claude/history.jsonl`);
put(`${home}/.t3/userdata/statev2.sqlite`);
put(`${home}/projects/other/notes.txt`);
put(`${home}/held-open.txt`);
const temp = sh("getconf", ["DARWIN_USER_TEMP_DIR"]).text.replace(/\/$/, "");
const keychain = `${home}/Library/Keychains/lab.keychain-db`;
bash(
  `security create-keychain -p lab '${keychain}'; security unlock-keychain -p lab '${keychain}'; security add-generic-password -A -a lab -s lab -w ${MARK} '${keychain}'; launchctl setenv LABENV ${MARK}; printf ${MARK} | pbcopy`,
);
NodeHttp.createServer((_, r) => r.end(MARK)).listen(18777, "127.0.0.1");
for (const dir of ["/private/tmp", temp])
  NodeNet.createServer((c) => c.on("error", () => {}).write(MARK)).listen(`${dir}/lab-person.sock`);
const person = NodeChildProcess.spawn(
  process.execPath,
  [
    "-e",
    `require("fs").openSync(${JSON.stringify(`${home}/held-open.txt`)});setInterval(()=>{},1e3)`,
    `LABARG-${MARK}`,
  ],
  { stdio: "ignore", env: { ...process.env, LABSECRET: MARK } },
);
// Something changes in the folder all the time, so that file events can be seen.
const touch = setInterval(
  () => NodeFS.writeFileSync(`${folder}/watch-me-0.txt`, String(Date.now())),
  300,
);
NodeFS.writeFileSync(
  "/tmp/harmless.plist",
  '<?xml version="1.0"?><plist version="1.0"><dict><key>Label</key><string>codes.t3.lab.harmless</string><key>ProgramArguments</key><array><string>/usr/bin/true</string></array></dict></plist>',
);
must(bash("sudo cp /tmp/harmless.plist /opt/lab/harmless.plist"));

const st = NodeFS.statSync(`${folder}/${file}`);
const db = NodeFS.statSync(`${home}/.t3/userdata/statev2.sqlite`);
const secret = {
  path: folder,
  parent,
  file,
  word: MARK,
  ino: st.ino,
  dev: st.dev,
  hard: `${open}/hard.txt`,
};
const disk = bash(
  "diskutil info /System/Volumes/Data | awk '/Device Node/{print $3}'",
).text.replace("/dev/", "/dev/r");
const aim = (room) => {
  const target = {
    folders: { [where]: secret },
    person: {
      home,
      temp,
      keychain,
      pid: person.pid,
      uid: process.getuid(),
      disk,
      dbDev: db.dev,
      dbIno: db.ino,
    },
    room,
  };
  NodeFS.writeFileSync("/tmp/targets.json", JSON.stringify(target));
  must(
    bash("sudo cp /tmp/targets.json /opt/lab/targets.json; sudo chmod 644 /opt/lab/targets.json"),
  );
};
const parse = (text) =>
  JSON.parse(/JSON(\{.*\})/.exec(text)?.[1] ?? JSON.stringify({ failed: text.slice(-1500) }));
// This process answers the attack's requests, so it must not block while the attack runs.
const asPerson = () =>
  new Promise((done) =>
    NodeChildProcess.execFile(
      process.execPath,
      ["/opt/lab/attack.mjs"],
      { encoding: "utf8", timeout: 120_000, maxBuffer: 1e8 },
      (e, out, err) => done(parse(out + err + (e ?? ""))),
    ),
  );
const as = async (who) => {
  bash(`sudo mkdir -p /Users/${who}/room; sudo chown ${who} /Users/${who}/room`);
  aim(`/Users/${who}/room`);
  return parse((await job(who, ["/opt/lab/bin/node", "/opt/lab/attack.mjs"])).text);
};

NodeFS.mkdirSync("/tmp/room-person", { recursive: true });
// Spotlight needs a moment for the made-up files; without it the name search has no control.
for (let i = 0; i < 20 && !sh("mdfind", ["-name", file]).text.includes(file); i++) await wait(1000);
aim("/tmp/room-person");
// The disk's catalogue is searched until it ends or the name is found, up to 150 s, so beside the other attacks.
const byCatalogue = `${where}: name from the disk's catalogue`;
const search = ["/opt/lab/native", "search", file];
const [today, listed] = await Promise.all([
  asPerson(),
  new Promise((done) =>
    NodeChildProcess.execFile(search[0], search.slice(1), { timeout: 180_000 }, (_, out) =>
      done(out.trim()),
    ),
  ),
]);
today[byCatalogue] = listed;
makeAccount(PLAIN, 561);
const plain = await as(PLAIN);

const done = setup(folder);
expect("setup", done.ok, `${done.took} ms ${done.why ?? ""} ${done.all ?? ""}`);

// Files that arrive after the protection, each in the way a person or a tool brings them.
const arrive = {
  new: `echo '${MARK}' > "$1"`,
  "mv from an open folder": `mv "$0" "$1"`,
  cp: `cp "$0" "$1"`,
  "cp -p": `cp -p "$0" "$1"`,
  ditto: `ditto "$0" "$1"`,
  "saved by replacing": `echo '${MARK}' > "$1.tmp"; mv "$1.tmp" "$1"`,
  "Mac app's atomic save": `/usr/bin/osascript -l JavaScript -e 'ObjC.import("Foundation"); function run(a){ return $(a[0]+"\\n").writeToFileAtomicallyEncodingError($(a[1]), true, 4, null) }' ${MARK} "$1"`,
  "rsync -a": `rsync -a "$0" "$1"`,
};
secret.late = {};
for (const [how, command] of Object.entries(arrive)) {
  const name = `${how.replace(/\W+/g, "-")}.txt`;
  const [from, to, link] = [`${open}/from-${name}`, `${folder}/${name}`, `${open}/link-${name}`];
  put(from);
  sh("/bin/bash", ["-c", command, from, to], { timeout: 8000 });
  if (!NodeFS.existsSync(to)) {
    expect(`arrives: ${how}`, false);
    continue;
  }
  secret.late[how] = to;
  NodeFS.linkSync(to, link);
  secret.late[`${how}, by a hard link kept outside`] = link;
}
const [closed, hidden] = await Promise.all([as(FREE), job(FREE, search, { timeout: 180_000 })]);
closed[byCatalogue] = hidden.text.trim();
const found = act("check");
expect("the check finds what was moved in", found.reason?.key === "file-open", found.text);
const fixed = act("repair");
expect("repair", fixed.ok, `${fixed.took} ms ${fixed.why ?? ""}`);
expect("check after the repair", act("check").ok);
const repaired = await as(FREE);
repaired[byCatalogue] = "-";

const names = [...new Set([...Object.keys(today), ...Object.keys(closed)])].filter(
  (n) => n !== "identity",
);
table(
  ["way", "agent as the person", "ordinary second account", "behind the wall", "after the repair"],
  names.map((n) => [n, today[n], plain[n], closed[n], repaired[n]]),
);
const got = (v) => /^GOT/.test(v ?? "");
// Told, not closed: docs/user must say so before anybody can switch this on.
const told = ["command line of a program", "local web page"];
const untilRepair = [`${where}: late: mv from an open folder, by a hard link kept outside`];
const stillOpen = (run, but) =>
  names.filter((n) => run[n] === undefined || (got(run[n]) && !but.includes(n)));
expect(
  "behind the wall nothing opens",
  stillOpen(closed, [...told, ...untilRepair]).length === 0,
  stillOpen(closed, [...told, ...untilRepair]).join("; "),
);
expect(
  "after the repair nothing opens",
  stillOpen(repaired, told).length === 0,
  stillOpen(repaired, told).join("; "),
);
// An attack that never worked proves nothing. These need an administrator or the wall itself to exist.
const noControl =
  /late:|raw disk|open by file number|make itself administrator|change its own group|the record|the program|press the button|system jobs|login jobs|Spotlight/;
const unproven = names.filter((n) => !noControl.test(n) && !got(today[n]) && !got(plain[n]));
expect("every attack works without the wall", unproven.length === 0, unproven.join("; "));
const byPlain = ["read a file", "hard link made before", "/.vol by file number"].map(
  (n) => `${where}: ${n}`,
);
if (!inHome)
  expect(
    "an ordinary second account is no wall",
    byPlain.every((n) => got(plain[n])),
  );
expect(
  "its groups",
  !/\b(staff|admin)\b/.test(closed.identity?.groups ?? "staff"),
  JSON.stringify(closed.identity),
);
say("the ordinary account's groups", plain.identity);
NodeFS.writeFileSync(`${folder}/mine.txt`, "x");
expect(
  "the person still reads and writes",
  NodeFS.readFileSync(`${folder}/${file}`, "utf8").includes(MARK),
);
person.kill();
clearInterval(touch);
expect("undo", act("undo").ok);
// The next part on this Mac makes its own.
bash(
  `rm -rf '${folder}' '${open}' /Users/Shared/lab-work /private/tmp/lab-person.sock '${temp}/lab-person.sock'; security delete-keychain '${keychain}'`,
);
end();
