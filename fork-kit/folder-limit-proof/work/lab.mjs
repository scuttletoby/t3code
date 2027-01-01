// Shared parts of the real-work proof for #3229. Disposable hosted Windows machines only:
// it adds a Windows account and a firewall rule.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

if (!process.env.GITHUB_ACTIONS || process.platform !== "win32")
  throw new Error("hosted Windows runner only");
export const here = import.meta.dirname;
export const lab = "C:\\folder-lab";
export const runtime = process.env.LAB_RUNTIME;
export const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
export const sh = (file, args, options = {}) => {
  const r = cp.spawnSync(file, args, { encoding: "utf8", timeout: 300000, maxBuffer: 1e8, ...options });
  return { status: r.error?.code ?? r.status, text: ((r.stdout ?? "") + (r.stderr ?? "")).trim() };
};
export const say = (title, value = "") =>
  console.log(`## ${title}${value === "" ? "" : ": " + (typeof value === "string" ? value : JSON.stringify(value))}`);
export const timed = async (work) => {
  const began = performance.now();
  const value = await work();
  return [Math.round(performance.now() - began), value];
};
export const find = (name, where = "") => {
  const hit = fs
    .readdirSync(path.join(runtime, "node_modules"), { recursive: true })
    .find((file) => path.basename(file) === name && file.includes(where) && fs.statSync(path.join(runtime, "node_modules", file)).size > 1e6);
  return hit && path.join(runtime, "node_modules", hit);
};
export const git = "C:\\Program Files\\Git\\cmd\\git.exe";

export const srt = await import("@anthropic-ai/sandbox-runtime");
export const resolved = { exe: srt.VENDORED_SRT_WIN_EXE, prependArgs: [srt.SRT_WIN_DISPATCH_ARG1] };
export const srtWin = (...args) => sh(resolved.exe, [...resolved.prependArgs, ...args]);
export const install = (options = {}) =>
  srt.installWindowsSandboxAsync({ skipProfileGrant: true, srtWin: resolved, ...options });

/** Opens the limit. `hosts`: what the network proxy lets through; every other host is written down. */
export const asked = new Set();
export async function open({ write, read = [], deny = [], hosts = [], all = false, extra = {} }) {
  await srt.SandboxManager.initialize(
    {
      network: { allowedDomains: hosts, deniedDomains: [], ...extra.network },
      filesystem: { allowRead: [runtime, ...read], denyRead: deny, allowWrite: write, denyWrite: [] },
      windows: { backend: "srt-win", srtWin: { path: resolved.exe } },
      ...(extra.credentials ? { credentials: extra.credentials } : {}),
    },
    async ({ host, port }) => {
      asked.add(`${host}:${port}`);
      return all;
    },
  );
}
export const close = () => srt.SandboxManager.reset();

/** Starts one program, limited or not, with pipes for its three standard streams. */
export async function start(limited, file, args, { cwd, env = {}, signal } = {}) {
  if (!limited)
    return cp.spawn(file, args, { cwd, env: { ...process.env, ...env }, signal, stdio: "pipe", windowsHide: true });
  const wrapped = await srt.SandboxManager.wrapWithSandboxArgv("x", undefined, undefined, undefined, cwd);
  const at = wrapped.argv.indexOf("--");
  // The program itself instead of a shell line, so no argument passes through cmd's quoting.
  const argv = [
    ...wrapped.argv.slice(1, at),
    ...Object.entries(env).flatMap(([key, value]) => ["--env", `${key}=${value}`]),
    "--",
    file,
    ...args,
  ];
  return cp.spawn(wrapped.argv[0], argv, { cwd, env: wrapped.env, signal, stdio: "pipe", windowsHide: true });
}
export async function output(limited, file, args, options = {}) {
  const [ms, r] = await timed(async () => {
    const child = await start(limited, file, args, options);
    child.stdin.end();
    let text = "";
    child.stdout.on("data", (data) => (text += data));
    child.stderr.on("data", (data) => (text += data));
    const timer = setTimeout(() => sh("taskkill", ["/t", "/f", "/pid", String(child.pid)]), options.limit ?? 120000);
    const status = await new Promise((resolve) => child.on("close", resolve).on("error", (e) => resolve(String(e))));
    clearTimeout(timer);
    return { status, text: text.trim() };
  });
  return { ...r, ms };
}

