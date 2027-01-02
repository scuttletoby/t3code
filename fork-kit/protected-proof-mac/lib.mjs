import * as cp from "node:child_process";
import * as fs from "node:fs";
if (process.env.GITHUB_ACTIONS !== "true" || process.env.RUNNER_ENVIRONMENT !== "github-hosted") throw new Error("hosted runners only");
export const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));
export const say = (name, value) => console.log(`${name}: ${typeof value === "string" ? value : JSON.stringify(value)}`);
export function sh(file, args = [], more = {}) {
  const began = performance.now();
  const r = cp.spawnSync(file, args, { encoding: "utf8", timeout: 120000, maxBuffer: 2e8, ...more });
  return { status: r.status, signal: r.signal, ms: Math.round(performance.now() - began), out: r.stdout ?? "", text: ((r.stdout ?? "") + (r.stderr ?? "") + (r.error ?? "")).trim() };
}
export const root = (...args) => sh("sudo", args);
export const bash = (text, more) => sh("/bin/bash", ["-c", text], more);
export const acct = (...args) => root("/opt/lab/account.sh", ...args);
export const cut = (n, ...args) => root("env", "CUT=" + n, "/opt/lab/account.sh", ...args);
export const must = (r) => { if (r.status !== 0) throw new Error(`failed ${r.status}: ${r.text}`); return r; };
export const FREE = "t3free";
let serial = 0;
/** The built job: a security session of its own. */
export const session = "<key>SessionCreate</key><true/>";
/** Runs a program as the free-time account the way the product would: as a system job with that user, without any sign-in. */
export async function free(args, { timeout = 90000, env = {}, name = "run" + ++serial, asynchronous = false, extra = session } = {}) {
  if (extra === session) args = ["/opt/lab/enter.sh", ...args];
  const label = "codes.t3.lab." + name, file = `/Library/LaunchDaemons/${label}.plist`, log = `/opt/lab/out/${name}.log`;
  const x = (s) => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;");
  const full = { HOME: "/Users/" + FREE, PATH: "/opt/lab/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", ...env };
  const text = `<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict><key>Label</key><string>${label}</string><key>UserName</key><string>${FREE}</string><key>GroupName</key><string>${FREE}</string><key>InitGroups</key><true/><key>ProgramArguments</key><array>${args.map((a) => `<string>${x(a)}</string>`).join("")}</array><key>EnvironmentVariables</key><dict>${Object.entries(full).map(([k, v]) => `<key>${k}</key><string>${x(v)}</string>`).join("")}</dict><key>WorkingDirectory</key><string>/Users/${FREE}</string><key>RunAtLoad</key><true/><key>ProcessType</key><string>Interactive</string>${extra}<key>StandardOutPath</key><string>${log}</string><key>StandardErrorPath</key><string>${log}</string></dict></plist>`;
  bash(`sudo mkdir -p /opt/lab/out; sudo chown ${FREE} /opt/lab/out; sudo chmod 755 /opt/lab/out; sudo rm -f '${log}'`);
  cp.execFileSync("sudo", ["tee", file], { input: text, stdio: ["pipe", "ignore", "inherit"] });
  bash(`sudo chown root:wheel '${file}'; sudo chmod 644 '${file}'`);
  const began = performance.now(), loaded = root("launchctl", "bootstrap", "system", file);
  const read = () => { try { return fs.readFileSync(log, "utf8"); } catch { return ""; } };
  if (loaded.status !== 0) return { status: -1, text: "not started: " + loaded.text };
  if (asynchronous) return { read, end: () => root("launchctl", "bootout", "system/" + label), label };
  let status = null;
  while (performance.now() - began < timeout) {
    await wait(150);
    const p = root("launchctl", "print", "system/" + label).text;
    if (/state = running|state = spawn/.test(p)) continue;
    const code = /last exit code = (\d+)/.exec(p);
    if (code) { status = Number(code[1]); break; }
    if (/terminating signal/.test(p)) { status = -2; break; }
  }
  root("launchctl", "bootout", "system/" + label); root("rm", "-f", file);
  return { status, ms: Math.round(performance.now() - began), text: read() };
}
export function table(head, rows) {
  const cell = (c) => String(c ?? "-").replaceAll("|", "/").replace(/\s+/g, " ").slice(0, 170);
  const text = [head, head.map(() => "---"), ...rows].map((r) => `| ${r.map(cell).join(" | ")} |`).join("\n");
  console.log(text);
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, text + "\n\n");
}
