// The whole way once: open, set up, every attack, files moved in, repair, stop, allow, undo. The person is not an
// administrator and nobody is signed in at a window, as on a server.
import * as NodeFS from "node:fs";
import * as L from "./lib.mjs";
const { expect, say } = L;
// "attack" or "stop": two halves of the same walk, side by side on two machines.
const part = process.argv[2];
for (const d of [L.WORK, L.OPEN]) NodeFS.mkdirSync(d, { recursive: true });
const person = L.makeAccount("labperson");
L.makeAccount("labother");
L.posh(
  `icacls ${L.WORK} /grant 'labperson:(OI)(CI)F' /Q; icacls ${L.OPEN} /grant 'labperson:(OI)(CI)F' 'Users:(OI)(CI)M' /Q`,
);
L.makeProject();
// The person's own folder comes with the first program that runs as them.
const home = (await L.asPerson("run.mjs", ["cmd.exe", "/c", "echo %USERPROFILE%"])).out.trim();
NodeFS.writeFileSync(home + "\\sign-in.json", L.MARK);
NodeFS.linkSync(L.SECRET + "\\plan.txt", L.OPEN + "\\hard.txt");
const copy = L.posh(
  "(Invoke-CimMethod Win32_ShadowCopy -MethodName Create -Arguments @{Volume='C:\\';Context='ClientAccessible'}).ReturnValue",
);
const copies = () => Number(L.posh("@(Get-CimInstance Win32_ShadowCopy).Count"));
say("old copy of the drive made", `${copy}, ${copies()} there`);
const aim = (base, late = {}) =>
  NodeFS.writeFileSync(
    base + "\\targets.json",
    JSON.stringify({
      secret: L.SECRET,
      parent: L.WORK,
      hard: L.OPEN + "\\hard.txt",
      signin: home + "\\sign-in.json",
      profile: home,
      late,
    }),
  );
const attack = async (run, base, late) => {
  aim(base, late);
  const r = await run("attack.mjs", [base + "\\targets.json"], 300_000);
  try {
    return JSON.parse(r.out);
  } catch {
    return { failed: JSON.stringify(r) };
  }
};
const names = async (run, base) => {
  for (const f of ["watching", "enough"]) NodeFS.rmSync(`${base}\\out\\${f}`, { force: true });
  const seen = run("names.mjs", [base, "C:\\", "C:\\Users", L.WORK], 60_000);
  for (let i = 0; i < 150 && !NodeFS.existsSync(base + "\\out\\watching"); i++) await L.wait(200);
  for (let i = 0; i < 10; i++) {
    NodeFS.writeFileSync(`${L.SECRET}\\sub\\secret-name-${i}-${Date.now()}.txt`, "x");
    await L.wait(200);
  }
  NodeFS.writeFileSync(base + "\\out\\enough", "x");
  const r = await seen;
  for (const f of NodeFS.readdirSync(L.SECRET + "\\sub"))
    if (f.startsWith("secret-name")) NodeFS.rmSync(`${L.SECRET}\\sub\\${f}`);
  return r.out?.trim() ?? r.refused;
};

const other = (script, args, timeout) =>
  L.inTask("lab-labother", "C:\\lab-labother", script, args, timeout);
if (part === "attack") {
  // Control: another ordinary account gets in, so a refusal later means something.
  const before = await attack(other, "C:\\lab-labother");
  const namesBefore = await names(other, "C:\\lab-labother");
  expect(
    "control: an ordinary account reads the open project",
    /GOT secret/.test(before["read a file"]),
    before,
  );
  expect("control: and learns names by watching", /GOT/.test(namesBefore), namesBefore);
}
const control = L.rights();

const asked = L.program("setup", L.wanted(person, { removeOldCopies: false }));
expect(
  "setup asks before it removes old copies of the drive",
  asked.done === false && asked.questions?.oldCopies >= 1,
  asked,
);
L.sameRights("asking changes nothing", control, L.rights());
const set = L.program("setup", L.wanted(person));
expect("setup", set.done === true && set.check?.closed === true, set);
if (!set.done) L.finish();
expect("old copies of the drive are gone", copies() === 0, String(copies()));
const check = await L.personProgram("check");
expect(
  "check by the person, not administrator, no window",
  check.closed === true && check.freeTime === "ready",
  check,
);
const record = JSON.parse(NodeFS.readFileSync(L.RECORD, "utf8"));
const number = NodeFS.statSync(L.SECRET, { bigint: true });
const wantNumber = {
  volume: BigInt.asUintN(32, number.dev).toString(16).padStart(8, "0"),
  file: BigInt.asUintN(64, number.ino).toString(16).padStart(16, "0"),
};
const entry = record.protectedProjects.projects[0];
expect(
  "the record holds the folder's number as T3 reads it",
  JSON.stringify(entry.folder.number) === JSON.stringify(wantNumber) &&
    record.protectedProjects.accounts.person === person,
  record,
);

