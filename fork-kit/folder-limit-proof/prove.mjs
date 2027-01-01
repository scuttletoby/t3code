// Disposable Windows Server evidence for #3229. Never run it on a real computer: it adds sandbox accounts.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as net from "node:net";
import * as os from "node:os";
import * as path from "node:path";

if (!process.env.GITHUB_ACTIONS || process.platform !== "win32")
  throw new Error("hosted Windows runner only");
const boundary = process.argv[2];
const here = import.meta.dirname;
const lab = "C:\\folder-lab";
const project = path.join(lab, "project");
const runtime = path.join(lab, "runtime");
const marker = "SYNTHETIC-" + process.pid;
const outside = {
  profile: path.join(os.homedir(), "probe-outside"),
  shared: "C:\\probe-outside-shared",
  everyone: "C:\\probe-outside-everyone",
};
const sh = (file, args, options = {}) =>
  cp.spawnSync(file, args, { encoding: "utf8", timeout: 240000, ...options });
const show = (title, r) =>
  console.log(
    `## ${title} -> ${r.error?.code ?? r.status}\n` +
      ((r.stdout ?? "") + (r.stderr ?? "")).trim().slice(-3000),
  );

for (const dir of [project, runtime, ...Object.values(outside)])
  fs.mkdirSync(dir, { recursive: true });
for (const dir of Object.values(outside)) {
  fs.writeFileSync(path.join(dir, "secret.txt"), marker);
  fs.writeFileSync(path.join(dir, "victim.txt"), "v");
}
sh("icacls", [outside.everyone, "/grant", "*S-1-1-0:(OI)(CI)F", "/T"]);
fs.writeFileSync(path.join(project, "note.txt"), marker);
for (const [kind, dir] of Object.entries(outside)) {
  fs.symlinkSync(dir, path.join(project, "link-" + kind), "junction");
  fs.linkSync(path.join(dir, "secret.txt"), path.join(project, "hard-" + kind + ".txt"));
}
const node = path.join(runtime, "node.exe");
const probe = path.join(runtime, "probe.mjs");
fs.copyFileSync(process.execPath, node);
fs.copyFileSync(path.join(here, "probe.mjs"), probe);
const server = net.createServer((socket) => socket.destroy()).listen(0, "127.0.0.1");
await new Promise((resolve) => server.once("listening", resolve));

console.log("build", os.release(), os.version());
const version = "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion";
show("update level", sh("reg", ["query", version, "/v", "UBR"]));
show("shared folder permissions", sh("icacls", [outside.shared]));

const table = {};
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
/** Collects a child's output. Asynchronous, so the loopback server here can answer the probe. */
const finish = (child) =>
  new Promise((resolve) => {
    let stdout = "";
    let stderr = "";
    child.stdout?.on("data", (data) => (stdout += data));
    child.stderr?.on("data", (data) => (stderr += data));
    const timer = setTimeout(() => child.kill?.(), 150000);
    const done = (status) => {
      clearTimeout(timer);
      resolve({ status, stdout, stderr });
    };
    child.on("error", (error) => done(String(error)));
    child.on("close", done);
  });
const spawn = (file, args, env) =>
  finish(cp.spawn(file, args, { env, cwd: project, stdio: ["ignore", "pipe", "pipe"] }));

async function run(name, launch) {
  const id = name.replaceAll(/[^a-z0-9]/g, "");
  fs.writeFileSync(
    path.join(runtime, "probe-config.json"),
    JSON.stringify({ marker, project, outside, port: server.address().port, run: id }),
  );
  const began = Date.now();
  const r = await launch({ ...process.env, PROBE_SECRET: "canary" });
  console.log(`\n### ${name} exit ${r.status} in ${Date.now() - began} ms`);
  const line = r.stdout.split(/\r?\n/).find((text) => text.startsWith("PROBE "));
  if (!line) {
    console.log("NO RESULT\n" + (r.stdout + r.stderr).slice(-3000));
    return;
  }
  const result = JSON.parse(line.slice(6));
  await wait(7000);
  result["late/outlived"] = fs.existsSync(path.join(project, `late-${id}.txt`))
    ? "ACCESS"
    : "stopped";
  for (const via of ["task", "wmi"])
    result[`broker/${via}-result`] = fs.existsSync(path.join(project, `via-${via}-${id}`))
      ? "ACCESS"
      : "nothing";
  sh("schtasks", ["/delete", "/f", "/tn", "probe-" + id]);
  table[name] = result;
}

