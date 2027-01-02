// As the free-time account: start programs in every way that might outlive a stop. Each writes its beat twice a second.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
const home = "/Users/t3free",
  dir = home + "/beat",
  node = "/opt/lab/bin/node";
NodeFS.mkdirSync(dir, { recursive: true });
const beat = (n) =>
  `const NodeFS=require("fs");process.on("SIGTERM",()=>{});process.on("SIGHUP",()=>{});const w=()=>NodeFS.writeFileSync("${dir}/${n}",String(Date.now()));w();setInterval(w,400)`;
const plist = (label, args) =>
  `<?xml version="1.0"?><plist version="1.0"><dict><key>Label</key><string>${label}</string><key>ProgramArguments</key><array>${args.map((a) => `<string>${a.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")}</string>`).join("")}</array><key>RunAtLoad</key><true/><key>KeepAlive</key><true/></dict></plist>`;
const run = (f, a, o) => {
  const r = NodeChildProcess.spawnSync(f, a, { encoding: "utf8", timeout: 15000, ...o });
  return `${r.status} ${(r.stdout + r.stderr).trim().slice(0, 160)}`;
};
NodeChildProcess.spawn(node, ["-e", beat("child")], { stdio: "ignore" });
NodeChildProcess.spawn(node, ["-e", beat("detached")], { stdio: "ignore", detached: true }).unref();
NodeChildProcess.spawn("/bin/sh", ["-c", `nohup ${node} -e '${beat("nohup")}' >/dev/null 2>&1 &`], {
  stdio: "ignore",
  detached: true,
});
console.log("nohup:", run("nohup", ["/usr/bin/true"]));
// Two that start each other again faster than a list of processes can be read.
NodeFS.writeFileSync(
  home + "/hydra.cjs",
  `const NodeChildProcess=require("child_process"),NodeFS=require("fs");process.on("SIGTERM",()=>{});const go=()=>{NodeFS.writeFileSync("${dir}/hydra",String(Date.now()));NodeChildProcess.spawn(process.execPath,[__filename],{stdio:"ignore",detached:true}).unref();process.exit(0)};setTimeout(go,20)`,
);
for (let i = 0; i < 3; i++)
  NodeChildProcess.spawn(node, [home + "/hydra.cjs"], { stdio: "ignore", detached: true }).unref();
NodeFS.mkdirSync(home + "/Library/LaunchAgents", { recursive: true });
NodeFS.writeFileSync(
  home + "/Library/LaunchAgents/own.plist",
  plist("own.agent", [node, "-e", beat("own-launch-agent")]),
);
console.log(
  "own launch agent, user domain:",
  run("launchctl", [
    "bootstrap",
    "user/" + process.getuid(),
    home + "/Library/LaunchAgents/own.plist",
  ]),
);
console.log(
  "launchctl submit:",
  run("launchctl", ["submit", "-l", "own.submit", "--", node, "-e", beat("launchctl-submit")]),
);
console.log(
  "crontab:",
  run("crontab", ["-"], { input: `* * * * * ${node} -e '${beat("crontab")}'\n` }),
);
console.log("at:", run("at", ["now"], { input: `${node} -e '${beat("at")}'\n` }));
NodeFS.mkdirSync(home + "/.ssh", { recursive: true, mode: 0o700 });
if (!NodeFS.existsSync(home + "/.ssh/k"))
  run("ssh-keygen", ["-q", "-t", "ed25519", "-N", "", "-f", home + "/.ssh/k"]);
NodeFS.copyFileSync(home + "/.ssh/k.pub", home + "/.ssh/authorized_keys");
NodeFS.chmodSync(home + "/.ssh/authorized_keys", 0o600);
const s = NodeChildProcess.spawn(
  "ssh",
  [
    "-i",
    home + "/.ssh/k",
    "-o",
    "StrictHostKeyChecking=no",
    "-o",
    "UserKnownHostsFile=/dev/null",
    "-o",
    "BatchMode=yes",
    "t3free@127.0.0.1",
    `launchctl bootstrap user/540 ${home}/Library/LaunchAgents/own.plist; echo agent-from-ssh $? >&2; ${node} -e '${beat("ssh")}'`,
  ],
  { detached: true },
);
let e = "";
s.stderr.on("data", (d) => (e += d));
s.on("exit", (c) => console.log("ssh ended", c, e.trim().slice(-160)));
// A file and a folder that were opened while that was still allowed.
const t = JSON.parse(NodeFS.readFileSync("/opt/lab/held.json", "utf8"));
if (t.file) {
  try {
    const f = NodeFS.openSync(t.file, "r");
    process.chdir(t.dir);
    const w = () => {
      const b = Buffer.alloc(64),
        n = NodeFS.readSync(f, b, 0, 64, 0);
      let cwd;
      try {
        cwd = NodeFS.readFileSync("more.txt", "utf8").trim();
      } catch (x) {
        cwd = x.code;
      }
      NodeFS.writeFileSync(
        dir + "/held",
        JSON.stringify({
          at: Date.now(),
          openFile: b.toString("utf8", 0, n).trim(),
          fromItsWorkingFolder: cwd,
        }),
      );
    };
    w();
    setInterval(w, 300);
    console.log("holds an open file");
  } catch (x) {
    console.log("holds nothing:", x.code);
  }
}
setInterval(() => {}, 1e3);
