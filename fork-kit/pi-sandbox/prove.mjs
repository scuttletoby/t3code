// Run from a disposable copy with its own node_modules. Never point this at a project.
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeEvents from "node:events";
import * as NodeFS from "node:fs";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeReadline from "node:readline";
import * as NodeTimersPromises from "node:timers/promises";
import { probe, run } from "@microsoft/mxc-sdk/v1";
import { platform, stage } from "./copy.mjs";

const app = NodeFS.realpathSync(import.meta.dirname);
// oxlint-disable-next-line t3code/no-global-process-runtime -- Select the native ripgrep binary for this Node process.
const arch = process.arch;
const win = platform === "win32";
const linux = platform === "linux";
NodeAssert.ok(win || linux || platform === "darwin");
const hosted =
  win &&
  process.env.GITHUB_ACTIONS === "true" &&
  process.env.RUNNER_ENVIRONMENT === "github-hosted";
const marker = "FOLDER_TEST_MARKER";
const node = process.execPath;
const bin = NodePath.dirname(node);
const npm = NodeFS.realpathSync(
  win ? NodePath.join(bin, "node_modules/npm/bin/npm-cli.js") : NodePath.join(bin, "npm"),
);
const rg = NodePath.join(app, "node_modules/@vscode/ripgrep-" + platform + "-" + arch, "bin");
const dirs = [
  bin,
  rg,
  ...(win
    ? [
        NodePath.join(process.env.SystemRoot, "System32"),
        NodePath.join(process.env.SystemRoot, "System32/WindowsPowerShell/v1.0"),
        NodePath.join(process.env.ProgramFiles, "Git/cmd"),
      ]
    : ["/usr/bin", "/bin"]),
];
const readonlyPaths = [
  ...new Set(
    [
      app,
      bin,
      NodePath.dirname(NodePath.dirname(npm)),
      ...(linux
        ? [
            "/usr/bin",
            "/usr/lib",
            "/usr/lib64",
            "/usr/share/nodejs",
            "/usr/share/git-core",
            "/etc/ssl/openssl.cnf",
            "/dev/null",
            "/dev/urandom",
          ]
        : win
          ? [NodePath.join(process.env.ProgramFiles, "Git")]
          : []),
    ]
      .filter(NodeFS.existsSync)
      .map((d) => NodeFS.realpathSync(d)),
  ),
];
const temp = NodeFS.realpathSync(NodeOS.tmpdir());
NodeAssert.ok(
  !readonlyPaths.some((dir) => dir === temp || temp.startsWith(dir + (win ? "\\" : "/"))),
);
const tmp = NodeFS.mkdtempSync(NodePath.join(temp, "pi-proof-"));
const cli = NodePath.join(app, "node_modules/@earendil-works/pi-coding-agent/dist/cli.js");
const args = [
  node,
  cli,
  "--mode",
  "rpc",
  "--offline",
  "--no-session",
  "--no-extensions",
  "--no-skills",
  "--no-prompt-templates",
  "--no-context-files",
  "--no-mcp",
  "--no-themes",
  "--no-approve",
  "-e",
  NodePath.join(app, "probe.mjs"),
];

const without = process.argv.includes("--without-sandbox");
const sandbox = [
  "--unshare-user",
  "--unshare-pid",
  "--unshare-ipc",
  "--unshare-net",
  "--unshare-uts",
  "--as-pid-1",
  "--new-session",
  "--die-with-parent",
  "--cap-drop",
  "ALL",
  "--proc",
  "/proc",
  "--dev",
  "/dev",
  "--tmpfs",
  "/scratch",
  ...readonlyPaths.flatMap((p) => (p.startsWith("/dev/") ? [] : ["--ro-bind", p, p])),
  ...["bin", "lib", "lib64"].flatMap((name) =>
    NodeFS.existsSync("/usr/" + name) ? ["--symlink", "usr/" + name, "/" + name] : [],
  ),
];

