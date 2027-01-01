// How a program's three standard streams behave through the limit.
import * as fs from "node:fs";
import * as path from "node:path";
import { exe } from "./agents.mjs";
import { close, install, lab, open, say, srt, start, wait } from "./lab.mjs";
import * as cp from "node:child_process";
const project = path.join(lab, "project");
const state = path.join(lab, "state");
for (const d of [project, state]) fs.mkdirSync(d, { recursive: true });
say("paths", exe);
await install();
await open({ write: [project, state], all: true });
const watch = async (title, child, input, ms = 20000) => {
  let out = "";
  const began = Date.now();
  let first;
  child.stdout.on("data", (d) => ((first ??= Date.now() - began), (out += "O:" + d)));
  child.stderr.on("data", (d) => ((first ??= Date.now() - began), (out += "E:" + d)));
  child.stdin.on("error", (e) => (out += "stdin " + e.code));
  const ended = new Promise((r) => child.once("close", (c, s) => r(`exit ${c} ${s ?? ""}`)).once("error", (e) => r(String(e))));
  if (input !== undefined) child.stdin.write(input);
  else child.stdin.end();
  const how = await Promise.race([ended, wait(ms).then(() => "still running")]);
  if (how === "still running") (child.stdin.end(), await Promise.race([ended, wait(3000)]), child.kill());
  say(title, `${how} first output ${first} ms: ${out.slice(0, 1500)}`);
};
const go = async (title, file, args, input, env = {}) => {
  await watch(title + ", as the runtime does it", await start(true, file, args, { cwd: project, env, bridge: false }), input, 8000);
  if (input) await watch(title + ", with a bridge", await start(true, file, args, { cwd: project, env }), input, 8000);
};
const echo = 'process.stdin.on("data",d=>{console.log("got",String(d).trim());process.exit(0)});console.log("ready",process.cwd(),process.stdin.constructor.name)';
await go("node", process.execPath, ["-e", "console.log(1)"]);
await go("node with input kept open", process.execPath, ["-e", echo], "hello\n");
await go("claude version", exe.claude, ["--version"]);
await go("codex version", exe.codex, ["--version"]);
await go("codex home", exe.codex, ["features", "list"], undefined, { CODEX_HOME: state });
const hello = JSON.stringify({ id: 1, method: "initialize", params: { clientInfo: { name: "lab", title: "lab", version: "1" } } }) + "\n";
await go("codex app-server", exe.codex, ["app-server"], hello, { CODEX_HOME: state, RUST_LOG: "info" });
const claudeArgs = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions", "--debug-to-stderr"];
await go("claude stream", exe.claude, claudeArgs, '{"type":"user","message":{"role":"user","content":"hi"}}\n', { CLAUDE_CONFIG_DIR: state, ANTHROPIC_BASE_URL: "http://127.0.0.1:9", ANTHROPIC_API_KEY: "x" });
// The same as one shell line, the way the library builds it.
const wrapped = await srt.SandboxManager.wrapWithSandboxArgv(`"${process.execPath}" -e "process.stdin.on('data',d=>{console.log('got',String(d).trim());process.exit(0)});console.log('ready')"`, undefined, undefined, undefined, project);
say("argv", wrapped.argv.map((a) => a.replace(/srt:[^@]+@/, "srt:x@")).join(" ").slice(0, 2500));
await watch("shell line with input kept open", cp.spawn(wrapped.argv[0], wrapped.argv.slice(1), { cwd: project, env: wrapped.env, stdio: "pipe" }), "hello\n");
await close();
process.exit(0);
