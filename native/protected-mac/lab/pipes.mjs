// A real second account takes the names T3 listens on while T3 is down: the desktop app's socket and the
// token helper's. Runs from the checkout (the real `t3`), not from /opt/lab. What may arrive there is the
// random question and nothing else, and each has to say why it stops.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeURL from "node:url";

import {
  bash,
  end,
  expect,
  home,
  makeAccount,
  me,
  must,
  PLAIN,
  root,
  say,
  sh,
  table,
  wait,
} from "./lib.mjs";

const repo = NodeURL.fileURLToPath(new URL("../../..", import.meta.url));
const { resolveDesktopAppControlAddress, appPipeKey, newPipeKey } = await import(
  `${repo}packages/shared/src/desktopAppControl.ts`
);
const bin = `${repo}apps/server/src/bin.ts`;
const project = `${home}/made-up-project-name`;
const baseDir = `${home}/t3-lab`;
NodeFS.mkdirSync(project, { recursive: true });
makeAccount(PLAIN, 561);
const uid = process.getuid();
const at = (tempDir) =>
  resolveDesktopAppControlAddress({
    stateDir: `${baseDir}/userdata`,
    platform: "darwin",
    tempDir,
    userId: uid,
    joinPath: (...p) => p.join("/"),
  });
// T3 ran here once, so it has its key. Now it is down.
NodeFS.mkdirSync(`${baseDir}/userdata`, { recursive: true });
await appPipeKey({
  stateDir: `${baseDir}/userdata`,
  userId: uid,
  onReclaimError: (error) => {
    throw error;
  },
});

/** The second account listens on `address`, notes every byte, and answers in one of four ways. */
const listen = async (address, how) => {
  const log = `/private/tmp/heard-${Math.random().toString(36).slice(2)}`;
  const answers = {
    "a made-up proof": `c.write("t3-proof "+"0".repeat(64)+"\\n")`,
    "the question sent back": "c.write(d)",
    "an app's answer": `c.write(JSON.stringify({version:1,ok:true,token:"theirs"})+"\\n")`,
    "hangs up": "c.end()",
  };
  const code = `const NodeFS=require("fs"),p=${JSON.stringify(address)};process.umask(0);NodeFS.mkdirSync(require("path").dirname(p),{recursive:true});NodeFS.writeFileSync(${JSON.stringify(log)},"");require("net").createServer(c=>{c.on("error",()=>{});c.on("data",d=>{NodeFS.appendFileSync(${JSON.stringify(log)},d);${answers[how]}})}).listen(p,()=>console.log("LISTENS"))`;
  const child = NodeChildProcess.spawn(
    "sudo",
    ["-n", "-u", PLAIN, "/opt/lab/bin/node", "-e", code],
    {
      stdio: ["ignore", "pipe", "pipe"],
      cwd: "/",
    },
  );
  let said = "";
  for (const stream of [child.stdout, child.stderr]) stream.on("data", (d) => (said += d));
  for (let i = 0; i < 50 && !said.includes("LISTENS") && child.exitCode === null; i++)
    await wait(100);
  return {
    ready: said.includes("LISTENS"),
    said,
    heard: () => NodeFS.readFileSync(log, "utf8"),
    stop: () => root("pkill", "-KILL", "-u", PLAIN),
  };
};
const question = /^t3-prove [a-f0-9]{64}\n$/;
const t3 = (args, temp) =>
  sh("/opt/lab/bin/node", [bin, ...args], {
    timeout: 60_000,
    cwd: project,
    env: { HOME: home, PATH: "/usr/bin:/bin", TMPDIR: temp },
  });
const rows = [];

// 1. Where a Mac with a window puts it: the person's own temporary folder.
const own = at(must(sh("getconf", ["DARWIN_USER_TEMP_DIR"])).text.replace(/\/$/, ""));
const blocked = await listen(own.address, "a made-up proof");
expect(
  "the account cannot take the name in the person's temporary folder",
  !blocked.ready,
  blocked.said,
);
blocked.stop();

// 2. Where a T3 without that variable puts it: /tmp, where everybody may make the folder first.
const loose = at("/tmp");
const first = await listen(loose.address, "an app's answer");
expect(
  "in /tmp it can take the name first",
  first.ready && NodeFS.statSync(loose.directory).uid === 561,
  first.said,
);
const early = t3(["app", project, "--base-dir", baseDir], "/tmp");
rows.push([
  "t3 app",
  "the whole folder in /tmp",
  JSON.stringify(first.heard()),
  `${early.ms} ms`,
  early.text,
]);
expect(
  "t3 app sends nothing into another account's folder",
  early.status !== 0 && first.heard() === "",
  early.text,
);
expect("and says why", /not private or owned by this user/.test(early.text), early.text);
first.stop();
root("rm", "-rf", loose.directory);

// 3. Behind that check too: the other account's live socket put under the right name in the person's own folder.
for (const how of ["a made-up proof", "the question sent back", "an app's answer", "hangs up"]) {
  const taken = await listen("/private/tmp/lab-taken/s", how);
  NodeFS.mkdirSync(loose.directory, { recursive: true, mode: 0o700 });
  must(root("mv", "/private/tmp/lab-taken/s", loose.address));
  const app = t3(["app", project, "--base-dir", baseDir], "/tmp");
  rows.push(["t3 app", how, JSON.stringify(taken.heard()), `${app.ms} ms`, app.text]);
  expect(
    `t3 app, ${how}: only the question`,
    taken.ready && app.status !== 0 && question.test(taken.heard()),
    taken.heard(),
  );
  expect(`t3 app, ${how}: says why`, /not this T3 Code/.test(app.text), app.text);
  taken.stop();
  root("rm", "-rf", loose.directory, "/private/tmp/lab-taken");

  const name = "/private/tmp/t3-token-lab/s";
  const token = await listen(name, how);
  const helper = t3(
    [
      "__managed-chatgpt-token",
      name,
      "codex",
      "made-up-project-name",
      "0".repeat(64),
      newPipeKey(),
    ],
    "/tmp",
  );
  rows.push(["token helper", how, JSON.stringify(token.heard()), `${helper.ms} ms`, helper.text]);
  expect(
    `token helper, ${how}: only the question`,
    token.ready && helper.status !== 0 && question.test(token.heard()) && helper.out === "",
    token.heard(),
  );
  expect(`token helper, ${how}: says why`, /not this T3 Code/.test(helper.text), helper.text);
  token.stop();
  root("rm", "-rf", "/private/tmp/t3-token-lab");
}
// Without the proof, the same listener hears the project's path: an app that never made a key.
NodeFS.rmSync(`${baseDir}/userdata/pipe-key`);
const bare = await listen("/private/tmp/lab-taken/s", "hangs up");
NodeFS.mkdirSync(loose.directory, { recursive: true, mode: 0o700 });
must(root("mv", "/private/tmp/lab-taken/s", loose.address));
t3(["app", project, "--base-dir", baseDir], "/tmp");
expect(
  "control: without T3's key the listener hears the path",
  bare.heard().includes("made-up-project-name"),
  bare.heard(),
);
bare.stop();
table(["who", "the listener", "what it heard", "time", "what T3 says"], rows);
say("person", me);
bash(`rm -rf '${loose.directory}'`);
end();