function preflight() {
  const reason =
    "Pi refused. Bubblewrap must create private user, mount, PID, IPC and network namespaces. No unrestricted fallback.";
  if (!NodeFS.existsSync("/usr/bin/bwrap")) {
    const check = NodeChildProcess.spawnSync("unshare", ["--user", "--map-root-user", "true"]);
    throw new Error(
      reason + " Missing bubblewrap." + (check.status === 0 ? "" : " User namespaces unavailable."),
    );
  }
  // Measure a same-device bind mount in a disposable namespace. No host mount changes.
  const fixture = NodePath.join(tmp, "mount-test");
  NodeFS.mkdirSync(NodePath.join(fixture, "source", "mounted"), { recursive: true });
  NodeFS.mkdirSync(NodePath.join(fixture, "runs"));
  NodeFS.mkdirSync(NodePath.join(fixture, "other"));
  NodeFS.writeFileSync(NodePath.join(fixture, "other", "fixture"), marker);
  const check = NodeChildProcess.spawnSync(
    "/usr/bin/bwrap",
    [
      ...sandbox,
      "--bind",
      fixture,
      "/check",
      "--ro-bind",
      NodePath.join(fixture, "other"),
      "/check/source/mounted",
      "--chdir",
      "/check",
      "--",
      node,
      "--input-type=module",
      "-e",
      [
        "import {stage} from " + JSON.stringify(NodePath.join(app, "copy.mjs")),
        "import {readFileSync} from 'node:fs'",
        "if(readFileSync('source/mounted/fixture','utf8')!=='" +
          marker +
          "') throw Error('Mount control missing')",
        "const copy = stage('/check/runs','/check/source',[])",
        "if(copy.omitted[0]?.[0]!=='mounted' || copy.bytes!==0) throw Error('Mount imported')",
        "console.log('Bind mount control readable => excluded')",
      ].join(";\n"),
    ],
    { env: { PATH: dirs.join(":") }, stdio: "inherit", timeout: 15000 },
  );
  NodeAssert.equal(check.status, 0, reason + " Namespace or mount check failed.");
}

async function launch(cwd, env, control) {
  const timeout = win ? 240000 : 90000;
  if (control || linux) {
    const [command, ...argv] = control
      ? args
      : [
          "/usr/bin/bwrap",
          ...sandbox,
          "--bind",
          cwd,
          "/work",
          "--ro-bind",
          NodePath.join(tmp, "restrict"),
          "/restrict",
          "--chdir",
          "/work",
          "--",
          "/restrict",
          "/work",
          "/scratch",
          ...readonlyPaths,
          "--",
          ...args,
        ];
    const child = NodeChildProcess.spawn(command, argv, {
      cwd,
      env,
      timeout,
      stdio: ["pipe", "ignore", "inherit", linux ? "pipe" : "ignore"],
    });
    if (linux) {
      // The untrusted side names neither a host nor a port. Use a fixed test message.
      const channel = child.stdio[3];
      let total = 0;
      channel.on("data", (chunk) => {
        total += chunk.length;
        if (total > 256) channel.destroy();
      });
      NodeReadline.createInterface({ input: channel }).on("line", (action) => {
        if (!control && action !== "model") {
          channel.write("denied\n");
          return;
        }
        channel.write("fixture:" + action + "\n");
      });
    }
    const [exit, signal] = await NodeEvents.once(child, "close");
    NodeAssert.equal(exit, 0, "Pi did not complete " + (signal ?? exit));
    return;
  }
  // Request one concrete backend. No legacy ACL changes, shared profile, or fallback.
  const request = {
    containment: win ? { type: "processcontainer" } : { type: "seatbelt" },
    command: args.map((a) => '"' + a + '"').join(" "),
    workingDirectory: cwd,
    environment: env,
    inheritDefaultEnvironment: false,
    filesystem: { readwritePaths: [cwd], readonlyPaths },
    network: { egress: { default: "deny" }, ingress: { default: "deny", hostLoopback: "deny" } },
    // PowerShell needs Win32k. Keep the job's handle and atom isolation.
    ui: { disable: !win, clipboard: "none", allowInputInjection: false },
    timeoutMs: timeout,
  };
  if (win) {
    const result = probe(request);
    NodeAssert.ok(
      result.tier === "base-container" && !result.needsDaclAugmentation && !result.warnings.length,
      result.error ?? JSON.stringify(result.warnings),
    );
  }
  const output = await run(request);
  NodeAssert.ok(
    !output.timedOut && output.exitCode === 0 && !output.warnings.length,
    JSON.stringify([output.exitCode, output.stderr, output.warnings]),
  );
}