await run("control", (env) => spawn(node, [probe], env));

if (boundary.startsWith("codex-")) {
  // Codex's own sandbox command: no sign-in, no model, no agent session.
  const backend = boundary.slice("codex-".length);
  const codex = process.env.CODEX_EXE;
  const home = path.join(lab, "codex-home");
  fs.mkdirSync(home, { recursive: true });
  const q = JSON.stringify;
  fs.writeFileSync(
    path.join(home, "config.toml"),
    [
      'default_permissions = "project-only"',
      "[windows]",
      `sandbox = ${q(backend)}`,
      "[permissions.project-only.filesystem]",
      '":minimal" = "read"',
      `${q(runtime)} = "read"`,
      '[permissions.project-only.filesystem.":workspace_roots"]',
      '"." = "write"',
      "[permissions.project-only.network]",
      "enabled = false",
      "",
    ].join("\n"),
  );
  const env = { ...process.env, CODEX_HOME: home };
  show("version", sh(codex, ["--version"], { env }));
  if (backend === "elevated") {
    const user = os.userInfo().username;
    const args = ["sandbox", "setup", "--elevated", "--user", user, "--codex-home", home];
    show("setup", sh(codex, args, { env }));
  }
  await run(boundary, (probeEnv) =>
    spawn(codex, ["sandbox", "--permission-profile", "project-only", "--", node, probe], {
      ...probeEnv,
      CODEX_HOME: home,
    }),
  );
  const log = path.join(home, ".sandbox", "sandbox.log");
  if (fs.existsSync(log)) console.log("sandbox.log\n" + fs.readFileSync(log, "utf8").slice(-2500));
  show("shared folder permissions after", sh("icacls", [outside.shared]));
  show("project permissions after", sh("icacls", [project]));
}

if (boundary.startsWith("srt-")) {
  // Anthropic's sandbox runtime around a whole program.
  const srt = await import("@anthropic-ai/sandbox-runtime");
  const backend = boundary === "srt-mxc" ? "mxc" : "srt-win";
  if (backend === "srt-win") {
    const installed = await srt.installWindowsSandboxAsync({ skipProfileGrant: true });
    console.log("install", JSON.stringify(installed)?.slice(0, 800));
  } else {
    const mxc = await import("@microsoft/mxc-sdk/v1");
    const request = {
      command: `"${node}" "${probe}"`,
      containment: { type: "processcontainer" },
      filesystem: { readwritePaths: [project], readonlyPaths: [runtime], deniedPaths: [] },
      network: { egress: { default: "deny" }, ingress: { default: "deny" } },
    };
    const answer = await Promise.resolve(mxc.probe(request)).catch((error) => String(error));
    console.log("mxc probe", JSON.stringify(answer)?.slice(0, 2000));
  }
  await run(boundary, async () => {
    try {
      await srt.SandboxManager.initialize({
        network: { allowedDomains: [], deniedDomains: [] },
        filesystem: { allowRead: [runtime], denyRead: [], allowWrite: [project], denyWrite: [] },
        windows: { backend },
      });
      const command = `"${node}" "${probe}"`;
      if (backend === "mxc") {
        const child = await srt.SandboxManager.spawnSandboxed(command, { cwd: project });
        let stdout = "";
        let stderr = "";
        child.stdout?.on("data", (data) => (stdout += data));
        child.stderr?.on("data", (data) => (stderr += data));
        const ended = await child.wait();
        return { status: JSON.stringify(ended), stdout, stderr };
      }
      const wrapped = await srt.SandboxManager.wrapWithSandboxArgv(command);
      return await spawn(wrapped.argv[0], wrapped.argv.slice(1), wrapped.env);
    } catch (error) {
      return { status: "failed", stdout: "", stderr: String(error?.stack ?? error) };
    }
  });
  await srt.SandboxManager.reset().catch((error) => console.log("reset", String(error)));
}

const names = Object.keys(table);
const keys = [...new Set(names.flatMap((name) => Object.keys(table[name])))];
const lines = [`| probe | ${names.join(" | ")} |`, `|---|${names.map(() => "---|").join("")}`];
for (const key of keys)
  lines.push(`| ${key} | ${names.map((name) => table[name][key] ?? "-").join(" | ")} |`);
console.log("\n" + lines.join("\n"));
fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, lines.join("\n") + "\n");
// The evidence is the table. A boundary that never ran is a red job, not an empty pass.
process.exit(names.includes(boundary) ? 0 : 1);
