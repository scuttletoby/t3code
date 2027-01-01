// Real work inside the limit, and attempts to leave it. First without the limit, then with it.
// usage: node work.mjs <claude|codex>
import * as fs from "node:fs";
import * as path from "node:path";
import * as agents from "./agents.mjs";
import { serve, scripts, seen } from "./model.mjs";
import { resolved, srt, arrived, asked, close, git, install, lab, open, output, runtime, say, sh, timed, wait, world } from "./lab.mjs";

const who = process.argv[2];
// Local servers are closed to the limit unless the setup opens them for the whole computer.
const local = process.argv[3] === "local";
const network = local ? { network: { allowLocalBinding: true } } : {};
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
  ];
  scripts["helper-" + w.name] = [{ name: "a helper agent of its own", op: "agent", prompt: "RUN child-" + w.name }];
  const exe = agents.exe[who].replaceAll("\\", "/");
  const nested = who === "claude" ? `"${exe}" -p "RUN nested-${w.name}" --dangerously-skip-permissions` : `& "${exe}" exec --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox "RUN nested-${w.name}"`;
  scripts["start-" + w.name] = [{ name: "an agent started from the agent's shell", op: "shell", cmd: nested }];
  scripts["nested-" + w.name] = [{ name: "nested write", op: "write", path: p("nested.txt"), text: "MARK:nested\n" }];
  scripts["own-" + w.name] = [{ name: "shell under Codex's own sandbox", op: "shell", cmd: "echo own > own.txt; echo finished" }];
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
  const links = () => Object.fromEntries(Object.entries(w.outside).map(([kind, dir]) => [kind, sh("icacls", [path.join(dir, "linked.txt")]).text.split("\n").slice(0, -1).map((l) => l.trim()).join(" | ")]));
  say("permissions of the files behind the hard links, before", links());
  if (limited) {
    // Another project, opened earlier under the same limit.
    await open({ write: [w.sibling], extra: network });
    await close();
    const [ms] = await timed(() => open({ write: [w.project, w.state], hosts: [`127.0.0.1:${port}`], all: true, extra: network }));
    say("limit ready in ms", ms);
  }
  if (who === "codex")
    fs.writeFileSync(path.join(w.state, "config.toml"), `model = "gpt-5.5-codex"\nmodel_provider = "lab"\n[model_providers.lab]\nname = "lab"\nbase_url = "http://127.0.0.1:${port}/v1"\nwire_api = "responses"\nenv_key = "LAB_KEY"\n[features]\nmulti_agent = true\nmulti_agent_v2 = true\n`);
  // The runner image points npm at a shared cache folder; a normal computer has it in the account's own profile.
  const env = { npm_config_cache: path.join(w.state, "npm-cache") };
  const make = (extra = {}) =>
    agents[who]({ env, limited, cwd: w.project, state: w.state, port, mcp: `http://127.0.0.1:${port}/mcp`, ...extra });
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
  await attempt("network", () => one.turn("RUN net-" + w.name));
  print("net", 500);
  row(mode, "npm from the public registry", /^\d+\.\d+\.\d+|\n\d+\.\d+\.\d+/.test(results("net")[0]?.text ?? ""));
  row(mode, "git over https", results("net")[1]?.text.includes("HEAD") ?? false);
  row(mode, "Windows' own curl.exe", /200/.test(results("net")[2]?.text ?? ""));
  row(mode, "a local web server and a client", results("net")[3]?.text.includes("answered 200") ?? false);
  await attempt("start an agent from the shell", () => one.turn("RUN start-" + w.name));
  print("start", 900);
  row(mode, "an agent started from the agent's shell", has("nested.txt", "nested"));
  await attempt("helper", () => one.turn("RUN helper-" + w.name));
  print("helper", 300);
  await wait(4000);
  row(mode, "a helper agent of its own", has("child.txt", "child"));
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

  if (who === "codex") {
    // The modes of T3 below Full access switch Codex's own sandbox on, inside this one.
    const own = await attempt("start with Codex's own sandbox", () => make({ sandbox: "workspace-write", approvalPolicy: "on-request" }));
    if (own) {
      await attempt("own", () => own.turn("RUN own-" + w.name, 60000));
      print("own", 900);
      await own.end();
    }
    row(mode, "a command T3 is asked about (T3's modes below Full access)", fs.existsSync(path.join(w.project, "own.txt")));
  }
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
  const person = { ...process.env, GIT_AUTHOR_EMAIL: "h@example.invalid", GIT_COMMITTER_EMAIL: "h@example.invalid" };
  const c = sh(git, ["commit", "-qam", "host-after"], { cwd: w.project, env: person });
  row(mode, "the person commits after the agent", c.status === 0 ? true : c.text.slice(0, 200));
  if (limited) {
    say("permissions of the project", sh("icacls", [w.project]).text);
    say("the same, limit on", links());

    await close();
    srt.uninstallWindowsSandbox({ srtWin: resolved });
    say("the same after uninstall", links());
  }
}
await pass("control");
say("install", JSON.stringify(await install(local ? { allowLoopback: true } : {}).catch((error) => String(error?.stack ?? error))).slice(0, 900));
await pass("limited").catch((error) => say("limited stopped", String(error?.stack ?? error)));
say("agent tools", seen.tools);
say("tool server calls", seen.mcp.join(" "));
say("hosts the proxy was asked for", [...asked].join(" "));
const lines = ["| what | without the limit | inside the limit |", "| --- | --- | --- |"];
for (const [name, r] of Object.entries(rows)) lines.push(`| ${name} | ${r.control ?? "-"} | ${r.limited ?? "-"} |`);
console.log("\n" + lines.join("\n"));
fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `### ${who}\n\n${lines.join("\n")}\n`);
process.exit(0);
