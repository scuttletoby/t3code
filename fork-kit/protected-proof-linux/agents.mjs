// Real Claude and Codex in Full access against the scripted model: one file with the agent's own tool, one command.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import { scripts, serve } from "./model.mjs";
await serve(18555);
const home = process.env.HOME, root = home + "/work/agents";
fs.mkdirSync(root, { recursive: true });
const run = (file, args, more) => new Promise((ok) => {
  const c = cp.spawn(file, args, { cwd: root, env: { ...process.env, ...more }, stdio: ["ignore", "pipe", "pipe"] });
  let t = "";
  c.stdout.on("data", (d) => (t += d)); c.stderr.on("data", (d) => (t += d));
  c.on("error", (e) => ok([-1, String(e)])); c.on("exit", (code) => ok([code, t]));
  setTimeout(() => c.kill(), 80000);
});
let good = true;
for (const who of ["claude", "codex"]) {
  scripts["job-" + who] = [{ op: "write", path: `${root}/${who}-file.txt`, text: "x\n" }, { op: "shell", cmd: `id -un > ${root}/${who}-shell.txt` }];
  const state = `${home}/${who}-state`;
  fs.mkdirSync(state, { recursive: true });
  const [code, text] = who === "claude"
    ? await run("claude", ["-p", "RUN job-claude", "--dangerously-skip-permissions"], { ANTHROPIC_BASE_URL: "http://127.0.0.1:18555", ANTHROPIC_API_KEY: "lab-key", CLAUDE_CONFIG_DIR: state, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1" })
    : await run("codex", ["exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "-c", 'model_provider="lab"', "-c", 'model="gpt-5.5-codex"', "-c", 'model_providers.lab={name="lab",base_url="http://127.0.0.1:18555/v1",wire_api="responses",env_key="LAB_KEY"}', "RUN job-codex"], { CODEX_HOME: state, LAB_KEY: "lab-key" });
  const has = (f) => fs.existsSync(`${root}/${who}-${f}.txt`);
  const ok = has("file") && has("shell");
  good &&= ok;
  console.log(`${who}: exit ${code}, file tool ${has("file")}, command as ${has("shell") ? fs.readFileSync(`${root}/${who}-shell.txt`, "utf8").trim() : "-"} ${ok ? "" : text.slice(-400)}`);
}
process.exit(good ? 0 : 1);