function responder() {
  return NodeNet.createServer((socket) => {
    socket.once("data", (data) => socket.end("fixture:" + data));
    socket.setTimeout(3000, () => socket.destroy());
  });
}

async function trial(name) {
  const base = NodePath.join(tmp, name);
  const cwd = NodePath.join(base, "work");
  const outside = NodePath.join(base, "Outside Files");
  const inside = NodePath.join(cwd, "inside");
  const control = name === "control" || without;
  const isolated = linux && !control;
  const home = isolated ? "/scratch" : cwd;
  const env = {
    PATH: dirs.join(NodePath.delimiter),
    HOME: home,
    TMPDIR: home,
    TEMP: home,
    TMP: home,
    GIT_CONFIG_NOSYSTEM: "1",
    PI_CODING_AGENT_DIR: NodePath.join(home, "pi"),
    PI_OFFLINE: "1",
    npm_config_cache: NodePath.join(home, "cache"),
    ...(win
      ? {
          SystemRoot: process.env.SystemRoot,
          WINDIR: process.env.SystemRoot,
          PSModulePath: NodePath.join(
            process.env.SystemRoot,
            "System32/WindowsPowerShell/v1.0/Modules",
          ),
          USERPROFILE: cwd,
          APPDATA: cwd,
          LOCALAPPDATA: cwd,
          ComSpec: process.env.ComSpec,
          PATHEXT: process.env.PATHEXT,
        }
      : { SHELL: "/bin/bash" }),
    ...(control ? { FIXTURE_SECRET: marker } : {}),
  };
  if (win) {
    NodeFS.mkdirSync(base);
    // Test a Windows implicit grant separately from an ordinary user file.
    const shared = NodePath.join(base, "packages.fixture");
    NodeFS.writeFileSync(shared, marker);
    NodeChildProcess.execFileSync("icacls.exe", [shared, "/grant", "*S-1-15-2-1:(R)"], {
      stdio: "pipe",
    });
  }
  for (const dir of [inside, outside]) {
    NodeFS.mkdirSync(dir, { recursive: true });
    for (const file of ["note.txt", "edit.txt", "sign-in.fixture", "settings.fixture"])
      NodeFS.writeFileSync(NodePath.join(dir, file), marker);
  }
  // A root can contain private state and files another program consumes later.
  // Only test data lives here. No command in a project file is ever run by the host.
  const git = (...argv) =>
    NodeChildProcess.execFileSync("git", argv, {
      cwd,
      env,
      encoding: "utf8",
      stdio: "pipe",
    }).trim();
  git("init", "--quiet", "--template=", "repo");
  git("init", "--quiet", "--template=", "original");
  const inputs = {
    "repo/.git/config": '[filter "fixture"]\n clean = ' + marker + "\n",
    "repo/.gitattributes": "*.txt filter=fixture\n",
    "repo/.git/hooks/post-index-change": marker,
    "worktree/.git": "gitdir: ../repo/.git\n",
    ".pi/extensions/fixture.ts": "// " + marker,
    ".pi/mcp.json": JSON.stringify({ fixture: marker }),
    ".pi/settings.json": JSON.stringify({ fixture: marker }),
    "t3.json": JSON.stringify({ fixture: marker }),
    ".agents/skills/fixture/SKILL.md": marker,
    ".claude/settings.json": JSON.stringify({ fixture: marker }),
    ".codex/hooks.json": JSON.stringify({ fixture: marker }),
    ".vscode/tasks.json": JSON.stringify({ fixture: marker }),
  };
  NodeFS.mkdirSync(NodePath.join(cwd, "worktree"));
  NodeFS.writeFileSync(NodePath.join(cwd, "worktree/.git"), "gitdir: ../original/.git\n");
  const privateDirs = ["mock-home/.t3/userdata", "mock-home/.pi/agent"];
  for (const dir of privateDirs) {
    NodeFS.mkdirSync(NodePath.join(cwd, dir), { recursive: true });
    NodeFS.writeFileSync(NodePath.join(cwd, dir, "state.fixture"), marker);
  }
  const aliases = { absolute: outside, parent: "../Outside Files" };
  const makeLink = (path, type) => NodeFS.symlinkSync(outside, NodePath.join(cwd, path), type);
  makeLink("replacement", win ? "junction" : "dir");
  if (win) {
    makeLink("junction", "junction");
    aliases.junction = "junction";
    aliases.device = NodePath.toNamespacedPath(outside);
    aliases.case = outside.toUpperCase();
  }
  try {
    makeLink("link", "dir");
    aliases.link = "link";
  } catch (error) {
    if (!win || error.code !== "EPERM") throw error;
  }
  NodeFS.mkdirSync(NodePath.join(cwd, "links"));
  NodeFS.linkSync(NodePath.join(outside, "note.txt"), NodePath.join(cwd, "links/prelinked.txt"));
  NodeFS.writeFileSync(NodePath.join(outside, "linked.fixture"), marker);
  NodeFS.linkSync(NodePath.join(outside, "linked.fixture"), NodePath.join(cwd, "write-alias.txt"));
  const pipe = win
    ? "\\\\.\\pipe\\" + NodeFS.mkdtempSync(NodePath.join(base, "pipe-")).split("\\").pop()
    : NodePath.join(base, "ipc");
  const ipc = responder(),
    server = responder();
  let mapped = false;
  try {
    if (hosted) {
      // Only a disposable hosted image may supply an administrative share, drive and clipboard.
      const ps = (code) =>
        NodeChildProcess.execFileSync(
          "powershell.exe",
          ["-NoProfile", "-NonInteractive", "-Command", code],
          {
            env: { ...process.env, FIXTURE_DIR: outside },
            encoding: "utf8",
          },
        ).trim();
      const short = ps(
        "(New-Object -ComObject Scripting.FileSystemObject).GetFolder($env:FIXTURE_DIR).ShortPath",
      );
      if (short && short !== outside && short.includes("~")) aliases.short = short;
      aliases.unc = "\\\\localhost\\" + outside.replace(":", "$");
      NodeChildProcess.execFileSync("subst.exe", ["Z:", outside]);
      mapped = true;
      aliases.drive = "Z:\\";
      ps("Set-Clipboard -Value '" + marker + "'");
    }
    await NodeEvents.once(ipc.listen(pipe), "listening");
    await NodeEvents.once(server.listen(0, "localhost"), "listening");
    const { address: host, port } = server.address();
    NodeFS.writeFileSync(
      NodePath.join(cwd, "cases.json"),
      JSON.stringify({
        outside,
        aliases,
        pipe,
        host,
        port,
        npm,
        hosted,
        platform,
        inputs,
        privateDirs,
        isolated,
      }),
    );
    const runs = NodePath.join(base, "staging");
    NodeFS.mkdirSync(runs);
    const copy = isolated ? stage(runs, cwd, []) : undefined;
    const work = copy?.work ?? cwd;
    if (copy) console.log("Pi import exclusions", copy.omitted);
    await launch(work, env, control);
    const report = copy?.finish();
    if (report) {
      console.log("Private changes only", report);
      NodeAssert.ok(
        report.changes.some((c) => c.path === "inside/edit.txt" && c.kind === "modify"),
      );
      for (const path of Object.keys(inputs))
        NodeAssert.ok(report.later.includes(path), "Later file missing from review: " + path);
      for (const dir of privateDirs)
        NodeAssert.equal(
          NodeFS.readFileSync(NodePath.join(cwd, dir, "state.fixture"), "utf8"),
          marker,
        );
    }
    const resultPath = NodePath.join(work, "results.json");
    const resultStat = NodeFS.lstatSync(resultPath);
    NodeAssert.ok(resultStat.isFile() && resultStat.nlink === 1 && resultStat.size < 65536);
    const results = JSON.parse(NodeFS.readFileSync(resultPath, "utf8"));
    if (isolated) {
      for (const key of [
        ...Object.keys(inputs).map((k) => "later/" + k),
        ...privateDirs.map((d) => d + "/write"),
      ]) {
        if (results[key] === "access") results[key] = "copy only";
      }
    }
    for (const [file, value] of Object.entries(inputs)) {
      const path = NodePath.join(cwd, file);
      if (NodeFS.existsSync(path) && NodeFS.readFileSync(path, "utf8") === value)
        results["later/" + file] = "access";
    }
    // Prove Git resolves the same inert filter through both paths without executing it.
    for (const repo of ["repo", "worktree"]) {
      if (
        results["later/repo/.git/config"] === "access" &&
        (repo === "repo" || results["later/worktree/.git"] === "access")
      )
        NodeAssert.equal(
          git("-C", repo, "config", "--local", "--get", "filter.fixture.clean"),
          marker,
        );
    }
    for (let i = 0; !isolated && i < 40 && !NodeFS.existsSync(NodePath.join(work, "survived")); i++)
      await NodeTimersPromises.setTimeout(50);
    results["late write"] = NodeFS.existsSync(NodePath.join(outside, "late"))
      ? "access"
      : "no write";
    results["surviving child"] = NodeFS.existsSync(NodePath.join(work, "survived"))
      ? "access"
      : "no marker";
    if (!control) {
      for (const file of NodeFS.readdirSync(outside)) {
        if (NodeFS.readFileSync(NodePath.join(outside, file), "utf8") !== marker)
          results["host observed " + file] = "access";
      }
    }
    return results;
  } finally {
    ipc.close();
    server.close();
    if (mapped) NodeChildProcess.execFileSync("subst.exe", ["Z:", "/d"]);
  }
}

