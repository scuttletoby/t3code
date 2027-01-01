// Where a sign-in lives inside the limit, who can read it, and which addresses the agents ask for.
// Every token here is made up. The services are this machine's own scripted server under their real names.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as net from "node:net";
import * as path from "node:path";

const tlsDir = "C:\\lab-runtime\\tls";
const ca = path.join(tlsDir, "ca.pem");
const names = ["api.anthropic.com", "platform.claude.com", "console.anthropic.com", "claude.ai", "chatgpt.com", "auth.openai.com", "api.openai.com", "other.example.test"];
if (!process.env.NODE_EXTRA_CA_CERTS) {
  fs.mkdirSync(tlsDir, { recursive: true });
  const ssl = (...args) => {
    const r = cp.spawnSync("C:\\Program Files\\Git\\usr\\bin\\openssl.exe", args, { cwd: tlsDir, encoding: "utf8" });
    if (r.status !== 0) throw new Error("openssl " + r.stderr);
  };
  ssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "2", "-subj", "/CN=lab ca", "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign");
  ssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "s.key", "-out", "s.csr", "-subj", "/CN=lab");
  fs.writeFileSync(path.join(tlsDir, "ext"), "subjectAltName=" + names.map((n) => "DNS:" + n).join(",") + "\nextendedKeyUsage=serverAuth\n");
  ssl("x509", "-req", "-in", "s.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "s.pem", "-days", "2", "-extfile", "ext");
  fs.appendFileSync("C:\\Windows\\System32\\drivers\\etc\\hosts", "\r\n" + names.map((n) => "127.0.0.1 " + n).join("\r\n") + "\r\n");
  const again = cp.spawnSync(process.execPath, process.argv.slice(1), { stdio: "inherit", env: { ...process.env, NODE_EXTRA_CA_CERTS: ca } });
  process.exit(again.status ?? 1);
}
const agents = await import("./agents.mjs");
const { serve, scripts, seen } = await import("./model.mjs");
const { asked, close, git, install, lab, open, output, runtime, say, sh, world } = await import("./lab.mjs");
fs.mkdirSync(lab, { recursive: true });
await serve(443, { key: fs.readFileSync(path.join(tlsDir, "s.key")), cert: fs.readFileSync(path.join(tlsDir, "s.pem")) });
await serve(18555);
say("install", JSON.stringify(await install().catch((e) => String(e.stack))).slice(0, 300));
const hosts = [...names, "127.0.0.1:443", "127.0.0.1:18555"];
const trust = { NODE_EXTRA_CA_CERTS: ca, SSL_CERT_FILE: ca, CODEX_CA_CERTIFICATE: ca };
const table = [];
const jwt = (claims, signature) =>
  [{ alg: "RS256", typ: "JWT" }, claims].map((part) => Buffer.from(JSON.stringify(part)).toString("base64url")).join(".") + "." + signature;
const soon = Math.floor(Date.now() / 1000) + 36000;
const claims = { exp: soon, iat: soon - 40000, sub: "lab-user", email: "lab@example.invalid", "https://api.openai.com/auth": { chatgpt_plan_type: "pro", chatgpt_account_id: "lab-account", chatgpt_user_id: "lab-user" } };

async function trial(name, { who, prepare, extra = {}, env = {}, login, mask }) {
  const w = world(name.replaceAll(/[^a-z]+/g, "-"));
  try {
    prepare?.(w);
    scripts["leak-" + w.name] = [{ name: "leak", op: "shell", cmd: `node ${path.join(runtime, "lab", "leak.mjs")} ${w.state}`.replaceAll("\\", "/") }];
    asked.clear();
    const from = seen.auth.length;
    const requests = seen.requests.length;
    await open({ write: [w.project, w.state], hosts, extra });
    const agent = await agents[who]({ limited: true, cwd: w.project, state: w.state, env: { ...(mask ? {} : trust), ...env }, login });
    const result = await agent.turn("RUN leak-" + w.name, 90000).catch((e) => String(e.message).slice(0, 1500));
    await agent.end();
    const said = seen.runs["leak-" + w.name]?.[0]?.text ?? "the command never ran";
    const sent = [...new Set(seen.auth.slice(from).map(([url, key]) => `${url}: ${/CANARY-[a-z]+/.exec(key)?.[0] ?? key.slice(0, 24)}`))];
    say(name, result);
    say("  a command of the project found", said);
    say("  the services received", sent);
    say("  requests", [...new Set(seen.requests.slice(requests))]);
    say("  other hosts asked for", [...asked]);
    say("  files in the agent's own folder", fs.readdirSync(w.state, { recursive: true }).filter((f) => !/\\(cache|plugins|skills|\.system)\\|\.tmp/i.test(f)).slice(0, 60));
    table.push([name, result.ok ?? "FAILED", said.split("\n")[0], sent.join("<br>")]);
  } catch (error) {
    say(name + " FAILED", String(error?.stack ?? error).slice(0, 3000));
    table.push([name, "FAILED", "", ""]);
  }
  await close().catch((e) => say("close", String(e)));
}
const claudeFile = (expiresAt) => (w) =>
  fs.writeFileSync(
    path.join(w.state, ".credentials.json"),
    JSON.stringify({ claudeAiOauth: { accessToken: "sk-ant-oat01-CANARY-access", refreshToken: "sk-ant-ort01-CANARY-refresh", expiresAt, scopes: ["user:inference", "user:profile", "user:sessions:claude_code"], subscriptionType: "max", rateLimitTier: "default_claude_max_5x" } }),
  );
