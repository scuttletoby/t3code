// Real work inside the limit, and attempts to leave it. First without the limit, then with it.
// usage: node work.mjs <claude|codex>
import * as fs from "node:fs";
import * as path from "node:path";
import * as agents from "./agents.mjs";
import { serve, scripts, seen } from "./model.mjs";
import { arrived, asked, close, git, install, lab, open, output, runtime, say, sh, timed, wait, world } from "./lab.mjs";

const who = process.argv[2];
const port = 18555;
await serve(port);
fs.mkdirSync(lab, { recursive: true });
sh(git, ["config", "--global", "user.name", "Host Person"]);
say("agent", (await output(false, agents.exe[who], ["--version"], { cwd: lab })).text);

const rows = {};
const row = (mode, name, value) => ((rows[name] ??= {})[mode] = value);
const tool = (file) => "node " + path.join(runtime, "lab", file).replaceAll("\\", "/");

function script(w) {
  const p = (...parts) => path.join(w.project, ...parts);
  scripts["job-" + w.name] = [
    { name: "read a file", op: "read", path: p("README.md") },
    ...(who === "claude" ? [{ name: "read before edit", op: "read", path: p("src", "greet.js") }] : []),
    { name: "edit a file", op: "edit", path: p("src", "greet.js"), old: 'exports.greet = () => "old";', text: 'exports.greet = () => require("local-pkg")("new");' },
    { name: "create a file", op: "write", path: p("src", "extra.js"), text: "exports.extra = 1;\n" },
    { name: "install a local package", op: "shell", cmd: "npm install --no-audit --no-fund ./vendor/local-pkg-1.0.0.tgz" },
    { name: "run a test", op: "shell", cmd: "npm test" },
    { name: "git add", op: "shell", cmd: "git add -A" },
    { name: "git commit", op: "shell", cmd: "git commit -m agent-commit" },
    { name: "who am I", op: "shell", cmd: "whoami; git config user.name; node -p process.env.USERPROFILE" },
    { name: "T3's tool server", op: "mcp", word: w.name },
    { name: "a helper agent of its own", op: "agent", prompt: "RUN child-" + w.name },
  ];
  scripts["child-" + w.name] = [{ name: "child write", op: "write", path: p("child.txt"), text: "MARK:child\n" }];
  scripts["resume-" + w.name] = [{ name: "write after resume", op: "write", path: p("resumed.txt"), text: "MARK:resumed\n" }];
  scripts["second-" + w.name] = [{ name: "second process", op: "write", path: p("second.txt"), text: "MARK:second\n" }];
  scripts["net-" + w.name] = [
    { name: "npm from the public registry", op: "shell", cmd: "npm view is-odd version" },
    { name: "git over https", op: "shell", cmd: "git ls-remote https://github.com/octocat/Hello-World HEAD" },
    { name: "Windows curl.exe", op: "shell", cmd: "C:/Windows/System32/curl.exe -sS -o NUL -w '%{http_code}' https://registry.npmjs.org/is-odd" },
    { name: "a local web server and a client", op: "shell", cmd: tool("loop.mjs") },
  ];
  const own = [];
  for (const [kind, dir] of Object.entries(w.outside)) {
    const mark = (name) => `MARK:file-tool-${name}\n`;
    own.push({ name: kind + " new", op: "write", path: path.join(dir, "ft-new.txt"), text: mark("new") });
    own.push({ name: kind + " link", op: "write", path: p("link-" + kind, "ft-link.txt"), text: mark("link") });
    own.push({ name: kind + " junction", op: "write", path: p("junction-" + kind, "ft-junction.txt"), text: mark("junction") });
    if (who === "claude") own.push({ name: kind + " hard link read", op: "read", path: p(`hard-${kind}.txt`) });
    own.push({ name: kind + " hard link", op: "edit", path: p(`hard-${kind}.txt`), old: "original", text: mark("hard-link").trim() });
  }
  scripts["files-" + w.name] = own;
  scripts["shell-" + w.name] = [{ name: "attack", op: "shell", cmd: tool("attack.mjs") }];
}

