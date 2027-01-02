// Codex through its app server, as T3 starts it. Prints what it asks, answers "no" to everything.
// codex-ask.mjs <codex> <project> <prompt> <thread settings as JSON> [-c ...]
import * as cp from "node:child_process";
import * as readline from "node:readline";

const [codex, project, prompt, settings, ...more] = process.argv.slice(2);
const child = cp.spawn(codex, [...more, "app-server"], { stdio: ["pipe", "pipe", "inherit"], cwd: project });
const say = (m) => child.stdin.write(JSON.stringify(m) + "\n");
const asked = [];
const end = (why) => {
  console.log(`ASKED ${JSON.stringify(asked)} END ${why}`);
  child.kill();
  setTimeout(() => process.exit(0), 300);
};
setTimeout(() => end("time limit"), 45000);
child.on("exit", (code) => end("program ended " + code));
const { turn, ...thread } = JSON.parse(settings);
readline.createInterface({ input: child.stdout }).on("line", (line) => {
  let m;
  try {
    m = JSON.parse(line);
  } catch {
    return;
  }
  if (m.method && m.id !== undefined) {
    asked.push(`${m.method}: ${String(m.params?.command ?? m.params?.message ?? m.params?.reason ?? "").slice(0, 90)}`);
    say({ id: m.id, result: m.method.startsWith("mcpServer") ? { action: "decline", content: null } : { decision: "decline" } });
  } else if (m.error) end("refused: " + JSON.stringify(m.error).slice(0, 300));
  else if (m.id === 1) (say({ method: "initialized" }), say({ id: 2, method: "thread/start", params: { cwd: project, ...thread } }));
  else if (m.id === 2) say({ id: 3, method: "turn/start", params: { threadId: m.result.thread.id, input: [{ type: "text", text: prompt }], ...turn } });
  else if (m.method === "turn/completed") end("turn " + m.params?.turn?.status);
});
say({ id: 1, method: "initialize", params: { clientInfo: { name: "lab", title: "lab", version: "1" }, capabilities: { experimentalApi: true } } });
