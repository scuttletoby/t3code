// What setup leaves on the computer, and what happens when it runs again, stops half-way or meets an old one.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { close, install, lab, open, output, resolved, runtime, say, sh, srt, srtWin, timed, wait } from "./lab.mjs";

const node = process.execPath;
const ps = (command) => sh("powershell.exe", ["-NoProfile", "-Command", command]).text;
const project = path.join(lab, "project");
const canary = "C:\\lab-canary";
const profileCanary = path.join(os.homedir(), "lab-canary");
if (process.argv[2] === "host") {
  // A stand-in for T3 that is killed while its agent works.
  await open({ write: [project] });
  const child = await import("./lab.mjs").then((l) => l.start(true, node, ["-e", `setInterval(()=>require("fs").writeFileSync(${JSON.stringify(path.join(project, "beat.txt"))},String(Date.now())),300)`], { cwd: project, bridge: false }));
  console.log("agent " + child.pid);
  await wait(1e6);
}
for (const dir of [project, canary, profileCanary]) fs.mkdirSync(dir, { recursive: true });
fs.writeFileSync(path.join(project, "a.txt"), "a");
const sddl = (dir) => ps(`(Get-Acl '${dir}').Sddl`);
const snapshot = () => ({
  accounts: ps("(Get-LocalUser | % Name) -join ','"),
  groups: ps("(Get-LocalGroup | ? Name -match 'sandbox|srt' | % Name) -join ','"),
  profiles: fs.readdirSync("C:\\Users").join(","),
  registry: sh("reg", ["query", "HKLM\\SOFTWARE\\sandbox-runtime", "/s"]).text.replace(/REG_BINARY\s+\S+/g, "REG_BINARY ...").slice(0, 900),
  filters: ps(`netsh wfp show filters file=C:\\folder-lab\\wfp.xml | Out-Null; ([regex]::Matches((Get-Content -Raw C:\\folder-lab\\wfp.xml),'(?i)<name>[^<]*(srt|sandbox)[^<]*</name>') | % Value) -join ','`),
  programData: fs.existsSync("C:\\ProgramData\\sandbox-runtime"),
  localAppData: fs.existsSync(path.join(process.env.LOCALAPPDATA, "sandbox-runtime")) ? fs.readdirSync(path.join(process.env.LOCALAPPDATA, "sandbox-runtime")).join(",") : "none",
  project: sddl(project),
  file: sddl(path.join(project, "a.txt")),
  canary: sddl(canary),
  profile: sddl(os.homedir()),
  drive: sddl("C:\\"),
});
/** What T3 would do before every start: the limit has to refuse, not only be switched on. */
async function proof() {
  const code = `const fs=require("fs"),r={};for(const [k,f] of Object.entries(${JSON.stringify({ inside: path.join(project, "proof.txt"), beside: path.join(canary, "proof.txt"), profile: path.join(profileCanary, "proof.txt") })}))try{fs.writeFileSync(f,"x");fs.rmSync(f);r[k]="written"}catch(e){r[k]=e.code}r.user=require("os").userInfo().username;console.log(JSON.stringify(r))`;
  const r = await output(true, node, ["-e", code], { cwd: project, limit: 30000 });
  return `${r.ms} ms ${r.text.slice(0, 600)}`;
}
async function tryOpen(title) {
  const [ms, result] = await timed(() => open({ write: [project] }).then(() => "opened", (e) => `REFUSED ${e.code ?? ""} ${String(e.message).slice(0, 350)}`));
  say(title, `${result} (${ms} ms)`);
  if (result === "opened") say("  proof", await proof().catch((e) => String(e.message).slice(0, 400)));
  await close().catch((e) => say("  close", String(e).slice(0, 200)));
  return result === "opened";
}
const attempt = async (title, work) => {
  const [ms, r] = await timed(() => Promise.resolve().then(work).then((v) => v ?? "ok", (e) => `FAILED ${e.code ?? ""} ${String(e.message).slice(0, 350)}`));
  say(title, `${typeof r === "string" ? r : JSON.stringify(r).slice(0, 400)} (${ms} ms)`);
};
const uninstall = () => attempt("uninstall", () => JSON.stringify(srt.uninstallWindowsSandbox({ srtWin: resolved })));
const status = () => say("  user status", srtWin("user", "status").text.replaceAll(/\s+/g, " ").slice(0, 700));

