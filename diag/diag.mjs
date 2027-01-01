// Prints what the service drops: the output of the exact commands, per environment.
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import { codexInstallCommand } from "../packages/shared/src/forkCodexInstall.ts";
const real = codexInstallCommand(true);
const root = process.env.SystemRoot;
const ps = root + "\\System32\\WindowsPowerShell\\v1.0";
const base = (home) => ({ HOME: home, USERPROFILE: home, LOCALAPPDATA: home, TEMP: home, TMP: home, SystemRoot: root,
  ComSpec: root + "\\System32\\cmd.exe", PATHEXT: ".EXE;.CMD", PATH: home + "\\tools;" + ps + ";" + root + "\\System32" });
const proof = (home) => {
  const env = { ...base(home), APPDATA: home, CODEX_HOME: home, CODEX_RELEASE: "0.180.0", PATH: [ps, root + "\\System32", root].join(";"), OS: "Windows_NT" };
  for (const k of ["windir", "ComSpec", "PATHEXT", "PROCESSOR_ARCHITECTURE", "ProgramFiles", "ProgramData", "USERDOMAIN", "USERNAME"]) if (process.env[k]) env[k] = process.env[k];
  return env;
};
const stub = `function TestDownload {
  Set-Content -LiteralPath fetched -Value yes
  if (!(Test-Path -LiteralPath response)) { throw 'offline' }
  Get-Content -LiteralPath response -Raw
}
Set-Alias irm TestDownload -Force
${real}`;
const info = "$PSVersionTable.PSVersion.ToString(); $env:PSModulePath; (Get-Command Set-Content).Source; (Get-Command irm).Definition; Set-Content probe yes; Test-Path probe";
function run(name, mk, command, extra = [], tweak = (e) => e) {
  const home = fs.mkdtempSync(path.join(process.env.RUNNER_TEMP, "diag-"));
  fs.mkdirSync(home + "\\tools");
  const t = Date.now();
  const r = spawnSync("powershell.exe", ["-NoProfile", "-NonInteractive", ...extra, "-Command", command], { env: tweak(mk(home)), cwd: home, encoding: "utf8", timeout: 240000 });
  console.log(`\n##### ${name}: exit ${r.status} ${r.error ?? ""} in ${Date.now() - t} ms; fetched=${fs.existsSync(home + "\\fetched")}; home=${fs.readdirSync(home)}`);
  console.log("stdout:", (r.stdout ?? "").slice(0, 2500));
  console.log("stderr:", (r.stderr ?? "").slice(0, 3000));
}
const bypass = ["-ExecutionPolicy", "Bypass"];
console.log("parent PSModulePath", process.env.PSModulePath);
run("info test env", base, info);
run("info proof env", proof, info);
run("info proof env + inherited PSModulePath", proof, info, [], (e) => ({ ...e, PSModulePath: process.env.PSModulePath }));
run("info full env", () => ({ ...process.env }), info);
run("stub test env", base, stub);
run("stub test env bypass", base, stub, bypass);
run("real proof env", proof, real, bypass);
run("real full env, own home", (h) => ({ ...process.env, USERPROFILE: h, LOCALAPPDATA: h + "\\l", CODEX_HOME: h + "\\c", CODEX_RELEASE: "0.180.0" }), real, bypass);
run("old command proof env", proof, "$env:CODEX_NON_INTERACTIVE='1'; irm https://chatgpt.com/codex/install.ps1 | iex", bypass);
