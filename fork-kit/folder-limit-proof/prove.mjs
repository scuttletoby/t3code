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
  // "write": what the elevated backend supports, the whole disk readable. "deny": plus a deny for each outside folder.
  const variant = boundary.slice("codex-".length);
  const backend = "elevated";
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
      '":root" = "read"',
      ...(variant === "deny" ? Object.values(outside).map((dir) => `${q(dir)} = "deny"`) : []),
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
  show("outside folder in the profile after", sh("icacls", [outside.profile]));
  show("project permissions after", sh("icacls", [project]));
}

if (boundary.startsWith("srt-")) {
  // Anthropic's sandbox runtime around a whole program.
  const srt = await import("@anthropic-ai/sandbox-runtime");
  const srtWin = { path: srt.VENDORED_SRT_WIN_EXE };
  const installed = await srt
    .installWindowsSandboxAsync({ skipProfileGrant: true, srtWin })
    .catch((error) => String(error));
  console.log("install", JSON.stringify(installed)?.slice(0, 800));
  await run(boundary, async () => {
    try {
      await srt.SandboxManager.initialize({
        network: { allowedDomains: [], deniedDomains: [] },
        filesystem: {
          allowRead: [runtime],
          denyRead: boundary === "srt-deny" ? Object.values(outside) : [],
          allowWrite: [project],
          denyWrite: [],
        },
        windows: { backend: "srt-win", srtWin },
      });
      const wrapped = await srt.SandboxManager.wrapWithSandboxArgv(`"${node}" "${probe}"`);
      return await spawn(wrapped.argv[0], wrapped.argv.slice(1), wrapped.env);
    } catch (error) {
      return { status: "failed", stdout: "", stderr: String(error?.stack ?? error) };
    }
  });
  await srt.SandboxManager.reset().catch((error) => console.log("reset", String(error)));
}

if (boundary.startsWith("container-")) {
  // Windows' own AppContainer around the whole process tree, without administrator rights or new accounts.
  const mode = boundary.slice("container-".length);
  const contain = path.join(runtime, "contain.exe");
  const compiler = "C:\\Windows\\Microsoft.NET\\Framework64\\v4.0.30319\\csc.exe";
  show("compile", sh(compiler, ["/nologo", "/out:" + contain, path.join(here, "contain.cs")]));
  const sid = sh(contain, ["t3.folder-limit.proof", "sid"]).stdout.trim();
  console.log("container", sid);
  show("grant project", sh("icacls", [project, "/grant", `*${sid}:(OI)(CI)M`]));
  show("grant runtime", sh("icacls", [runtime, "/grant", `*${sid}:(OI)(CI)RX`]));
  const command = `"${node}" --preserve-symlinks --preserve-symlinks-main "${probe}"`;
  const inside = (line, env) => spawn(contain, ["t3.folder-limit.proof", mode, project, line], env);
  await run(boundary, (env) => inside(command, env));

  // Can the real programs start there, and can the host reach them without giving them a network?
  const bin = path.join(lab, "bin");
  fs.mkdirSync(bin, { recursive: true });
  for (const [name, file] of [
    ["claude.exe", process.env.CLAUDE_EXE],
    ["codex.exe", process.env.CODEX_EXE],
  ])
    fs.copyFileSync(file, path.join(bin, name));
  sh("icacls", [bin, "/grant", `*${sid}:(OI)(CI)RX`]);
  const state = path.join(lab, "state");
  fs.mkdirSync(path.join(state, "temp"), { recursive: true });
  sh("icacls", [state, "/grant", `*${sid}:(OI)(CI)M`, "/T"]);
  const env = {
    SystemRoot: process.env.SystemRoot,
    SystemDrive: process.env.SystemDrive,
    ComSpec: process.env.ComSpec,
    PATH: `${bin};${runtime};C:\\Windows\\System32;C:\\Windows;C:\\Windows\\System32\\WindowsPowerShell\\v1.0`,
    PATHEXT: process.env.PATHEXT,
    USERPROFILE: state,
    HOME: state,
    APPDATA: state,
    LOCALAPPDATA: state,
    TEMP: path.join(state, "temp"),
    TMP: path.join(state, "temp"),
    CODEX_HOME: state,
    CLAUDE_CONFIG_DIR: state,
  };
  for (const [title, line] of [
    ["claude starts", `"${path.join(bin, "claude.exe")}" --version`],
    ["codex starts", `"${path.join(bin, "codex.exe")}" --version`],
    ["powershell runs", 'powershell.exe -NoProfile -Command "Get-ChildItem | Select-Object -First 2 -ExpandProperty Name"'],
    ["git runs", '"C:\\Program Files\\Git\\cmd\\git.exe" --version'],
    ["git bash runs", '"C:\\Program Files\\Git\\bin\\bash.exe" -c "echo bash-ok; ls | head -2"'],
  ]) {
    const r = await inside(line, env);
    console.log(`## ${title} -> ${r.status}: ${(r.stdout + r.stderr).trim().slice(0, 700)}`);
  }

  // A pipe the host opens for this one container only, and a listener inside it that forwards to the pipe.
  const pipeName = "t3-folder-limit-proof";
  const ready = cp.spawn("powershell.exe", ["-NoProfile", "-File", path.join(here, "pipe.ps1"), pipeName, sid], {
    stdio: ["ignore", "pipe", "inherit"],
  });
  await new Promise((resolve) => ready.stdout.once("data", resolve));
  fs.writeFileSync(
    path.join(runtime, "relay.mjs"),
    `import net from "node:net";
const server = net.createServer((c) => { const p = net.connect("\\\\\\\\.\\\\pipe\\\\${pipeName}"); c.pipe(p).pipe(c); p.on("error", (e) => c.end("pipe " + e.code)); });
server.listen(0, "127.0.0.1", () => {
  const s = net.connect(server.address().port, "127.0.0.1");
  s.on("data", (d) => { console.log("relay got " + d); process.exit(0); });
  s.on("error", (e) => { console.log("loopback inside " + e.code); process.exit(1); });
  s.write("hello\\n");
});
setTimeout(() => { console.log("relay timeout"); process.exit(1); }, 10000);
`,
  );
  const relay = await inside(`"${node}" --preserve-symlinks-main "${path.join(runtime, "relay.mjs")}"`, env);
  console.log(`## host pipe through a listener inside -> ${relay.status}: ${relay.stdout}${relay.stderr}`.slice(0, 900));
  ready.kill();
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
