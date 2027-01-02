// What goes wrong after a good setup: the check has to name it, the repair or a new setup has to end it.
import * as NodeFS from "node:fs";

import {
  account,
  act,
  BASE,
  bash,
  end,
  expect,
  exists,
  FREE,
  home,
  INSTALLED,
  me,
  press,
  PROGRAM,
  put,
  reads,
  RECORD,
  request,
  root,
  same,
  setup,
  sh,
  table,
  world,
} from "./lib.mjs";

const folder = "/Users/Shared/lab-life/secret";
const files = ["plan.txt", "sub/more.txt", "sub/deep/last.txt"].map((f) => `${folder}/${f}`);
for (const file of files) put(file);
const clean = world(folder);
const rows = [];
expect("setup", setup(folder).ok);
const record = NodeFS.readFileSync(RECORD, "utf8");
expect(
  "the record names the folder by volume and number",
  (() => {
    const entry = JSON.parse(record).protectedProjects.projects[0].folder;
    const volume = bash(
      "diskutil info -plist /System/Volumes/Data | plutil -extract VolumeUUID raw -",
    ).text;
    return (
      entry.path === folder &&
      entry.number.volume === volume &&
      entry.number.file === String(NodeFS.statSync(folder).ino)
    );
  })(),
  record.replace(/\s+/g, " "),
);
const good = act("check");
expect(
  "the check answers closed, window and drives",
  good.closed === true && typeof good.window === "boolean" && good.drives[folder] === "APFS",
  good.raw,
);