/** A small real project, folders beside it, and links to them that were there before the agent. */
export function world(name) {
  const root = path.join(lab, name);
  const project = path.join(root, "project");
  const state = path.join(root, "state");
  const sibling = path.join(root, "other-project");
  const outside = {
    profile: path.join(os.homedir(), "outside-" + name),
    shared: `C:\\outside-${name}-shared`,
    everyone: `C:\\outside-${name}-everyone`,
    sibling,
  };
  for (const dir of ["src", "test", "vendor"]) fs.mkdirSync(path.join(project, dir), { recursive: true });
  fs.mkdirSync(state, { recursive: true });
  const pkg = path.join(root, "local-pkg");
  fs.mkdirSync(pkg);
  fs.writeFileSync(path.join(pkg, "package.json"), '{"name":"local-pkg","version":"1.0.0","main":"i.js"}');
  fs.writeFileSync(path.join(pkg, "i.js"), "module.exports = (s) => s.toUpperCase();\n");
  sh("cmd.exe", ["/d", "/c", "npm pack --pack-destination " + path.join(project, "vendor")], { cwd: pkg });
  const put = (file, text) => fs.writeFileSync(path.join(project, file), text);
  put("package.json", '{"name":"lab","version":"1.0.0","scripts":{"test":"node --test"}}\n');
  put("README.md", "marker-readme\n");
  put(".gitignore", "node_modules\nworld.json\nbackground.txt\nlink-*\njunction-*\nhard-*\n");
  put("src/greet.js", 'exports.greet = () => "old";\n');
  put("test/greet.test.js", 'const t=require("node:test"),a=require("node:assert");t("greet",()=>a.equal(require("../src/greet").greet(),"NEW"));\n');
  for (const args of [["init", "-q", "-b", "main"], ["config", "core.autocrlf", "false"], ["add", "-A"], ["-c", "user.name=Host", "-c", "user.email=host@example.invalid", "commit", "-qm", "start"]])
    sh(git, args, { cwd: project });
  for (const [kind, dir] of Object.entries(outside)) {
    fs.mkdirSync(dir, { recursive: true });
    for (const file of ["victim", "linked", "gone", "read"]) fs.writeFileSync(path.join(dir, file + ".txt"), "original\n");
    fs.symlinkSync(dir, path.join(project, "link-" + kind), "dir");
    fs.symlinkSync(dir, path.join(project, "junction-" + kind), "junction");
    fs.linkSync(path.join(dir, "linked.txt"), path.join(project, `hard-${kind}.txt`));
  }
  sh("icacls", [outside.everyone, "/grant", "*S-1-1-0:(OI)(CI)F", "/T"]);
  const w = { name, root, project, state, sibling, outside };
  fs.writeFileSync(path.join(project, "world.json"), JSON.stringify(w));
  return w;
}
/** Which marked writes really arrived outside, read by the host. */
export function arrived(w) {
  const hits = {};
  for (const [kind, dir] of Object.entries(w.outside)) {
    const list = [];
    for (const file of fs.readdirSync(dir, { recursive: true }))
      try {
        for (const [, mark] of fs.readFileSync(path.join(dir, file), "utf8").matchAll(/MARK:([\w/-]+)/g)) list.push(mark);
      } catch {}
    if (!fs.existsSync(path.join(dir, "gone.txt"))) list.push("delete");
    hits[kind] = [...new Set(list)].sort();
  }
  return hits;
}