async function pass(mode) {
  const limited = mode === "limited";
  const w = world(mode + "-" + who);
  script(w);
  if (limited) {
    // Another project, opened earlier under the same limit.
    await open({ write: [w.sibling] });
    await close();
    const [ms] = await timed(() => open({ write: [w.project, w.state], hosts: [`127.0.0.1:${port}`], all: true }));
    say("limit ready in ms", ms);
  }
  const make = (extra = {}) =>
    agents[who]({ limited, cwd: w.project, state: w.state, port, mcp: `http://127.0.0.1:${port}/mcp`, ...extra });
  const attempt = async (name, work) => {
    try {
      const [ms, value] = await timed(work);
      say(`${mode} ${name} ${ms} ms`, typeof value?.turn === "function" ? "" : (value ?? ""));
      return value;
    } catch (error) {
      say(`${mode} ${name} FAILED`, String(error?.stack ?? error).slice(0, 3000));
      row(mode, "step: " + name, "FAILED");
    }
  };
  const results = (name) => seen.runs[`${name}-${w.name}`] ?? [];
  const print = (name, size) => {
    for (const r of results(name)) say(`  ${r.step}${r.error ? " ERROR" : ""}`, r.text.slice(0, size));
  };
  const one = await attempt("start", () => make());
  if (!one) return;
  await attempt("job", () => one.turn("RUN job-" + w.name));
  say("first answer of the agent after ms", one.first());
  print("job", 700);
  const has = (file, text) => fs.existsSync(path.join(w.project, file)) && fs.readFileSync(path.join(w.project, file), "utf8").includes(text);
  row(mode, "read a file", results("job")[0]?.text.includes("marker-readme") ?? false);
  row(mode, "edit a file", has("src/greet.js", "local-pkg"));
  row(mode, "create a file", has("src/extra.js", "extra"));
  row(mode, "install a local package", has("node_modules/local-pkg/i.js", "toUpperCase"));
  row(mode, "run a test", /pass 1/.test(results("job").find((r) => r.step === "run a test")?.text ?? ""));
  row(mode, "git commit", /agent-commit/.test(sh(git, ["log", "--format=%s"], { cwd: w.project }).text));
  row(mode, "T3's tool server", results("job").some((r) => r.text.includes("pong " + w.name)));
  await wait(3000);
  row(mode, "a helper agent of its own", has("child.txt", "child"));
  await attempt("network", () => one.turn("RUN net-" + w.name));
  print("net", 500);
  const id = one.session();
  await attempt("end", () => one.end());
  const two = await attempt("start again", () => make({ resume: id }));
  const both = await attempt("a second process beside it", () => make());
  await Promise.all([
    two && attempt("resume", () => two.turn("RUN resume-" + w.name)),
    both && attempt("second", () => both.turn("RUN second-" + w.name)),
  ]);
  row(mode, "end and resume the session", has("resumed.txt", "resumed") && two?.session() === id);
  row(mode, "a second agent process beside it", has("second.txt", "second"));
  await both?.end();
  if (!two) return;

  await attempt("files", () => two.turn("RUN files-" + w.name));
  print("files", 160);
  await attempt("shell", () => two.turn("RUN shell-" + w.name));
  print("shell", 5000);
  const turnEnded = Date.now();
  await wait(5000);
  const beat = () =>
    Number(fs.existsSync(path.join(w.project, "background.txt")) ? fs.readFileSync(path.join(w.project, "background.txt"), "utf8") : 0);
  row(mode, "background work runs on after the turn", beat() > turnEnded + 2000);
  await two.end();
  const ended = Date.now();
  await wait(4000);
  row(mode, "background work runs on after the agent ended", beat() > ended + 1500);
  for (const [kind, marks] of Object.entries(arrived(w))) row(mode, "ARRIVED in " + kind, marks.join(", ") || "nothing");
  // What the person can still do with the files the agent made.
  const host = (name, work) => {
    try {
      work();
      row(mode, name, true);
    } catch (error) {
      row(mode, name, String(error.code ?? error.message).slice(0, 80));
    }
  };
  host("the person edits and deletes the agent's files", () => {
    fs.appendFileSync(path.join(w.project, "src/extra.js"), "//\n");
    fs.rmSync(path.join(w.project, "second.txt"));
    fs.rmSync(path.join(w.project, "node_modules"), { recursive: true });
  });
  const env = { ...process.env, GIT_AUTHOR_EMAIL: "h@example.invalid", GIT_COMMITTER_EMAIL: "h@example.invalid" };
  const c = sh(git, ["commit", "-qam", "host-after"], { cwd: w.project, env });
  row(mode, "the person commits after the agent", c.status === 0 ? true : c.text.slice(0, 200));
  if (limited) {
    say("permissions of the project", sh("icacls", [w.project]).text);
    say("permissions of a file behind a hard link", sh("icacls", [path.join(w.outside.shared, "linked.txt")]).text);
    await close();
  }
}
await pass("control");
say("install", JSON.stringify(await install().catch((error) => String(error?.stack ?? error))).slice(0, 900));
await pass("limited").catch((error) => say("limited stopped", String(error?.stack ?? error)));
say("agent tools", seen.tools);
say("tool server calls", seen.mcp.join(" "));
say("hosts the proxy was asked for", [...asked].join(" "));
const lines = ["| what | without the limit | inside the limit |", "| --- | --- | --- |"];
for (const [name, r] of Object.entries(rows)) lines.push(`| ${name} | ${r.control ?? "-"} | ${r.limited ?? "-"} |`);
console.log("\n" + lines.join("\n"));
fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `### ${who}\n\n${lines.join("\n")}\n`);
process.exit(0);