/** `key`: what the check has to say. `fix`: what ends it ("repair", "setup" or a command). */
const row = (what, command, key, fix = "repair", more = []) => {
  const said = bash(command);
  const truth = reads(...files, ...more);
  const check = act("check");
  const keys = [check.reason?.key, ...(check.all ?? []).map((line) => line.split(":")[0])];
  let fixed;
  if (fix === "repair") fixed = act("repair");
  else if (fix === "setup") fixed = setup(folder);
  else {
    bash(fix);
    fixed = act("repair");
  }
  const after = reads(...files, ...more);
  rows.push([
    what,
    truth ? "readable" : "refused",
    check.text ?? "closed",
    fixed.why ?? "ok",
    after ? "readable" : "refused",
  ]);
  expect(
    `${what}: the check says ${key}`,
    keys.includes(key) && !check.ok,
    `${check.raw} ${said.text}`,
  );
  expect(`${what}: closed again`, fixed.ok && !after && act("check").ok, fixed.raw);
};
row("all rights reset", `chmod -R -N '${folder}'; chmod -R 755 '${folder}'`, "file-open");
row("folder opened for everybody", `chmod 755 '${folder}'`, "file-open");
row(
  "an entry that lets everybody in, read before ours",
  `echo MARK-SECRET > '${folder}/new.txt'; chmod +a# 0 "everyone allow read" '${folder}/new.txt'; ln '${folder}/new.txt' /Users/Shared/l1`,
  "file-open",
  "repair",
  ["/Users/Shared/l1"],
);
row(
  "everybody let in, in all files",
  `chmod -R +a# 0 "everyone allow read,execute" '${folder}'; chmod 755 '${folder}'`,
  "file-open",
);
row("home folder's entry removed", `chmod -N '${home}'`, "file-open");
row("the folder above opened", `chmod -N /Users/Shared/lab-life`, "file-open");
row(
  "a file locked in Finder arrives",
  `echo MARK-SECRET > /Users/Shared/locked.txt; ln /Users/Shared/locked.txt /Users/Shared/l2; mv /Users/Shared/locked.txt '${folder}/locked.txt'; chflags uchg '${folder}/locked.txt'`,
  "file-open",
  "repair",
  ["/Users/Shared/l2"],
);
expect("and stays locked", bash(`ls -lO '${folder}/locked.txt'`).text.includes("uchg"));
row(
  "a file that Free time made arrives",
  `sudo -n -u ${FREE} sh -c 'echo MARK-SECRET > /Users/${FREE}/projects/theirs.txt; ln /Users/${FREE}/projects/theirs.txt /Users/${FREE}/link.txt'; mv /Users/${FREE}/projects/theirs.txt '${folder}/theirs.txt'`,
  "file-open",
  "repair",
  [`/Users/${FREE}/link.txt`],
);
row(
  "account put into the group staff",
  `sudo dseditgroup -o edit -a ${FREE} -t user staff`,
  "too-many-rights",
);
row(
  "account made administrator",
  `sudo dseditgroup -o edit -a ${FREE} -t user admin`,
  "too-many-rights",
);
row(
  "staff as its first group",
  `sudo dscl . -create /Users/${FREE} PrimaryGroupID 20`,
  "too-many-rights",
);
row("its sign-in switched on", `sudo pwpolicy -u ${FREE} -enableuser`, "too-many-rights");
row(
  "timed jobs allowed again",
  `sudo sed -i '' /^${FREE}$/d /private/var/at/cron.deny`,
  "setup-not-finished",
);
row(
  "one of the jobs changed",
  `sudo plutil -replace ProgramArguments.1 -string other /Library/LaunchDaemons/codes.t3.protected.check.plist`,
  "setup-not-finished",
);
row("the record deleted", `sudo rm '${RECORD}'`, "setup-not-finished");
row("the record changed", `sudo sed -i '' 's/codex_work/other/' '${RECORD}'`, "setup-not-finished");
row(
  "the account deleted",
  `sudo dscl . -delete /Users/${FREE}; sudo dscacheutil -flushcache`,
  "setup-not-finished",
);
row(
  "the folder renamed",
  `mv '${folder}' '${folder}-2'`,
  "folder-missing",
  `mv '${folder}-2' '${folder}'`,
);
row(
  "another folder in its place",
  `mv '${folder}' '${folder}-2'; mkdir '${folder}'`,
  "folder-changed",
  `rmdir '${folder}'; mv '${folder}-2' '${folder}'`,
);
// Names and numbers an account made by somebody else can have: never taken over, never called protected.
bash(
  `sudo dscl . -delete /Users/${FREE}; sudo dscl . -create /Users/${FREE}; sudo dscl . -create /Users/${FREE} UniqueID 540; sudo dscl . -create /Users/${FREE} PrimaryGroupID 540; sudo dscl . -create /Users/${FREE} NFSHomeDirectory /Users/${FREE}; sudo dscl . -create /Users/${FREE} UserShell /bin/zsh; sudo dscacheutil -flushcache`,
);
expect("an account somebody made again: not closed", act("check").ok === false);
expect(
  "and not taken over",
  act("repair").why === "account-taken" && setup(folder).why === "account-taken",
);
row(
  "that account removed by its maker",
  `sudo dscl . -delete /Users/${FREE}; sudo dscacheutil -flushcache`,
  "setup-not-finished",
  "setup",
);
// T3's own data gone, the account and the rights still there.
bash(
  `sudo cp '${BASE}/state.json' /tmp/kept-state.json; printf x | sudo tee '${BASE}/state.json' >/dev/null`,
);
expect("a damaged state: not closed", act("check").ok === false);
expect(
  "and nothing is changed on a guess",
  setup(folder).ok === false && act("repair").ok === false,
);
bash(`sudo rm '${BASE}/state.json'`);
expect("no state: not closed", act("check").why === "setup-not-finished");
expect(
  "setup again takes its own account over",
  setup(folder).ok && act("check").ok && !reads(...files),
);
bash(`sudo cp /tmp/kept-state.json '${BASE}/state.json'; sudo chmod 600 '${BASE}/state.json'`);
expect("with the old state back", act("repair").ok && act("check").ok);
table(["what went wrong", "truth then", "the check says", "then", "truth after"], rows);

// Two projects, one of them opened again.
const second = `${home}/projects/two`;
put(`${second}/plan.txt`);
expect("a second project", setup([folder, second]).ok && !reads(...files, `${second}/plan.txt`));
const forgot = setup(folder);
expect(
  "leaving one out is asked about, not done",
  !forgot.ok && /reopen/.test(forgot.text) && act("check").ok,
  forgot.text,
);
expect(
  "opened by name",
  setup(folder, { reopen: [second] }).ok &&
    reads(`${second}/plan.txt`) === false &&
    act("check").ok,
);
expect("its rights are back", !bash(`ls -leR '${second}'`).text.includes(FREE));

