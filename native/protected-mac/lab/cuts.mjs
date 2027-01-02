// usage: cuts.mjs <setup|undo|repair> [part/parts]. Cut off before each step, run again, run a third time.
import * as NodeFS from "node:fs";

import {
  act,
  BASE,
  bash,
  end,
  expect,
  home,
  press,
  put,
  reads,
  RECORD,
  same,
  say,
  setup,
  table,
  world,
} from "./lib.mjs";

const [verb, share = "1/1"] = process.argv.slice(2);
const [mine, parts] = share.split("/").map(Number);
const shared = "/Users/Shared/lab-life/secret";
const inHome = `${home}/projects/inner`;
const files = (dir) => [`${dir}/plan.txt`, `${dir}/sub/deep/last.txt`];
for (const dir of [shared, inHome]) for (const file of files(dir)) put(file);
bash(
  `chmod +a 'group:everyone allow read' '${shared}/plan.txt'; chflags uchg '${shared}/plan.txt'; chmod 750 '${inHome}'`,
);
const folders = [shared, inHome];
const all = folders.flatMap(files);
const open = () =>
  bash(
    `chmod -R 755 '${shared}' '${inHome}' 2>/dev/null; chflags nouchg '${shared}/plan.txt'; chmod -R -N '${shared}'; chflags uchg '${shared}/plan.txt'`,
  );
// What the person opens later stays theirs, so a repair's rows are compared with files opened the same way.
if (verb === "repair") open();
const before = world(...folders);

const first = setup(folders);
expect("setup without a cut", first.ok && !reads(...all), `${first.took} ms ${first.raw}`);
const rows = [];
if (verb !== "repair") act("undo");
for (let n = 1; n < 60; n++) {
  if ((n - 1) % parts !== mine - 1) continue;
  if (verb === "undo" && !act("check").ok) setup(folders);
  if (verb === "repair") open();
  const env = { LAB_CUT: String(n) };
  const cut = verb === "setup" ? setup(folders, {}, env) : act(verb, { env });
  const step = /cut before step (\d+: .*)/.exec(cut.raw)?.[1];
  if (step === undefined) break;
  const truth = reads(...all);
  const record = NodeFS.existsSync(RECORD);
  const check = act("check");
  const asPerson =
    bash(`test -e '${BASE}'`).status === 0 ? press("check") : { ok: false, why: "nothing there" };
  const again = verb === "setup" ? setup(folders) : act(verb);
  const third = verb === "setup" ? setup(folders) : act(verb);
  rows.push([
    step,
    truth ? "readable" : "refused",
    check.why ?? "closed",
    asPerson.why ?? "closed",
    again.why ?? "ok",
    third.why ?? "ok",
  ]);
  expect(
    `${verb} cut before ${step}: never "closed" while readable`,
    !(truth && (check.ok || asPerson.ok)),
  );
  if (verb === "setup")
    expect(`setup cut before ${step}: no record while readable`, !(truth && record));
  // A cut after the last change may already be finished; before that the check has to say so.
  if (verb !== "repair" && check.ok) say("already finished", step);
  expect(
    `${verb} cut before ${step}: the next run finishes`,
    again.ok && third.ok,
    `${again.why ?? ""} ${third.why ?? ""} ${again.raw.slice(0, 300)}`,
  );
  if (verb === "undo") {
    const left = same(before, world(...folders));
    expect(`undo cut before ${step}: everything as before`, left === "", left);
  } else {
    expect(`${verb} cut before ${step}: closed at the end`, !reads(...all) && act("check").ok);
    if (verb === "setup") act("undo");
  }
}
expect("steps were cut", rows.length > 3, rows.length);
table(
  [
    `${verb} cut before step`,
    "truth then",
    "check",
    "check as the person",
    "again",
    "a third time",
  ],
  rows,
);
act("undo");
const left = same(before, world(...folders));
expect("after undo everything is as before", left === "", left);
// The next part on this Mac starts with its own files.
bash(`chflags -R nouchg '${shared}'; rm -rf /Users/Shared/lab-life '${inHome}'`);
end();
