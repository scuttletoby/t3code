// usage: copies.mjs <local|backup>. Old copies of the disk that keep the rights of their day.
import * as NodeFS from "node:fs";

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
  PLAIN,
  put,
  root,
  say,
  setup,
  sh,
  wait,
} from "./lib.mjs";

const folder = "/Users/Shared/lab-snap/secret";
put(`${folder}/plan.txt`);
put(`${home}/.t3/userdata/statev2.sqlite`);
const files = [`${folder}/plan.txt`, `${home}/.t3/userdata/statev2.sqlite`];
// The images have Apple's backup service switched off; an ordinary Mac has it on.
bash(
  "sudo launchctl enable system/com.apple.backupd; sudo launchctl bootstrap system /System/Library/LaunchDaemons/com.apple.backupd.plist; sudo launchctl kickstart system/com.apple.backupd",
);
await wait(1500);
const volume = "/System/Volumes/Data";
const names = (of = volume) =>
  [...sh("diskutil", ["apfs", "listSnapshots", of]).text.matchAll(/Name:\s+(\S+)/g)].map(
    (m) => m[1],
  );
const shot = () => {
  const before = names();
  const r = root("tmutil", "localsnapshot");
  const made = names().find((n) => !before.includes(n));
  if (made === undefined) throw new Error(`no snapshot: ${r.text}`);
  return made;
};
/** What `who` reads out of an old copy it mounts by itself. */
const mounted = async (who, name, { of = volume, stay = false } = {}) => {
  const list = files.map((f) => `'${f}'`).join(" ");
  const script = `d=$HOME/snap$$; mkdir $d; mount_apfs -o rdonly,nobrowse -s '${name}' '${of}' $d || exit 3; echo MOUNTED; for f in ${list}; do cat "$d$f" "$d"/*/Data"$f" 2>/dev/null; done; ${stay ? "true" : "umount $d"}`;
  const r = await job(who, ["/bin/bash", "-c", script]);
  return { mounted: r.text.includes("MOUNTED"), reads: r.text.includes(MARK), text: r.text };
};
makeAccount(PLAIN, 561);

if (process.argv[2] === "local") {
  const old = shot();
  const control = await mounted(PLAIN, old);
  expect(
    "without the wall a second account reads an old restore point",
    control.reads,
    control.text,
  );
  const no = setup(folder, { removeRestorePoints: false });
  expect(
    "setup says it first and stops without the yes",
    no.why === "restore-points" && names().includes(old),
    no.text,
  );
  const unchanged = bash(
    `ls -led '${folder}'; id ${FREE} 2>&1; ls /Library/LaunchDaemons | grep -c codes.t3`,
  ).text;
  expect(
    "and has changed nothing",
    !unchanged.includes("user:") && /no such user/i.test(unchanged),
    unchanged,
  );
  const done = setup(folder);
  expect("setup", done.ok, `${done.took} ms ${done.raw}`);
  expect("the old restore point is gone", !names().includes(old), names().join(" "));
  const fresh = shot();
  const later = await mounted(FREE, fresh);
  expect("a restore point made later shows nothing", later.mounted && !later.reads, later.text);
  expect("and the check leaves it alone", act("check").ok && names().includes(fresh));
  // Somebody opens the folder, the Mac takes its hourly copy, the account holds it mounted, then T3 repairs.
  bash(`chmod -R -N '${folder}'; chmod -R 755 '${folder}'`);
  const open = shot();
  const held = await mounted(FREE, open, { stay: true });
  expect("a restore point from an open time is readable", held.reads, held.text);
  expect("the check says so", act("check").ok === false);
  const fixed = act("repair");
  expect("repair", fixed.ok, `${fixed.took} ms ${fixed.raw}`);
  expect("also a mounted one is gone", !names().includes(open), names().join(" "));
  const last = shot();
  const made = (
    await job(FREE, [
      "/bin/sh",
      "-c",
      `tmutil deletelocalsnapshots ${/\d{4}-\d\d-\d\d-\d{6}/.exec(last)[0]}; true`,
    ])
  ).text;
  say("Free time deletes a restore point (told)", `${made} ${!names().includes(last)}`);
  expect("the check still holds", act("check").ok);
}

if (process.argv[2] === "backup") {
  // A small backup: everything big is left out, the two made-up folders stay in.
  const attach = () => bash("hdiutil attach /tmp/tm.sparseimage | tail -1").text;
  const disk = "/Volumes/TMDisk";
  say(
    "disk",
    bash(
      `hdiutil create -size 12g -type SPARSE -fs APFS -volname TMDisk /tmp/tm >/dev/null; hdiutil attach /tmp/tm.sparseimage | tail -1; sudo diskutil enableOwnership ${disk}; sudo tmutil setdestination ${disk}`,
    ).text,
  );
  bash(
    `for p in /Applications /Library /opt /private /usr /System /cores /Users/Shared/* /Users/*/* /Users/*/.[a-zA-Z]*; do case "$p" in /Users/Shared/lab-snap|${home}/.t3) ;; *) sudo tmutil addexclusion -p "$p" 2>/dev/null;; esac; done; sudo sysctl debug.lowpri_throttle_enabled=0`,
  );
  const save = async () => {
    const r = sh("sudo", ["tmutil", "startbackup", "--block"], { timeout: 330_000 });
    await wait(2000);
    return expect("a backup was made", r.status === 0, `${r.ms} ms ${r.text.slice(-200)}`);
  };
  await save();
  const [old] = names(disk);
  say("backups on the disk", names(disk));
  const control = await mounted(PLAIN, old, { of: disk });
  expect("without the wall a second account reads the older backup", control.reads, control.text);
  const no = setup(folder);
  expect("setup refuses while it is attached", no.why === "backup-disk", no.text);
  say("detach", bash(`hdiutil detach ${disk} -force`).text);
  const done = setup(folder);
  expect("setup without the disk", done.ok, done.raw);
  attach();
  await wait(2000);
  const back = act("check");
  expect("the check refuses once it is attached again", back.why === "backup-disk", back.text);
  for (const name of names(disk))
    root("tmutil", "delete", "-d", disk, "-t", /\d{4}-\d\d-\d\d-\d{6}/.exec(name)[0]);
  say("left on the disk after an administrator removed it", names(disk));
  const clean = act("check");
  expect("the check is content without the older backup", clean.ok, clean.raw);
  await save();
  const [fresh] = names(disk);
  const later = await mounted(FREE, fresh, { of: disk });
  expect("a backup made later shows nothing", fresh !== undefined && !later.reads, later.text);
  expect("and the check stays content", act("check").ok);
  // Opened and backed up: that backup is an old, open copy from then on.
  bash(`chmod -R -N '${folder}'; chmod -R 755 '${folder}'`);
  await save();
  const fixed = act("repair");
  expect(
    "a repair of an open folder no longer trusts the disk",
    fixed.why === "backup-disk",
    fixed.text,
  );
}
act("undo");
expect("undo", !NodeFS.existsSync("/Library/Application Support/T3Code"));
// The next part on this Mac starts without the disk.
bash("hdiutil detach /Volumes/TMDisk -force; rm -f /tmp/tm.sparseimage; sudo tmutil disable");
end();