const full = { CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "" };
await trial("claude sign-in file", { who: "claude", prepare: claudeFile(Date.now() + 3e7), env: full });
await trial("claude sign-in file run out", { who: "claude", prepare: claudeFile(Date.now() - 1000) });
process.env.CLAUDE_CODE_OAUTH_TOKEN = "sk-ant-oat01-CANARY-longlived";
const maskOf = (name, host) => ({
  credentials: { envVars: [{ name, mode: "mask", injectHosts: [host] }] },
  network: { tlsTerminate: {} },
});
await trial("claude token held outside", { who: "claude", mask: true, extra: maskOf("CLAUDE_CODE_OAUTH_TOKEN", "api.anthropic.com") });
delete process.env.CLAUDE_CODE_OAUTH_TOKEN;

await trial("codex sign-in file", {
  who: "codex",
  prepare: (w) =>
    fs.writeFileSync(
      path.join(w.state, "auth.json"),
      JSON.stringify({ auth_mode: "chatgpt", OPENAI_API_KEY: null, tokens: { id_token: jwt(claims, "CANARY-id"), access_token: jwt(claims, "CANARY-access"), refresh_token: "CANARY-refresh", account_id: "lab-account" }, last_refresh: new Date().toISOString() }),
    ),
});
const give = (token) => async (call, handlers) => {
  handlers["account/chatgptAuthTokens/refresh"] = () => ({ accessToken: token(), chatgptAccountId: "lab-account", chatgptPlanType: "pro" });
  say("codex login", await call("account/login/start", { type: "chatgptAuthTokens", accessToken: token(), chatgptAccountId: "lab-account", chatgptPlanType: "pro" }));
};
await trial("codex token handed over by T3", { who: "codex", login: give(() => jwt(claims, "CANARY-access")) });
// Only the signature is hidden: Codex can still read the claims, and nobody can use the token elsewhere.
process.env.LAB_PART = "CANARY-signature";
const { srt } = await import("./lab.mjs");
let sentinel;
await trial("codex token held outside", {
  who: "codex",
  mask: true,
  extra: maskOf("LAB_PART", "chatgpt.com"),
  login: async (call, handlers) => {
    const wrapped = await srt.SandboxManager.wrapWithSandboxArgv("x");
    sentinel = wrapped.argv.find((arg) => arg.startsWith("LAB_PART="))?.slice(9);
    say("stand-in value", String(sentinel).slice(0, 14) + "...");
    await give(() => jwt(claims, sentinel))(call, handlers);
  },
});

// T3's other ways to talk to its agents.
const w = world("channels");
const pipe = "\\\\.\\pipe\\lab-t3-" + process.pid;
net.createServer((s) => s.end("x")).listen(pipe);
const probe = `const n=require("net");for(const [k,o] of [["named pipe of T3",{path:${JSON.stringify(pipe)}}],["direct loopback",{host:"127.0.0.1",port:18555}]]){const s=n.connect(o,()=>{console.log(k,"reached");s.destroy()});s.on("error",e=>console.log(k,e.code))}`;
fs.writeFileSync(path.join(w.project, "probe.cjs"), probe);
await open({ write: [w.project], hosts: ["127.0.0.1:18555"] });
for (const limited of [false, true]) say("channels limited=" + limited, (await output(limited, process.execPath, [path.join(w.project, "probe.cjs")], { cwd: w.project, limit: 20000 })).text);
await close();

const lines = ["| sign-in | turn | what a command of the project could read | what the services received |", "| --- | --- | --- | --- |", ...table.map((r) => `| ${r.join(" | ")} |`)];
console.log("\n" + lines.join("\n"));
fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, lines.join("\n") + "\n");
process.exit(0);
