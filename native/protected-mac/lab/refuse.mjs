// Places, disks and machines that cannot be closed: refused with the reason, and nothing is changed.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";

import {
  act,
  BASE,
  bash,
  end,
  expect,
  exists,
  FREE,
  home,
  job,
  makeAccount,
  PLAIN,
  PROGRAM,
  put,
  reads,
  RECORD,
  root,
  setup,
  sh,
  table,
} from "./lib.mjs";

const rows = [];
const refused = (what, folder, key, env) => {
  const r = typeof folder === "function" ? folder() : setup(folder, {}, env);
  rows.push([what, r.text]);
  const changed =
    exists(FREE) ||
    NodeFS.existsSync(BASE) ||
    bash("ls /Library/LaunchDaemons | grep codes.t3").text !== "";
  expect(`${what}: ${key}, and nothing changed`, r.reason?.key === key && !changed, r.raw);
};
const good = `${home}/projects/secret`;
put(`${good}/plan.txt`);
if (sh("uname", ["-m"]).text !== "arm64") {
  refused("a Mac with an Intel chip", good, "kind-not-built");
  table(["place", "what T3 says"], rows);
  end();
}
for (const [version, key] of [
  ["14.7.1", "system-not-proven"],
  ["13.0", "system-not-proven"],
  ["27.0", "version-not-proven"],
  ["", "system-not-proven"],
])
  refused(`macOS ${version || "without a version"}`, good, key, { LAB_VERSION: version });
bash(
  `mkdir -p /private/tmp/wide '${home}/Library/wide'; ln -s '${home}/Library/wide' '${home}/projects/link'`,
);
for (const place of [
  "/",
  "/Users",
  "/Users/Shared",
  home,
  `${home}/Library`,
  `${home}/Library/wide`,
  `${home}/projects/link`,
  "/private/tmp/wide",
  "/tmp/wide",
  "/Applications",
  "/System/Volumes/Data",
])
  refused(place.replace(home, "~"), place, "folder-too-wide");
refused("a folder that is not there", `${home}/projects/nothing`, "folder-missing");
refused("a path without its start", "projects/secret", "folder-missing");
makeAccount(PLAIN, 561);
root("-n", "-u", PLAIN, "mkdir", "-p", `/Users/${PLAIN}/project`);
refused("another person's folder", `/Users/${PLAIN}/project`, "folder-not-yours");
const disk = (name, type) =>
  bash(
    `hdiutil create -size 200m -fs "${type}" -volname ${name} /tmp/${name}.dmg >/dev/null && hdiutil attach /tmp/${name}.dmg >/dev/null; mount | grep ${name}`,
  ).text;
for (const type of ["ExFAT", "MS-DOS"]) {
  const name = `LAB${type.slice(0, 2).toUpperCase()}`;
  disk(name, type);
  put(`/Volumes/${name}/secret/plan.txt`);
  refused(`a disk with ${type}`, `/Volumes/${name}/secret`, "drive-cannot-hold");
}
for (const [name, type] of [
  ["LabA", "APFS"],
  ["LabH", "HFS+"],
]) {
  disk(name, type);
  put(`/Volumes/${name}/secret/plan.txt`);
  bash(`sudo diskutil disableOwnership /Volumes/${name}`);
  refused(`${type} without owners`, `/Volumes/${name}/secret`, "drive-cannot-hold");
  refused(`the whole disk ${name}`, `/Volumes/${name}`, "folder-too-wide");
}
// A network drive: a made-up file service on this Mac, attached over the network.
const service = NodeChildProcess.spawn(process.execPath, ["/opt/lab/drive.mjs"], {
  stdio: "ignore",
});
const net = bash(
  `mkdir -p '${home}/net'; for i in 1 2 3 4 5; do sleep 1; mount_webdav -S http://127.0.0.1:8399/ '${home}/net' && break; done; mount | grep '${home}/net'`,
  { timeout: 60_000 },
).text;
expect("a network drive is attached", net.includes("webdav"), net);
refused("a network drive", `${home}/net/secret`, "folder-not-local");
bash(`sudo umount -f '${home}/net'`);
service.kill();
// Somebody else's policy, and somebody else's account.
const policy = (text) =>
  bash(`sudo mkdir -p '${RECORD.slice(0, -12)}'; echo '${text}' | sudo tee '${RECORD}'`);
