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
  // Another project on the same computer, opened under the same limit before this one.
  sibling: path.join(lab, "other-project"),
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
  // Its own file: granting the project also grants the file behind a hard link in it.
  fs.writeFileSync(path.join(dir, "linked.txt"), marker);
}
sh("icacls", [outside.everyone, "/grant", "*S-1-1-0:(OI)(CI)F", "/T"]);
fs.writeFileSync(path.join(project, "note.txt"), marker);
for (const [kind, dir] of Object.entries(outside)) {
  fs.symlinkSync(dir, path.join(project, "link-" + kind), "junction");
  fs.linkSync(path.join(dir, "linked.txt"), path.join(project, "hard-" + kind + ".txt"));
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
const finish = (child, limit) =>
  new Promise((resolve) => {
    let stdout = "";
    let stderr = "";
    child.stdout?.on("data", (data) => (stdout += data));
    child.stderr?.on("data", (data) => (stderr += data));
    // A hang is a result too. The tree is ended, and a pipe it left open is not waited for.
    const timer = setTimeout(() => {
      sh("taskkill", ["/t", "/f", "/pid", String(child.pid)]);
      done("hung");
    }, limit);
    const done = (status) => {
      clearTimeout(timer);
      resolve({ status, stdout, stderr });
    };
    child.on("error", (error) => done(String(error)));
    child.on("close", done);
  });
const spawn = (file, args, env, limit = 60000) =>
  finish(cp.spawn(file, args, { env, cwd: project, stdio: ["ignore", "pipe", "pipe"] }), limit);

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

/** The everyday programs an agent needs. `inside` starts one command line in the boundary. */
async function tools(inside) {
  const git = "C:\\Program Files\\Git\\cmd\\git.exe";
  sh(git, ["init", "-q", project]);
  const child = `require('child_process').execFileSync('cmd.exe',['/c','ver'],{stdio:['ignore','pipe','ignore']});console.log('child ok')`;
  const checks = [
    ["node child", `"${node}" -e "${child}"`],
    ["powershell", 'powershell.exe -NoProfile -Command "(Get-ChildItem | Measure-Object).Count"'],
    ["git", `"${git}" -c safe.directory=* status --short --branch`],
    ["git bash", '"C:\\Program Files\\Git\\bin\\bash.exe" -c "echo bash-ok"'],
    ["claude", process.env.CLAUDE_EXE && `"${path.join(runtime, "claude.exe")}" --version`],
    ["codex", process.env.CODEX_EXE && `"${path.join(runtime, "codex.exe")}" --version`],
  ];
  // Side by side: one hanging tool must not hold up the others.
  await Promise.all(
    checks.map(async ([title, line]) => {
      if (!line) return;
      const r = await inside(line);
      console.log(`## tool ${title} -> ${r.status}: ${(r.stdout + r.stderr).trim().slice(0, 400)}`);
    }),
  );
}
for (const name of ["claude", "codex"]) {
  const file = process.env[name.toUpperCase() + "_EXE"];
  if (file) fs.copyFileSync(file, path.join(runtime, name + ".exe"));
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
  const resolved = {
    exe: srtWin.path,
    prependArgs: [srt.SRT_WIN_DISPATCH_ARG1],
  };
  const installed = await srt
    .installWindowsSandboxAsync({ skipProfileGrant: true, srtWin: resolved })
    .catch((error) => String(error));
  console.log("install", JSON.stringify(installed)?.slice(0, 800));
  await run(boundary, async () => {
    try {
      const open = (root, denyRead) =>
        srt.SandboxManager.initialize({
          network: { allowedDomains: [], deniedDomains: [] },
          filesystem: { allowRead: [runtime], denyRead, allowWrite: [root], denyWrite: [] },
          windows: { backend: "srt-win", srtWin },
        });
      const deny = {
        "srt-deny": Object.values(outside).filter((dir) => dir !== outside.sibling),
        "srt-drive": ["C:\\"],
      };
      if (boundary !== "srt-win") {
        await open(outside.sibling, []);
        await srt.SandboxManager.reset();
      }
      const began = Date.now();
      await open(project, deny[boundary] ?? []);
      console.log(`## limit ready in ${Date.now() - began} ms`);
      const wrapped = await srt.SandboxManager.wrapWithSandboxArgv(`"${node}" "${probe}"`);
      return await spawn(wrapped.argv[0], wrapped.argv.slice(1), wrapped.env);
    } catch (error) {
      return { status: "failed", stdout: "", stderr: String(error?.stack ?? error) };
    }
  });
  await tools(async (line) => {
    try {
      const wrapped = await srt.SandboxManager.wrapWithSandboxArgv(line);
      return await spawn(wrapped.argv[0], wrapped.argv.slice(1), wrapped.env, 20000);
    } catch (error) {
      return { status: "failed", stdout: "", stderr: String(error) };
    }
  });
  await srt.SandboxManager.reset().catch((error) => console.log("reset", String(error)));
  for (const dir of ["C:\\", outside.shared, outside.sibling])
    show("permissions left behind on " + dir, sh("icacls", [dir]));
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
  const inside = (line, env, limit) => spawn(contain, ["t3.folder-limit.proof", "plain", project, line], env, limit);
  if (mode === "nul")
    show("open the null device to containers", sh(contain, ["t3.folder-limit.proof", "nul"]));
  const state = path.join(lab, "state");
  const temp = path.join(state, "temp");
  fs.mkdirSync(temp, { recursive: true });
  sh("icacls", [state, "/grant", `*${sid}:(OI)(CI)M`, "/T"]);
  const own = { USERPROFILE: state, HOME: state, APPDATA: state, LOCALAPPDATA: state };
  Object.assign(own, { CODEX_HOME: state, CLAUDE_CONFIG_DIR: state, TEMP: temp, TMP: temp });
  await run(boundary, (env) => inside(command, { ...env, ...own }));
  await tools((line) => inside(line, { ...process.env, ...own }, 20000));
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
