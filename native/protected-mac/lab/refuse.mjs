// Places, disks and machines that cannot be closed: refused with the reason, and nothing is changed.
import * as fs from "node:fs";
import * as os from "node:os";

import { act, BASE, bash, end, expect, exists, FREE, home, job, makeAccount, me, PLAIN, PROGRAM, put, reads, RECORD, root, say, setup, sh, table } from "./lib.mjs";

const rows = [];
const refused = (what, folder, key, env) => {
  const r = typeof folder === "function" ? folder() : setup(folder, {}, env);
  rows.push([what, r.text]);
  const changed = exists(FREE) || fs.existsSync(BASE) || bash("ls /Library/LaunchDaemons | grep codes.t3").text !== "";
  expect(`${what}: ${key}, and nothing changed`, r.reason?.key === key && !changed, r.raw);
};
const good = `${home}/projects/secret`;
put(`${good}/plan.txt`);
if (os.arch() !== "arm64") {
  refused("a Mac with an Intel chip", good, "kind-not-built");
  table(["place", "what T3 says"], rows);
  end();
}
for (const [version, key] of [["14.7.1", "system-not-proven"], ["13.0", "system-not-proven"], ["27.0", "version-not-proven"], ["", "system-not-proven"]])
  refused(`macOS ${version || "without a version"}`, good, key, { LAB_VERSION: version });
bash(`mkdir -p /private/tmp/wide '${home}/Library/wide'; ln -s '${home}/Library/wide' '${home}/projects/link'`);
for (const place of ["/", "/Users", "/Users/Shared", home, `${home}/Library`, `${home}/Library/wide`, `${home}/projects/link`, "/private/tmp/wide", "/tmp/wide", "/Applications", "/System/Volumes/Data"])
  refused(place.replace(home, "~"), place, "folder-too-wide");
refused("a folder that is not there", `${home}/projects/nothing`, "folder-missing");
refused("a path without its start", "projects/secret", "folder-missing");
makeAccount(PLAIN, 561);
root("-n", "-u", PLAIN, "mkdir", "-p", `/Users/${PLAIN}/project`);
refused("another person's folder", `/Users/${PLAIN}/project`, "folder-not-yours");
const disk = (name, type) => bash(`hdiutil create -size 200m -fs "${type}" -volname ${name} /tmp/${name}.dmg >/dev/null && hdiutil attach /tmp/${name}.dmg >/dev/null; mount | grep ${name}`).text;
for (const type of ["ExFAT", "MS-DOS"]) {
  const name = `LAB${type.slice(0, 2).toUpperCase()}`;
  disk(name, type);
  put(`/Volumes/${name}/secret/plan.txt`);
  refused(`a disk with ${type}`, `/Volumes/${name}/secret`, "drive-cannot-hold");
}
for (const [name, type] of [["LabA", "APFS"], ["LabH", "HFS+"]]) {
  disk(name, type);
  put(`/Volumes/${name}/secret/plan.txt`);
  bash(`sudo diskutil disableOwnership /Volumes/${name}`);
  refused(`${type} without owners`, `/Volumes/${name}/secret`, "drive-cannot-hold");
  refused(`the whole disk ${name}`, `/Volumes/${name}`, "folder-too-wide");
}
// A network drive: this Mac's own file service, attached over the network.
const nfs = bash(`mkdir -p /Users/Shared/lab-net/secret '${home}/net'; echo '/Users/Shared/lab-net -mapall=${me} -alldirs localhost' | sudo tee /etc/exports; sudo nfsd enable; sudo nfsd start; sleep 3; sudo mount -t nfs -o resvport,nolocks localhost:/Users/Shared/lab-net '${home}/net' 2>&1; mount | grep lab-net`).text;
say("network drive", nfs);
refused("a network drive", `${home}/net/secret`, "folder-not-local");
bash(`sudo umount -f '${home}/net'; sudo nfsd disable; sudo rm -f /etc/exports`);
// Somebody else's policy, and somebody else's account.
const policy = (text) => bash(`sudo mkdir -p '${RECORD.slice(0, -12)}'; echo '${text}' | sudo tee '${RECORD}'`);
policy('{"schemaVersion":1,"organization":"Made-up company"}');
refused("a company's policy", good, "company-policy");
policy("{");
refused("a damaged policy", good, "record-unreadable");
bash(`sudo rm -r '${RECORD.slice(0, -12)}'; sudo mkdir -p '/Library/Managed Preferences'; sudo defaults write '/Library/Managed Preferences/com.t3tools.t3code' organization 'Made-up company'`);
refused("a company's profile", good, "company-policy");
bash("sudo rm '/Library/Managed Preferences/com.t3tools.t3code.plist'");
bash("sudo mkdir /Users/t3free");
refused("a folder with the account's name", good, "account-taken");
bash("sudo rmdir /Users/t3free");
refused("without the yes to losing restore points", () => setup(good, { removeRestorePoints: false }), "restore-points");
table(["place", "what T3 says"], rows);

// Disks that can hold rights do, and lose the word "closed" when their owners are switched off.
for (const [name, type] of [["LabA", "APFS"], ["LabH", "HFS+"]]) {
  const folder = `/Volumes/${name}/secret`;
  const file = `${folder}/plan.txt`;
  bash(`sudo diskutil enableOwnership /Volumes/${name}`);
  const done = setup(folder);
  expect(`${type} with owners: closed`, done.ok && !reads(file), done.raw);
  await job(FREE, ["/bin/sh", "-c", `diskutil disableOwnership /Volumes/${name}; diskutil unmount force /Volumes/${name}; hdiutil detach -force /Volumes/${name}; mount -u -o noowners /Volumes/${name}; true`]);
  expect(`${type}: the account cannot change that`, act("check").ok && !reads(file));
  bash(`sudo diskutil disableOwnership /Volumes/${name}`);
  const off = act("check");
  expect(`${type}, owners switched off: the check says so`, off.reason?.key === "drive-cannot-hold" || off.reason?.key === "file-open", off.raw);
  bash(`sudo diskutil enableOwnership /Volumes/${name}`);
  expect(`${type}, owners on again: repaired`, act("repair").ok && !reads(file) && act("check").ok);
  bash(`hdiutil detach /Volumes/${name} -force`);
  expect(`${type} taken off: missing`, act("check").reason?.key === "folder-missing");
  bash(`hdiutil attach /tmp/${name}.dmg`);
  expect(`${type} attached again: still closed`, !reads(file) && act("check").ok, act("check").raw);
  expect("undo", act("undo").ok && !bash(`ls -leR /Volumes/${name}`).text.includes("deny"));
}
// Another disk mounted inside the project keeps rights of its own.
fs.mkdirSync(`${good}/inner`);
bash(`hdiutil attach /tmp/LABEX.dmg -mountpoint '${good}/inner'`);
const inner = setup(good);
expect("another disk inside the folder: not closed", inner.ok === false && inner.reason?.key === "file-open", inner.raw);
bash(`hdiutil detach '${good}/inner' -force`);
expect("without it: closed", setup(good).ok);
bash(`hdiutil attach /tmp/LABEX.dmg -mountpoint '${good}/inner'`);
expect("attached later: the check says so", act("check").reason?.key === "file-open");
bash(`hdiutil detach '${good}/inner' -force`);
expect("undo at the end", act("undo").ok && sh("sudo", [PROGRAM, "check"]).text.includes("Nothing is protected"));
end();