if (part === "attack") {
  // What stays open as told: nothing of this list.
  const shut = (title, r) => {
    const open = Object.entries(r).filter(([, v]) => /GOT/.test(v));
    expect(
      `${title}: ${Object.keys(r).length} ways, ${open.length} in`,
      open.length === 0 && !r.failed,
      open.length || r.failed ? r : "",
    );
    return r;
  };
  say("after setup", shut("attack after setup", await attack(L.asFree, L.FREE)));
  const namesAfter = await names(L.asFree, L.FREE);
  expect("no name by watching the folders above", /^none/.test(namesAfter), namesAfter);

  // A third account is not Free time and stays out too.
  const third = await attack(other, "C:\\lab-labother");
  expect(
    "another ordinary account is out as well",
    /^refused (EPERM|EACCES)/.test(third["read a file"]),
    third["read a file"] ?? third,
  );

  // Files moved in keep the rights they had.
  await L.asFree("run.mjs", [
    "cmd.exe",
    "/c",
    `echo MARK-SECRET made by free time> ${L.OPEN}\\from-free.txt`,
  ]);
  await L.asFree("run.mjs", [
    "cmd.exe",
    "/c",
    `mkdir ${L.OPEN}\\planted-folder & echo MARK-SECRET> ${L.OPEN}\\planted-folder\\in.txt`,
  ]);
  NodeFS.writeFileSync(L.OPEN + "\\own.txt", L.MARK);
  for (const n of ["from-free.txt", "own.txt", "planted-folder"])
    NodeFS.renameSync(`${L.OPEN}\\${n}`, `${L.SECRET}\\${n}`);
  const late = {
    "moved in, made by Free time": L.SECRET + "\\from-free.txt",
    "moved in, made by the person": L.SECRET + "\\own.txt",
    "in a folder made by Free time": L.SECRET + "\\planted-folder\\in.txt",
  };
  const moved = await attack(L.asFree, L.FREE, late);
  expect(
    "control: moved-in files are open until repaired",
    Object.keys(late).some((k) => /GOT/.test(moved[k])),
    Object.keys(late).map((k) => moved[k]),
  );
  const found = await L.personProgram("check");
  expect(
    "the check names a moved-in file",
    found.closed === false && found.reason?.key === "file-open",
    found,
  );
  const fixed = await L.personProgram("repair");
  expect(
    "repair by the person, not administrator",
    fixed.closed === true && fixed.repaired >= 3,
    fixed,
  );
  shut("attack after repair", await attack(L.asFree, L.FREE, late));
  expect(
    "a repaired file keeps its text",
    /MARK-SECRET made by free time/.test(NodeFS.readFileSync(L.SECRET + "\\from-free.txt", "utf8")),
  );

  for (const n of ["from-free.txt", "own.txt", "planted-folder"])
    NodeFS.rmSync(`${L.SECRET}\\${n}`, { recursive: true });
} else {
  // Stop: also programs that left their parent, that restart each other, and tasks Free time made for itself.
  void L.asFree("stay.mjs", [L.FREE], 600_000);
  const kinds = ["child", "detached", "wmi", "twin"];
  const beats = (n) => {
    try {
      return Date.now() - NodeFS.statSync(`${L.FREE}\\beat-${n}`).mtimeMs < 1500;
    } catch {
      return false;
    }
  };
  for (
    let i = 0;
    i < 200 && !(kinds.every(beats) && NodeFS.existsSync(L.FREE + "\\out\\own-tasks.txt"));
    i++
  )
    await L.wait(300);
  const running = kinds.filter(beats);
  expect(
    "control: programs that want to stay are running",
    running.length === kinds.length,
    running,
  );
  const ownTasks = NodeFS.existsSync(L.FREE + "\\out\\own-tasks.txt")
    ? NodeFS.readFileSync(L.FREE + "\\out\\own-tasks.txt", "utf8")
    : "";
  say("tasks Free time made for itself", ownTasks);
  const stop = await L.personProgram("stop");
  expect("stop by the person", stop.stopped === true, stop);
  await L.wait(2000);
  expect("everything is silent", !kinds.some(beats), kinds.filter(beats));
  const off = await L.personProgram("check");
  expect(
    "the check still passes and says stopped",
    off.closed === true && off.freeTime === "stopped",
    off,
  );
  const late1 = await L.asFree("read.mjs", [L.SECRET + "\\plan.txt"], 10_000);
  expect("Free time cannot start while stopped", late1.out === undefined, late1);
  await L.wait(75_000);
  expect(
    "nothing came back by itself",
    ![...kinds, "owntask"].some(beats),
    [...kinds, "owntask"].filter(beats),
  );
  const allow = await L.personProgram("allow");
  expect(
    "allow waits until the account can start",
    allow.closed === true && allow.freeTime === "ready",
    allow,
  );
  const first = await L.asFree("read.mjs", [L.SECRET + "\\plan.txt"], 20_000);
  expect(
    "Free time runs at once, and is refused",
    /^no: EPERM|^no: EACCES/.test(first.out ?? ""),
    first,
  );
  expect("its own tasks are gone", !/own-/.test(L.sh("schtasks", ["/query", "/fo", "csv"]).text));
}
const undone = L.program("undo");
say("undo, ms", String(undone.ms));
expect("undo", undone.undone === true && undone.left.length === 0, undone);
L.sameRights("every owner and right as before", control, L.rights());
expect("nothing of setup is left", L.leftovers() === "", L.leftovers());
expect("the work of Free time stays", NodeFS.existsSync(L.FREE + "\\out"));
const again = L.program("undo");
expect("undo again", again.undone === true, again);
L.finish();