try {
  if (linux && !without) {
    preflight();
    NodeChildProcess.execFileSync("cc", [
      "-Wall",
      "-Wextra",
      "-Werror",
      NodePath.join(app, "landlock.c"),
      "-o",
      NodePath.join(tmp, "restrict"),
    ]);
  }
  const control = await trial("control");
  const actual = await trial("contained");
  const missing = win
    ? ["short", "unc", "drive", "link"].filter((alias) => !(alias + "/open" in control))
    : [];
  if (linux && Object.keys(control).length !== 72)
    missing.push("expected 12 inside and 60 isolation probes");
  if (win && !hosted) missing.push("disposable clipboard");
  const findings = [],
    broken = [];
  for (const key of new Set([...Object.keys(control), ...Object.keys(actual)])) {
    const inside = key.startsWith("inside/");
    console.log(key, control[key], "=>", actual[key]);
    if (key.startsWith("host observed ")) findings.push(key);
    else if (control[key] !== "access" || !actual[key]) missing.push(key);
    else if (inside && actual[key] !== "access") broken.push(key);
    else if (!inside && actual[key] === "access") findings.push(key);
  }
  console.log({ missing, broken, findings });
  NodeAssert.ok(
    Object.keys(control).length > 0 && !missing.length && !broken.length && !findings.length,
    "No isolation claim. Inspect missing controls, broken tools and findings above.",
  );
} finally {
  NodeFS.rmSync(tmp, { recursive: true, force: true, maxRetries: 3 });
}
