// The way of a Mac with a window: no sudo, macOS's own administrator question. Nobody can click here, so macOS is
// told to answer it: yes. That the person sees exactly one question stays a look on a real Mac.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";

import {
  act,
  BASE,
  bash,
  end,
  exists,
  expect,
  FREE,
  home,
  MARK,
  PROGRAM,
  put,
  reads,
  request,
  same,
  sh,
  wait,
  world,
} from "./lib.mjs";

const folder = `${home}/projects/it's Zoë "x" $HOME`;
put(`${folder}/plan.txt`);
const clean = world(folder);
const said = (r) => {
  try {
    return { ...JSON.parse(r.out), raw: r.text };
  } catch {
    return { raw: r.text };
  }
};
const ask = (verb, input = "") => said(sh(PROGRAM, [verb], { input }));
const rule = (name) =>
  bash(`sudo security authorizationdb write system.privilege.admin ${name} 2>&1`).text;
const old = bash("sudo security authorizationdb read system.privilege.admin 2>/dev/null").out;
const wanted = JSON.stringify(request(folder));

// Left as it is, the question waits. Escape is the person's no.
NodeFS.writeFileSync("/tmp/request.json", wanted);
const open = NodeChildProcess.spawn(PROGRAM, ["setup", "/tmp/request.json"]);
let out = "";
open.stdout.on("data", (d) => (out += d));
const closed = new Promise((done) => open.on("exit", () => done(true)));
await wait(5000);
const untouched = () => !exists(FREE) && !NodeFS.existsSync(BASE);
expect("nothing changes while the question is open", open.exitCode === null && untouched(), out);
let ended = false;
for (let i = 0; i < 5 && !ended; i++) {
  bash(`osascript -e 'tell application "System Events" to key code 53'`, { timeout: 5000 });
  ended = await Promise.race([closed, wait(2000)]);
}
expect(
  "a no is told and changes nothing",
  /"declined":true/.test(out) && untouched(),
  out || "still open",
);
expect("and the request is not left behind", bash('ls "$TMPDIR" | grep t3-protected-').text === "");
if (!ended) bash("killall osascript SecurityAgent; sudo killall SecurityAgent");
rule("allow");
const yes = ask("setup", wanted);
expect(
  "a yes sets up",
  yes.ok === true && yes.closed === true && !reads(`${folder}/plan.txt`),
  yes.raw,
);
const again = ask("setup", JSON.stringify(request(folder, { removeRestorePoints: false })));
expect(
  "a refusal comes back through the question",
  again.reason?.key === "restore-points",
  again.raw,
);
const undone = ask("undo");
expect("undo the same way", undone.ok === true && !exists(FREE), undone.raw);
const left = same(clean, world(folder));
expect(
  "everything as before",
  left === "" && NodeFS.readFileSync(`${folder}/plan.txt`, "utf8").includes(MARK),
  left,
);
NodeFS.writeFileSync("/tmp/admin.plist", old);
bash("sudo security authorizationdb write system.privilege.admin < /tmp/admin.plist");
act("undo");
end();
