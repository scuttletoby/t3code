// usage: cost.mjs <files>. How long each action takes, and when the account is shut out.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";

import {
  act,
  bash,
  end,
  expect,
  FREE,
  MARK,
  press,
  PROGRAM,
  reads,
  request,
  say,
  setup,
  table,
  wait,
} from "./lib.mjs";

const count = Number(process.argv[2]);
const dir = "/Users/Shared/lab-big/big";
for (let i = 0; i < count; i++) {
  if (i < 300) NodeFS.mkdirSync(`${dir}/d${i}`, { recursive: true });
  NodeFS.writeFileSync(`${dir}/d${i % 300}/f${i}.txt`, MARK);
}
const rows = [];
const row = (what, r) => {
  rows.push([what, `${r.took} ms`, r.why ?? "ok", reads(`${dir}/d0/f0.txt`) ? "READS" : "refused"]);
  return r;
};
expect("first setup", row("setup, the account is new", setup(dir)).ok);
for (const n of [1, 2]) expect("check", row(`check ${n}`, act("check")).ok);
expect("check by the button", row("check by the button, as the person", press("check")).ok);
// One file moved in, a hard link kept outside: how long is it open once the repair begins?
NodeFS.writeFileSync("/Users/Shared/moved.txt", MARK);
NodeFS.linkSync("/Users/Shared/moved.txt", "/Users/Shared/kept.txt");
NodeFS.renameSync("/Users/Shared/moved.txt", `${dir}/d7/moved.txt`);
expect("the moved file is open until the repair", reads("/Users/Shared/kept.txt"));
const began = performance.now();
const repair = NodeChildProcess.spawn("sudo", [PROGRAM, "repair"], { stdio: "ignore" });
const finished = new Promise((done) => repair.on("exit", done));
let shut;
while (shut === undefined && performance.now() - began < 60_000) {
  if (reads("/Users/Shared/kept.txt")) await wait(5);
  else shut = Math.round(performance.now() - began);
}
await finished;
rows.push(["one moved-in file, from the repair's start until it is closed", `${shut} ms`, "", ""]);
rows.push(["that whole repair", `${Math.round(performance.now() - began)} ms`, "", ""]);
expect("closed after it", act("check").ok && !reads("/Users/Shared/kept.txt"));
bash(`chmod -R -N '${dir}'; chmod -R 755 '${dir}'`);
expect(
  "repair after all rights were reset",
  row("repair after all rights were reset", act("repair")).ok,
);
expect("undo", row("undo", act("undo")).ok);
// Killed in the middle of the files, not between two steps.
const half = NodeChildProcess.spawn("sudo", [PROGRAM, "setup"], {
  stdio: ["pipe", "ignore", "ignore"],
});
half.stdin.end(JSON.stringify(request(dir)));
const ours = () =>
  Number(bash(`for i in 1 100 200 299; do ls -led '${dir}'/d$i; done | grep -c ${FREE}`).text);
for (let i = 0; i < 2000 && ours() < 1; i++) await wait(5);
bash(`sudo pkill -KILL -x t3-protected`);
await wait(200);
const cut = act("check");
rows.push([
  "killed in the middle of the files",
  "",
  cut.why,
  reads(`${dir}/d0/f0.txt`) ? "READS" : "refused",
]);
expect("killed in the middle: not closed by its own word", !cut.ok);
expect("setup again finishes", row("setup again", setup(dir)).ok && act("check").ok);
const timed = act("repair", { env: { LAB_TIMES: "1" } });
say(
  "where a repair spends its time",
  timed.raw
    .split("\n")
    .filter((l) => l.startsWith("at "))
    .join("; "),
);
act("undo");
table([`${count} files`, "time", "says", "the account"], rows);
end();