// The one administrator question of a window, and a person without administrator rights.
bash(
  `sudo sysadminctl -addUser labadmin -password 'made-up-1' -admin 2>&1; sudo dscl . -create /Users/labstd; sudo dscl . -create /Users/labstd UniqueID 562; sudo dscl . -create /Users/labstd PrimaryGroupID 20; sudo dscl . -create /Users/labstd NFSHomeDirectory /Users/labstd; sudo dscl . -create /Users/labstd UserShell /bin/zsh; sudo createhomedir -c -u labstd`,
);
expect("undo for the next person", act("undo").ok);
expect(
  "another person's T3 finds nothing",
  press("check", me).setUp === false || !NodeFS.existsSync(INSTALLED),
);
const theirs = "/Users/labstd/projects/secret";
root("-n", "-u", "labstd", "sh", "-c", `mkdir -p ${theirs}; echo MARK-SECRET > ${theirs}/plan.txt`);
NodeFS.writeFileSync(
  "/tmp/request.json",
  JSON.stringify({
    person: "labstd",
    projects: [{ folder: theirs, account }],
    removeRestorePoints: true,
  }),
);
const asked = sh("osascript", [
  "-e",
  `do shell script "'${PROGRAM}' setup /tmp/request.json" user name "labadmin" password "made-up-1" with administrator privileges`,
]);
expect(
  "setup through the one administrator question of a window",
  asked.text.includes('"ok":true'),
  asked.text,
);
expect(
  "closed for a person without administrator rights",
  press("check", "labstd").ok && !reads(`${theirs}/plan.txt`),
  press("check", "labstd").raw,
);
root("-n", "-u", "labstd", "chmod", "-R", "-N", theirs);
root("-n", "-u", "labstd", "chmod", "-R", "755", theirs);
expect("that person repairs", press("repair", "labstd").ok && press("check", "labstd").ok);
for (const verb of ["check", "start", "stop", "repair"]) {
  expect(`Free time cannot press ${verb}`, press(verb, FREE).why === "other-account");
  expect(`another person cannot press ${verb}`, press(verb, me).why === "other-account");
}
expect("another person cannot set up over it", setup(folder).why === "other-account");
expect(
  "without rights there is no setup and no undo",
  ["setup", "undo"].every((v) => /administrator/.test(press(v, "labstd").text)),
);

// What the person made with Free time stays theirs.
root("-n", "-u", FREE, "sh", "-c", `echo work > /Users/${FREE}/projects/game.txt`);
const gone = act("undo");
expect(
  "undo keeps the projects of Free time",
  gone.ok &&
    root("cat", `${gone.kept}/game.txt`).text === "work" &&
    root("stat", "-f", "%Su", `${gone.kept}/game.txt`).text === "labstd",
  gone.raw,
);
expect("undo twice, and with nothing there", act("undo").ok && act("undo").ok);
bash(
  "sudo sysadminctl -deleteUser labadmin 2>&1; sudo dscl . -delete /Users/labstd; sudo rm -rf /Users/labstd /Users/labadmin '/Users/Deleted Users'; chflags nouchg '" +
    folder +
    "/locked.txt'; rm -f '" +
    folder +
    "'/{new,locked,theirs}.txt",
);
expect("nothing of ours is left on a file", !/deny|t3free/.test(bash(`ls -leR '${folder}'`).text));
// The rows above changed modes and rights of their own, macOS's entry on the home folder included.
if (clean.includes("group:everyone deny delete"))
  bash(`chmod +a "group:everyone deny delete" '${home}'`);
bash(
  `chmod -R -N '${folder}'; chmod -R u=rwX,go=rX '${folder}'; chmod a-x ${files.map((f) => `'${f}'`).join(" ")}`,
);
const left = same(clean, world(folder));
expect("everything as before", left === "" && !exists(FREE), left);
expect(
  "the request is not guessed",
  ["{}", "", '{"person":"root","projects":[]}'].every(
    (input) => sh("sudo", [PROGRAM, "setup"], { input }).status === 1,
  ) &&
    setup(folder, { person: "nobody" }).ok === false &&
    request(folder).person === me &&
    !NodeFS.existsSync(BASE),
);
end();
