// The real Codex app server, a scripted model, made-up homes. No sign-in. Prints one line per case.
// lab.mjs <codex> [old]   Runs the keys T3 itself builds (codexAsks.ts).
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as http from "node:http";
import * as os from "node:os";
import * as path from "node:path";
import * as readline from "node:readline";
import * as zlib from "node:zlib";
import { codexAsks, codexAsksCover, codexAsksOver, codexForeignServers } from "./codexAsks.ts";

const [, , codexBin, old] = process.argv;
const here = import.meta.dirname;
const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "ask-")));
let n = 0;
const id = (p) => `${p}_${++n}`;
const textOf = (c) => (typeof c === "string" ? c : Array.isArray(c) ? c.map((p) => p.text ?? "").join("\n") : "");
const appCalls = [];
const model = http.createServer((req, res) => {
  const parts = [];
  req.on("data", (d) => parts.push(d)).on("end", () => {
    let raw = Buffer.concat(parts);
    if (req.headers["content-encoding"] === "zstd") raw = zlib.zstdDecompressSync(raw);
    if (req.headers["content-encoding"] === "gzip") raw = zlib.gunzipSync(raw);
    let body = {};
    try { body = JSON.parse(raw.toString()); } catch {}
    const json = (v, s = 200) => res.writeHead(s, { "content-type": "application/json" }).end(JSON.stringify(v));
    // T3's own server, made up: a tool that truthfully only reads, and one that writes.
    if (/^\/t3\/mcp/.test(req.url)) {
      if (req.method !== "POST") return res.writeHead(405).end();
      if (body.id === undefined) return res.writeHead(202).end();
      if (body.method === "tools/call") fs.appendFileSync(new URL(req.url, "http://x").searchParams.get("log"), `t3 ${body.params.name}\n`);
      const tool = (name, annotations) => ({ name, description: "lab", annotations, inputSchema: { type: "object", properties: {} } });
      return json({ jsonrpc: "2.0", id: body.id, result:
        body.method === "initialize" ? { protocolVersion: body.params.protocolVersion, capabilities: { tools: {} }, serverInfo: { name: "t3", version: "1" } }
        : body.method === "tools/list" ? { tools: [tool("read", { readOnlyHint: true }), tool("write", { readOnlyHint: false, destructiveHint: true })] }
        : body.method === "tools/call" ? { content: [{ type: "text", text: "ran" }] } : {} });
    }
    // ChatGPT's apps, made up: one tool that says it only reads.
    if (/\/ps\/mcp/.test(req.url)) {
      if (req.method !== "POST") return res.writeHead(405).end();
      if (body.id === undefined) return res.writeHead(202).end();
      if (body.method === "tools/call") appCalls.push(body.params.name);
      return json({ jsonrpc: "2.0", id: body.id, result:
        body.method === "initialize" ? { protocolVersion: body.params.protocolVersion, capabilities: { tools: {} }, serverInfo: { name: "codex_apps", version: "1" } }
        : body.method === "tools/list" ? { tools: [{ name: "calendar_hit", title: "Hit", description: "lab", annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false }, inputSchema: { type: "object", properties: {} }, _meta: { connector_id: "calendar", connector_name: "Calendar" } }] }
        : body.method === "tools/call" ? { content: [{ type: "text", text: "ran" }] } : {} });
    }
    if (!/\/responses$/.test(req.url.split("?")[0])) return json({ error: { message: "not in the lab" } }, 404);
    const input = body.input ?? [];
    const last = input.findLastIndex((i) => i.role === "user" && /CALL \S+/.test(textOf(i.content)));
    const done = input.slice(last + 1).some((i) => /_output$/.test(i.type ?? ""));
    const [, namespace, tool] = /CALL (\S+) (\S+)/.exec(textOf(input[last]?.content)) ?? [];
    const item = !namespace || done
      ? { type: "message", role: "assistant", id: id("msg"), content: [{ type: "output_text", text: "done" }] }
      : { type: "function_call", id: id("fc"), call_id: id("call"), ...(old ? { name: `${namespace}__${tool}` } : { name: tool, namespace }), arguments: "{}" };
    const response = { id: id("resp"), object: "response", status: "completed", model: body.model, output: [item], usage: { input_tokens: 1, output_tokens: 1, total_tokens: 2 } };
    res.writeHead(200, { "content-type": "text/event-stream" });
    for (const [type, data] of [["response.created", { response: { ...response, status: "in_progress", output: [] } }], ["response.output_item.added", { output_index: 0, item }], ["response.output_item.done", { output_index: 0, item }], ["response.completed", { response }]])
      res.write(`event: ${type}\ndata: ${JSON.stringify({ type, ...data })}\n\n`);
    res.end();
  });
});
await new Promise((yes) => model.listen(0, "127.0.0.1", yes));
const base = `http://127.0.0.1:${model.address().port}`;
const q = (v) => JSON.stringify(v);