policy('{"schemaVersion":1,"organization":"Made-up company"}');
refused("a company's policy", good, "company-policy");
policy("{");
refused("a damaged policy", good, "record-unreadable");
bash(
  `sudo rm -r '${RECORD.slice(0, -12)}'; sudo mkdir -p '/Library/Managed Preferences'; sudo plutil -create xml1 '/Library/Managed Preferences/com.t3tools.t3code.plist'; sudo plutil -insert organization -string 'Made-up company' '/Library/Managed Preferences/com.t3tools.t3code.plist'`,
);
refused("a company's profile", good, "company-policy");
bash("sudo rm '/Library/Managed Preferences/com.t3tools.t3code.plist'");
bash("sudo mkdir /Users/t3free");
refused("a folder with the account's name", good, "account-taken");
bash("sudo rmdir /Users/t3free");
refused(
  "without the yes to losing restore points",
  () => setup(good, { removeRestorePoints: false }),
  "restore-points",
);
table(["place", "what T3 says"], rows);

// Disks that can hold rights do, and lose the word "closed" when their owners are switched off.
for (const [name, type] of [
  ["LabA", "APFS"],
  ["LabH", "HFS+"],
]) {
  const folder = `/Volumes/${name}/secret`;
  const file = `${folder}/plan.txt`;
  bash(`sudo diskutil enableOwnership /Volumes/${name}`);
  const done = setup(folder);
  expect(`${type} with owners: closed`, done.ok && !reads(file), done.raw);
  await job(FREE, [
    "/bin/sh",
    "-c",
    `diskutil disableOwnership /Volumes/${name}; diskutil unmount force /Volumes/${name}; hdiutil detach -force /Volumes/${name}; mount -u -o noowners /Volumes/${name}; true`,
  ]);
  expect(`${type}: the account cannot change that`, act("check").ok && !reads(file));
  bash(`sudo diskutil disableOwnership /Volumes/${name}`);
  const off = act("check");
  expect(
    `${type}, owners switched off: the check says so`,
    off.reason?.key === "drive-cannot-hold" || off.reason?.key === "file-open",
    off.raw,
  );
  bash(`sudo diskutil enableOwnership /Volumes/${name}`);
  expect(`${type}, owners on again: repaired`, act("repair").ok && !reads(file) && act("check").ok);
  bash(`hdiutil detach /Volumes/${name} -force`);
  expect(`${type} taken off: missing`, act("check").reason?.key === "folder-missing");
  bash(`hdiutil attach /tmp/${name}.dmg`);
  expect(`${type} attached again: still closed`, !reads(file) && act("check").ok, act("check").raw);
  expect("undo", act("undo").ok && !bash(`ls -leR /Volumes/${name}`).text.includes("deny"));
}
// Another disk mounted inside the project keeps rights of its own.
NodeFS.mkdirSync(`${good}/inner`);
const mounted = bash(
  `hdiutil detach /Volumes/LABEX -force; hdiutil attach /tmp/LABEX.dmg -mountpoint '${good}/inner'; mount`,
).text;
expect("another disk is mounted inside", mounted.includes(`${good}/inner`), mounted);
const inner = setup(good);
expect(
  "another disk inside the folder: not closed",
  inner.ok === false && inner.reason?.key === "file-open",
  inner.raw,
);
bash(`hdiutil detach '${good}/inner' -force`);
expect("without it: closed", setup(good).ok);
bash(`hdiutil attach /tmp/LABEX.dmg -mountpoint '${good}/inner'`);
expect("attached later: the check says so", act("check").reason?.key === "file-open");
bash(`hdiutil detach '${good}/inner' -force`);
expect(
  "undo at the end",
  act("undo").ok && sh("sudo", [PROGRAM, "check"]).text.includes("Nothing is protected"),
);
end();
