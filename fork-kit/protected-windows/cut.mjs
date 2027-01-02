// Setup and undo, each killed at every step it says it is in, and in the middle of the long ones. After a cut nothing may say
// "closed"; the same action again must finish the work.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as L from "./lib.mjs";
const { expect, say } = L;
// "cut.mjs setup 1/2": one share of the cuts, so that the shares can run side by side. Together they are all of them.
const [, , what, share = "1/1", count] = process.argv;
const [part, parts] = share.split("/").map(Number);
const mine = (all) => all.filter((_, i) => i % parts === part - 1);
NodeFS.mkdirSync(L.WORK, { recursive: true });
const person = L.makeAccount("labperson");
L.posh(`icacls ${L.WORK} /grant 'labperson:(OI)(CI)F' /Q`);
L.makeProject(Number(count ?? 3000));
await L.asPerson("run.mjs", ["cmd.exe", "/c", "ver"]);
const before = L.rights();
const wanted = L.wanted(person);
const whole = L.program("setup", wanted);
expect(
  "setup and undo without a cut",
  whole.done === true && L.program("undo").undone === true,
  whole.done ? "" : whole,
);
if (!whole.done) L.finish();
L.sameRights("every owner and right as before", before, L.rights());

/** Kills the program `after` ms into the step. True when it got there. */
const cut = (action, step, after) =>
  new Promise((done) => {
    const child = NodeChildProcess.spawn("powershell.exe", L.programArgs(action, wanted), {
      stdio: ["ignore", "ignore", "pipe"],
    });
    let seen = "";
    let reached = false;
    child.stderr.on("data", (d) => {
      seen += d;
      if (reached || !seen.split(/\r?\n/).includes("step " + step)) return;
      reached = true;
      setTimeout(
        () => NodeChildProcess.spawnSync("taskkill", ["/F", "/T", "/PID", String(child.pid)]),
        after,
      );
    });
    child.on("close", () => done(reached));
  });
const points = (steps) => steps.flatMap(([step, ...times]) => times.map((after) => [step, after]));
const setupPoints = points([
  ["note", 0],
  ["save", 0, 150],
  ["account", 0, 400, 900],
  ["close", 0, 150, 500],
  ["above", 0],
  ["free folder", 0],
  ["tasks", 0, 700, 1500],
  ["check", 0, 800],
  ["record", 0, 20],
]);
const undoPoints = points([
  ["quiet", 0],
  ["rights", 0, 150, 600],
  ["above", 0],
  ["tasks", 0, 500],
  ["account", 0, 600],
  ["record", 0, 15, 40],
]);

if (what === "setup") {
  for (const [step, after] of mine(setupPoints)) {
    const at = `setup cut ${after} ms into '${step}'`;
    if (!(await cut("setup", step, after))) expect(at, false, "never got there");
    const half = L.program("check");
    const finished = half.closed === true && NodeFS.existsSync(L.RECORD);
    // The last cut may come after the last write; then it is really finished.
    expect(
      `${at}: says not finished`,
      half.closed === false || (finished && step === "record"),
      half.reason ?? half,
    );
  }
  const set = L.program("setup", wanted);
  expect("setup again finishes", set.done === true && set.check?.closed === true, set);
  say("setup after all cuts, ms", String(set.ms));
  await L.freeIsOut("Free time is out", L.SECRET + "\\plan.txt");
  const twice = L.program("setup", wanted);
  expect("setup once more on a finished one", twice.done === true, twice);
  const check = await L.personProgram("check");
  expect("check by the person", check.closed === true, check);
  say("check, ms", String(check.ms));
  // Undo right after a cut setup, without finishing it first.
  await cut("setup", "close", 200);
  const undone = L.program("undo");
  expect("undo of a cut setup", undone.undone === true && undone.left.length === 0, undone);
  say("undo, ms", String(undone.ms));
} else {
  for (const [step, after] of mine(undoPoints)) {
    const at = `undo cut ${after} ms into '${step}'`;
    const set = L.program("setup", wanted);
    if (!set.done) expect(at + ": set up", false, set);
    if (!(await cut("undo", step, after))) expect(at, false, "never got there");
    const half = L.program("check");
    expect(`${at}: never says closed`, half.closed === false, half.reason ?? half);
    const blocked = L.program("setup", wanted);
    expect(
      `${at}: setup does not go over it`,
      blocked.done === true || /Undo again/.test(blocked.notPossible ?? ""),
      blocked.notPossible ?? "set up anew",
    );
    const undone = L.program("undo");
    expect(
      `${at}: undo again finishes`,
      undone.undone === true && undone.left.length === 0,
      undone,
    );
  }
}
L.sameRights("every owner and right as before", before, L.rights());
expect("nothing of setup is left", L.leftovers() === "", L.leftovers());
L.finish();