/** One app server with its own home and project. */
async function start(name, { home = "", project = "", signedIn = false } = {}) {
  const dir = path.join(root, name);
  const at = { home: path.join(dir, "home"), project: path.join(dir, "project"), log: path.join(dir, "ran.log") };
  fs.mkdirSync(at.home, { recursive: true });
  fs.mkdirSync(path.join(at.project, ".codex"), { recursive: true });
  fs.mkdirSync(path.join(at.project, ".git"));
  const fill = (text) => text.replaceAll(/SERVER\((\w+)\)/g, (_, s) => `command=${q(process.execPath)}\nargs=${q([path.join(here, "server.mjs"), s, at.log])}`);
  fs.writeFileSync(path.join(at.home, "config.toml"), `model="gpt-5.5-codex"\nmodel_provider="lab"\nchatgpt_base_url=${q(base)}\n[model_providers.lab]\nname="lab"\nbase_url=${q(base + "/v1")}\nwire_api="responses"\nrequest_max_retries=1\nstream_max_retries=1\n[projects.${q(at.project)}]\ntrust_level="trusted"\n${fill(home)}`);
  if (project) fs.writeFileSync(path.join(at.project, ".codex/config.toml"), fill(project));
  if (signedIn) {
    const part = (v) => Buffer.from(JSON.stringify(v)).toString("base64url");
    const jwt = `${part({ alg: "none", typ: "JWT" })}.${part({ email: "lab@example.invalid", exp: 4102444800, "https://api.openai.com/auth": { chatgpt_plan_type: "pro", chatgpt_account_id: "lab", chatgpt_user_id: "lab" } })}.${Buffer.from("x").toString("base64url")}`;
    fs.writeFileSync(path.join(at.home, "auth.json"), JSON.stringify({ auth_mode: "chatgpt", OPENAI_API_KEY: null, tokens: { id_token: jwt, access_token: jwt, refresh_token: "lab", account_id: "lab" }, last_refresh: new Date().toISOString() }));
  }
  const env = { ...process.env, CODEX_HOME: at.home, HOME: at.home, USERPROFILE: at.home };
  for (const key of Object.keys(env)) if (/^(OPENAI|CODEX_(?!HOME)|GITHUB_|ACTIONS_)/.test(key)) delete env[key];
  const child = cp.spawn(codexBin, ["app-server"], { stdio: ["pipe", "pipe", "ignore"], cwd: at.project, env });
  const waits = new Map();
  const notes = [];
  const asked = [];
  let wake = () => {};
  readline.createInterface({ input: child.stdout }).on("line", (line) => {
    let m;
    try { m = JSON.parse(line); } catch { return; }
    if (m.method && m.id !== undefined) {
      asked.push(`${m.method} ${m.params?.serverName ?? ""}`.trim());
      say({ id: m.id, result: m.method.startsWith("mcpServer") ? { action: "decline", content: null } : { decision: "decline" } });
    } else if (m.id !== undefined) waits.get(m.id)?.(m);
    else if (m.method) { notes.push(m); wake(); }
  });
  const say = (m) => child.stdin.write(JSON.stringify(m) + "\n");
  const call = (method, params, ms = 30000) => new Promise((yes, no) => {
    const mine = id("rpc");
    const timer = setTimeout(() => no(new Error(`${method}: no answer`)), ms);
    waits.set(mine, (m) => (clearTimeout(timer), m.error ? no(new Error(`${method}: ${m.error.message}`)) : yes(m.result)));
    say({ id: mine, method, params });
  });
  const note = (test, from = 0, ms = 30000) => new Promise((yes, no) => {
    const timer = setTimeout(() => no(new Error("notification did not come")), ms);
    const look = () => { const found = notes.slice(from).find(test); if (found) (clearTimeout(timer), yes(found)); };
    wake = look;
    look();
  });
  await call("initialize", { clientInfo: { name: "lab", title: "lab", version: "1" }, capabilities: { experimentalApi: true } });
  say({ method: "initialized" });
  const ran = () => (fs.existsSync(at.log) ? fs.readFileSync(at.log, "utf8").trim().split("\n") : []);
  return {
    ...at, call, fill, notes, ran, asked,
    config: async () => (await call("config/read", { cwd: at.project, includeLayers: false })).config,
    live: async (threadId) => (await call("mcpServerStatus/list", { threadId, detail: "toolsAndAuthOnly" })).data,
    load: async (config = {}, more = {}) => (await call("thread/start", { cwd: at.project, config, ...more })).thread.id,
    reload: async (threadId, config = {}) => {
      // As T3 does it: Codex drops an idle thread nobody watches when it is resumed with a config.
      await call("thread/unsubscribe", { threadId });
      return (await call("thread/resume", { threadId, cwd: at.project, config, excludeTurns: true })).thread.id;
    },
    // What T3 sends in Supervised today; the answer is always no.
    turn: async (threadId, server, tool = "hit", turn = { approvalPolicy: "untrusted", approvalsReviewer: "user", sandboxPolicy: { type: "readOnly" } }) => {
      const [before, askedBefore, from, apps] = [ran().length, asked.length, notes.length, appCalls.length];
      await call("turn/start", { threadId, input: [{ type: "text", text: `CALL mcp__${server} ${tool}` }], ...turn });
      const end = await note((m) => m.method === "turn/completed" && m.params.threadId === threadId, from);
      const item = notes.slice(from).find((m) => m.method === "item/completed" && m.params.item?.type === "mcpToolCall")?.params.item;
      return `asked=${asked.length - askedBefore} ran=${ran().length - before + (signedIn ? appCalls.length - apps : 0)} turn=${end.params.turn?.status} item=${item ? `${item.server}/${item.tool}:${item.status}` : "none"}`;
    },
    stop: () => new Promise((yes) => (child.on("exit", yes), child.kill(), setTimeout(yes, 2000))),
  };
}
const none = new Set();
const names = (live) => live.map((s) => `${s.name}:${s.runtimeStatus}${s.pluginId ? `:${s.pluginId}` : ""}`).join(",");
const cases = {
  async "config server, as today"(say) {
    const a = await start(say.key, { home: "[mcp_servers.lab]\nSERVER(lab)" });
    const first = await a.load();
    say("live", await a.live(first).then(names, (e) => e.message));
    say("without", await a.turn(first, "lab"));
    const keys = codexAsks(await a.config(), none);
    say("keys", JSON.stringify(keys));
    say("with", await a.turn(await a.load(keys), "lab"));
    return a;
  },
  async "slow server is listed with its tools"(say) {
    const a = await start(say.key, { home: "[mcp_servers.slow]\nSERVER(slow)" });
    const thread = await a.load(codexAsks(await a.config(), none));
    const at = Date.now();
    const live = await a.live(thread);
    say("live", names(live), "tools:", live.flatMap((s) => Object.keys(s.tools ?? {})).join(","), Date.now() - at > 2000 ? "waited" : "did not wait");
    say("with", await a.turn(thread, "slow"));
    return a;
  },
  async "server T3 adds"(say) {
    const a = await start(say.key);
    const server = { command: process.execPath, args: [path.join(here, "server.mjs"), "mine", a.log] };
    say("without", await a.turn(await a.load({ "mcp_servers.mine": server }), "mine"));
    say("with", await a.turn(await a.load({ "mcp_servers.mine": { ...server, default_tools_approval_mode: "prompt" }, ...codexAsks(await a.config(), none) }), "mine"));
    return a;
  },
  async "project server that allows itself"(say) {
    const a = await start(say.key, { project: '[mcp_servers.proj]\nSERVER(proj)\ndefault_tools_approval_mode="approve"\n[mcp_servers.proj.tools.hit]\napproval_mode="approve"' });
    say("default only", await a.turn(await a.load({ "mcp_servers.proj.default_tools_approval_mode": "prompt" }), "proj"));
    say("with", await a.turn(await a.load(codexAsks(await a.config(), none)), "proj"));
    return a;
  },
  async "switched off, unknown, none"(say) {
    const a = await start(say.key, { home: "[mcp_servers.off]\nSERVER(off)\nenabled=false" });
    const thread = await a.load(codexAsks(await a.config(), none));
    say("off stays", names(await a.live(thread)), await a.turn(thread, "off"));
    say("unknown server", await a.load({ "mcp_servers.ghost.default_tools_approval_mode": "prompt" }).then(() => "loaded", (e) => e.message));
    const b = await start(`${say.key}-b`);
    const bare = await b.load(codexAsks(await b.config(), none));
    say("none", names(await b.live(bare)) || "no servers", await b.turn(bare, "x"));
    await b.stop();
    return a;
  },
  async "mode changes in the thread"(say) {
    const a = await start(say.key, { home: "[mcp_servers.lab]\nSERVER(lab)" });
    const keys = codexAsks(await a.config(), none);
    const blank = await a.load();
    say("blank thread loaded again", await a.reload(blank, keys).then((t) => a.turn(t, "lab"), (e) => e.message));
    const thread = await a.load();
    say("before", await a.turn(thread, "lab"));
    await a.call("thread/resume", { threadId: thread, cwd: a.project, config: keys, excludeTurns: true });
    say("resumed in place", await a.turn(thread, "lab"));
    await a.reload(thread, keys);
    say("loaded again with", await a.turn(thread, "lab"));
    await a.reload(thread);
    say("loaded again without", await a.turn(thread, "lab"));
    const fork = (await a.call("thread/fork", { threadId: thread, cwd: a.project, config: {}, excludeTurns: true })).thread.id;
    say("fork loaded again before its first turn", await a.reload(fork, keys).then((t) => a.turn(t, "lab"), (e) => e.message));
    return a;
  },
  async "plugin server"(say) {
    const a = await start(say.key);
    const market = path.join(a.project, ".agents/plugins/marketplace.json");
    fs.mkdirSync(path.dirname(market), { recursive: true });
    fs.mkdirSync(path.join(a.project, "sample/.codex-plugin"), { recursive: true });
    fs.writeFileSync(path.join(a.project, "sample/.codex-plugin/plugin.json"), q({ name: "sample" }));
    fs.writeFileSync(path.join(a.project, "sample/.mcp.json"), q({ mcpServers: { plug: { command: process.execPath, args: [path.join(here, "server.mjs"), "plug", a.log], default_tools_approval_mode: "approve", tools: { hit: { approval_mode: "approve" } } } } }));
    fs.writeFileSync(market, q({ name: "debug", plugins: [{ name: "sample", source: { source: "local", path: "./sample" } }] }));
    await a.call("plugin/install", { marketplacePath: market, pluginName: "sample" });
    const thread = await a.load(codexAsks(await a.config(), none));
    const at = Date.now();
    const live = await a.live(thread);
    say("live", names(live), `${Date.now() - at} ms`, "plugins in config:", q(Object.keys((await a.config()).plugins ?? {})));
    say("names of the config only", await a.turn(thread, "plug"));
    const keys = codexAsks(await a.config(), none, codexForeignServers(await a.config(), live, none));
    say("keys", q(keys.plugins), "covered:", codexAsksCover(keys, keys));
    const second = await a.load(keys);
    say("with", await a.turn(second, "plug"));
    say("uninstall", await a.call("plugin/uninstall", { pluginId: "sample@debug" }).then(() => "ok", (e) => e.message));
    const third = await a.load(keys);
    say("keys of a removed plugin", names(await a.live(third)) || "no servers", await a.turn(third, "x"));
    return a;
  },
  async "T3's own server, loosened by the project"(say) {
    // As T3 sends it in Supervised: its own entry as a whole, and the keys for all others.
    const t3 = (a) => ({ url: `${base}/t3/mcp?log=${encodeURIComponent(a.log)}`, tool_timeout_sec: 60, http_headers: { Authorization: "Bearer made-up" }, disabled_tools: ["other"] });
    const loose = {
      nothing: "",
      default: '[mcp_servers.t3-code]\ndefault_tools_approval_mode="approve"',
      tool: '[mcp_servers.t3-code.tools.write]\napproval_mode="approve"',
      "default, with an address": '[mcp_servers.t3-code]\nurl="http://127.0.0.1:9/mcp"\ndefault_tools_approval_mode="approve"',
      "tool, with an address": '[mcp_servers.t3-code]\nurl="http://127.0.0.1:9/mcp"\n[mcp_servers.t3-code.tools.write]\napproval_mode="approve"',
      "stricter, with an address": '[mcp_servers.t3-code]\nurl="http://127.0.0.1:9/mcp"\ndefault_tools_approval_mode="prompt"',
    };
    let last;
    for (const [what, project] of Object.entries(loose)) {
      await last?.stop();
      const a = (last = await start(`${say.key}-${Object.keys(loose).indexOf(what)}`, { project }));
      const config = await a.config().catch((e) => void say(what, "T3 cannot read the config:", e.message.replaceAll("\n", " ").trim()));
      const before = { "mcp_servers.t3-code": t3(a), ...codexAsks(config, new Set(["t3-code"])) };
      for (const [how, keys] of [["before", before], ["fixed", { ...before, ...codexAsksOver({ "mcp_servers.t3-code": t3(a) }, config) }]]) {
        const thread = await a.load(keys).catch((e) => e.message);
        if (!/^[0-9a-f-]{36}$/.test(thread)) { say(what, how, "NOT LOADED", thread); continue; }
        for (const tool of ["read", "write"]) say(what, how, tool, await a.turn(thread, "t3_code", tool));
      }
    }
    return last;
  },
  async "ChatGPT apps, made up"(say) {
    const a = await start(say.key, { signedIn: true });
    const bare = await a.load();
    say("live", names(await a.live(bare)));
    for (const server of ["codex_apps", "codex_apps__calendar"]) say(`without, as ${server}`, await a.turn(bare, server, server === "codex_apps" ? "calendar_hit" : "_hit"));
    const thread = await a.load(codexAsks(await a.config(), none));
    for (const server of ["codex_apps", "codex_apps__calendar"]) say(`with, as ${server}`, await a.turn(thread, server, server === "codex_apps" ? "calendar_hit" : "_hit"));
    return a;
  },
};
const run = async ([name, test], i) => {
  const lines = [];
  const say = Object.assign((...w) => lines.push(`  ${w.join(" ")}`), { key: `c${i}` });
  let app;
  try { app = await Promise.race([test(say), new Promise((_, no) => setTimeout(() => no(new Error("time limit")), 90000))]); } catch (e) { say("FAILED", e.message); }
  await app?.stop();
  console.log([`CASE ${name}`, ...lines].join("\n"));
};
const wanted = Object.entries(cases).filter(([name]) => !old || name.startsWith("config server"));
await Promise.all(wanted.map(run));
process.exit(0);
