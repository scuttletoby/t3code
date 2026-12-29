// oxlint-disable effecttsgo/node-builtin-import -- Match native process creation time and executable before reclaiming a managed runtime.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeUtil from "node:util";
import * as Schema from "effect/Schema";
import type { Machine } from "./install.ts";

const run = NodeUtil.promisify(NodeChildProcess.execFile);
const record = Schema.fromJsonString(
  Schema.Struct({
    owner: Schema.Int,
    host: Schema.String,
    pid: Schema.Int,
    started: Schema.NonEmptyString,
  }),
);
const decode = Schema.decodeSync(record);
const encode = Schema.encodeSync(record);

function alive(pid: number) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== "ESRCH";
  }
}

async function powershell(machine: Machine, script: string, variables: NodeJS.ProcessEnv = {}) {
  const path = NodePath.win32.join(
    machine.env.SystemRoot ?? machine.env.SYSTEMROOT ?? "C:\\Windows",
    "System32",
    "WindowsPowerShell",
    "v1.0",
    "powershell.exe",
  );
  const { stdout } = await run(path, ["-NoProfile", "-NonInteractive", "-Command", script], {
    env: { ...machine.env, ...variables },
    windowsHide: true,
    timeout: 15000,
  });
  return stdout.trim();
}

// Linux start ticks are relative to boot. Windows holds the process handle
// across both checks and Kill so that the PID cannot be recycled underneath it.
async function identify(machine: Machine, path: string, pid: number, stopIfStarted?: string) {
  if (machine.platform === "win32") {
    return powershell(
      machine,
      `
      $ErrorActionPreference = 'Stop'
      $p = Get-Process -Id ([int]$env:T3_LLAMA_PID) -ErrorAction SilentlyContinue
      if (!$p) { exit 0 }
      $null = $p.Handle
      if ($p.Path -ne $env:T3_LLAMA_EXE) { exit 0 }
      $stamp = $p.StartTime.ToUniversalTime().Ticks.ToString()
      if ($stamp -eq $env:T3_LLAMA_STARTED) { $p.Kill(); $null = $p.WaitForExit(5000) }
      $stamp
    `,
      { T3_LLAMA_PID: String(pid), T3_LLAMA_EXE: path, T3_LLAMA_STARTED: stopIfStarted ?? "" },
    );
  }
  const stat = NodeFS.readFileSync(`/proc/${pid}/stat`, "utf8");
  const ticks = stat.slice(stat.lastIndexOf(")") + 2).split(" ")[19];
  if (!ticks || NodeFS.readlinkSync(`/proc/${pid}/exe`) !== path) return "";
  const stamp = NodeFS.readFileSync("/proc/sys/kernel/random/boot_id", "utf8").trim() + ":" + ticks;
  if (stamp === stopIfStarted) process.kill(pid, "SIGKILL");
  return stamp;
}

export async function trackChild(machine: Machine, runtime: string, pid: number) {
  const path = serverPath(machine, runtime);
  const started = await identify(machine, path, pid);
  if (!started) throw new Error("Cannot identify the local model server.");
  const file = NodePath.join(runtime, `llama-${pid}.json`);
  await NodeFSP.writeFile(
    file + ".pending",
    encode({ owner: process.pid, host: NodeOS.hostname(), pid, started }),
    { mode: 0o600 },
  );
  await NodeFSP.rename(file + ".pending", file);
  return () => NodeFSP.rm(file, { force: true });
}

function serverPath(machine: Machine, runtime: string) {
  return NodePath.join(
    runtime,
    "server",
    machine.platform === "win32" ? "llama-server.exe" : "llama-server",
  );
}

async function reap(machine: Machine, runtime: string, name: string) {
  const file = NodePath.join(runtime, name);
  const info = decode(await NodeFSP.readFile(file, "utf8"));
  if (
    info.pid <= 1 ||
    info.owner <= 0 ||
    info.pid === process.pid ||
    name !== `llama-${info.pid}.json` ||
    info.host !== NodeOS.hostname() ||
    alive(info.owner)
  )
    return;
  if (alive(info.pid))
    await identify(machine, serverPath(machine, runtime), info.pid, info.started);
  await NodeFSP.rm(file, { force: true });
}

export async function inUse(machine: Machine, runtime: string) {
  const dir = runtime + NodePath.sep;
  if (machine.platform === "win32") {
    const result = await powershell(
      machine,
      `
      $ErrorActionPreference = 'Stop'
      foreach ($p in Get-Process -Name pi,llama-server,rg,fd -ErrorAction SilentlyContinue) {
        if (!$p.Path -or $p.Path.StartsWith($env:T3_RUNTIME_DIR, [StringComparison]::OrdinalIgnoreCase)) { 'busy'; break }
      }
      exit 0
    `,
      { T3_RUNTIME_DIR: dir },
    );
    return result === "busy";
  }
  for (const pid of await NodeFSP.readdir("/proc")) {
    if (!/^\d+$/.test(pid)) continue;
    try {
      if (NodeFS.readlinkSync(`/proc/${pid}/exe`).startsWith(dir)) return true;
    } catch (error) {
      if (
        (error as NodeJS.ErrnoException).code === "EACCES" &&
        NodeFS.statSync(`/proc/${pid}`).uid === process.getuid?.() &&
        /^(pi|llama-server|rg|fd)$/.test(NodeFS.readFileSync(`/proc/${pid}/comm`, "utf8").trim())
      )
        return true;
    }
  }
  return false;
}

export async function recoverRuntimes(machine: Machine, root: string, current: string) {
  for (const entry of await NodeFSP.readdir(root, { withFileTypes: true })) {
    // Only directories this installer creates. The six-character suffix
    // also covers scoped runtimes left by earlier builds.
    const match = /^runtime-(?:[0-9a-f]{64}|(?:building-(\d+)-)?[a-zA-Z0-9]{6})$/.exec(entry.name);
    if (!entry.isDirectory() || !match || (match[1] && alive(Number(match[1])))) continue;
    const runtime = NodePath.join(root, entry.name);
    const files = await NodeFSP.readdir(runtime);
    for (const name of files) {
      if (/^llama-\d+\.json$/.test(name)) await reap(machine, runtime, name).catch(() => undefined);
    }
    let leased = false;
    for (const name of files.filter((item) => /^owner-\d+$/.test(item))) {
      if (alive(Number(name.slice(6)))) leased = true;
      else await NodeFSP.rm(NodePath.join(runtime, name), { force: true });
    }
    if (runtime === current || leased) continue;
    if (!(await inUse(machine, runtime).catch(() => true)))
      await NodeFSP.rm(runtime, { recursive: true, force: true }).catch(() => undefined);
  }
}
