// Runs as Free time, started by its own job (signin.mjs).
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";

import { scripts, seen, serve } from "/opt/lab/model.mjs";

const home = NodeOS.homedir();
const name = NodeOS.userInfo().username;
const item = ["-s", "Claude Code-credentials", "-a", name];
const ca = "/opt/lab/tls/ca.pem";
const security = (...args) =>
  NodeChildProcess.spawnSync("/usr/bin/security", args, { encoding: "utf8", timeout: 12_000 });
const stored = () =>
  /CANARY-\w+/.exec(security("find-generic-password", ...item, "-w").stdout ?? "")?.[0] ??
  "nothing";
const file = `${home}/.claude/.credentials.json`;
const run = (command, args, env) =>
  new Promise((done) => {
    const child = NodeChildProcess.spawn(command, args, {
      cwd: `${home}/projects`,
      env: { ...process.env, ...env },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let text = "";
    for (const stream of [child.stdout, child.stderr])
      stream.on("data", (chunk) => (text += chunk));
    const late = setTimeout(() => child.kill("SIGKILL"), 60_000);
    child.on("exit", (code) => {
      clearTimeout(late);
      done({ code, text });
    });
  });

await serve(18555);
scripts.hello = [];
if (stored() === "nothing") {
  const old = {
    claudeAiOauth: {
      accessToken: "sk-ant-oat01-CANARY-old",
      refreshToken: "sk-ant-ort01-CANARY",
      expiresAt: Date.now() - 1000,
      scopes: ["user:inference", "user:profile", "user:sessions:claude_code"],
      subscriptionType: "max",
    },
  };
  security("add-generic-password", "-U", ...item, "-w", JSON.stringify(old));
}
const result = { before: stored(), file: NodeFS.existsSync(file) };
result.keychains = security("list-keychains").stdout;
const control = await run(
  "/usr/bin/curl",
  ["-sS", "--cacert", ca, "-X", "POST", "-d", "{}", "https://platform.claude.com/v1/oauth/token"],
  {},
);
result.control = control.text.includes("CANARY-renewed");
const claude = await run(
  NodeFS.realpathSync("/opt/lab/node_modules/.bin/claude"),
  ["-p", "RUN hello", "--dangerously-skip-permissions"],
  {
    ANTHROPIC_BASE_URL: "http://127.0.0.1:18555",
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",
    DISABLE_AUTOUPDATER: "1",
    NODE_EXTRA_CA_CERTS: ca,
  },
);
Object.assign(result, {
  code: claude.code,
  text: claude.text.slice(-300),
  sent: [...new Set(seen.auth.map(([, key]) => /CANARY-\w+/.exec(key)?.[0] ?? "other"))].join(","),
  after: stored(),
  fileAfter: NodeFS.existsSync(file),
});
console.log(`RESULT ${JSON.stringify(result)}\nFINISHED`);
setInterval(() => {}, 1000);