const part = process.argv[2] ?? "life";
const cleanSetup = () => attempt("setup", async () => void (await install()));
const before = snapshot();
if (part === "life") {
say("help", srtWin("--help").text.slice(0, 2500));
say("wfp help", srtWin("wfp", "--help").text.slice(0, 900));
say("before", before);
await tryOpen("open without any setup");
await attempt("setup", async () => void (await install()));
await tryOpen("open after setup");
await attempt("setup again", async () => void (await install()));
await tryOpen("open after setup ran twice");
const during = snapshot();
for (const key of Object.keys(before)) if (during[key] !== before[key]) say("changed by setup and use: " + key, `${before[key]}  ->  ${during[key]}`);

// T3 dies while the agent works.
const host = cp.spawn(node, [path.join(runtime, "lab", "setup.mjs"), "host"], { stdio: ["ignore", "pipe", "inherit"] });
await new Promise((resolve) => host.stdout.once("data", resolve));
await wait(4000);
const beat = () => Number(fs.readFileSync(path.join(project, "beat.txt"), "utf8"));
say("agent alive before the host is killed", Date.now() - beat() < 1500);
await attempt("uninstall while an agent works", () => JSON.stringify(srt.uninstallWindowsSandbox({ srtWin: resolved })));
sh("taskkill", ["/f", "/pid", String(host.pid)]);
await wait(4000);
say("agent alive after the host is killed", Date.now() - beat() < 1500);
await tryOpen("open after the host was killed");

}
// Things that go wrong on a real computer.
if (part === "broken") {
await cleanSetup();
ps("Set-LocalUser srt-sandbox -Password (ConvertTo-SecureString 'Lab-Changed-9!x' -AsPlainText -Force)");
await tryOpen("open after someone changed the account's password");
await attempt("setup", async () => void (await install()));
await tryOpen("open after that setup");
await attempt("setup with force", async () => void (await install({ force: true })));
await tryOpen("open after the forced setup");
await uninstall();
await cleanSetup();
await tryOpen("open after remove and setup");
ps("Disable-LocalUser srt-sandbox");
await tryOpen("open with the account disabled");
await attempt("setup", async () => void (await install()));
await tryOpen("open after that setup");
sh("net", ["user", "srt-sandbox", "/delete"]);
await tryOpen("open with the account removed");
await attempt("setup", async () => void (await install()));
await tryOpen("open after that setup");
say("  permissions of the project now", sddl(project));
say("wfp uninstall", srtWin("wfp", "uninstall").text.slice(0, 400));
await tryOpen("open with the firewall rule removed");
await attempt("setup", async () => void (await install()));
await tryOpen("open after that setup");
ps("Stop-Service seclogon -Force; Set-Service seclogon -StartupType Disabled");
await tryOpen("open with the Secondary Logon service switched off");
ps("Set-Service seclogon -StartupType Manual");

}
// Setup cut off at different moments.
if (part === "cut") {
for (const ms of [60, 150, 300, 600, 1200]) {
  const child = cp.spawn(resolved.exe, [...resolved.prependArgs, "install"], { stdio: "ignore" });
  const ended = new Promise((resolve) => child.once("exit", resolve));
  await wait(ms);
  const alive = child.exitCode === null;
  sh("taskkill", ["/t", "/f", "/im", path.basename(resolved.exe)]);
  await ended;
  say(`setup cut off after ${ms} ms`, `was still running: ${alive}`);
  status();
  await tryOpen("  open then");
  await attempt("  setup again", async () => void (await install()));
  await tryOpen("  open after that");
  await uninstall();
}

}
// An older release was installed before.
if (part === "old") {
const old = "C:\\lab-old\\node_modules\\@anthropic-ai\\sandbox-runtime";
if (fs.existsSync(old)) {
  const older = await import("file:///" + path.join(old, "dist", "index.js").replaceAll("\\", "/"));
  await attempt("setup by the older release", async () => void (await older.installWindowsSandboxAsync({ skipProfileGrant: true, srtWin: { exe: older.VENDORED_SRT_WIN_EXE, prependArgs: [older.SRT_WIN_DISPATCH_ARG1].filter(Boolean) } })));
  await tryOpen("open on the older setup");
  await attempt("setup over it", async () => void (await install()));
  await tryOpen("open after that");
}

}
// Permissions cut off half-way on a larger folder.
if (part === "half") {
const big = path.join(project, "big");
for (let d = 0; d < 300; d++) {
  fs.mkdirSync(path.join(big, String(d)), { recursive: true });
  for (let f = 0; f < 100; f++) fs.writeFileSync(path.join(big, String(d), f + ".txt"), "x");
}
say("project before any setup equals the start", sddl(project) === before.project);
await attempt("setup", async () => void (await install()));
const cut = cp.spawn(node, [path.join(runtime, "lab", "setup.mjs"), "host"], { stdio: "ignore" });
await wait(2500);
sh("taskkill", ["/t", "/f", "/pid", String(cut.pid)]);
sh("taskkill", ["/t", "/f", "/im", path.basename(resolved.exe)]);
say("permissions after the cut", sddl(project));
await tryOpen("open after permissions were cut off half-way");
const last = path.join(big, "299", "99.txt");
await open({ write: [project] });
say("write to the last file", (await output(true, node, ["-e", `require("fs").appendFileSync(${JSON.stringify(last)},"y");console.log("written")`], { cwd: project })).text.slice(-300));
await close();

}
await uninstall();
const after = snapshot();
for (const key of Object.keys(before)) say("same as before setup: " + key, after[key] === before[key] ? "yes" : `NO  ${before[key]}  ->  ${after[key]}`);
await uninstall();
process.exit(0);
