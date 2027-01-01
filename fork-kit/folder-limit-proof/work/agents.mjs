// The two agents driven the way T3 drives them: Claude through its SDK, Codex through app-server.
import * as readline from "node:readline";
import { find, start, say } from "./lab.mjs";
import { prepare, wrapSync } from "./wrap.mjs";

export const exe = { claude: find("claude.exe", "claude-code"), codex: find("codex.exe") };
const identity = {
  GIT_AUTHOR_NAME: "Lab",
  GIT_AUTHOR_EMAIL: "lab@example.invalid",
  GIT_COMMITTER_NAME: "Lab",
  GIT_COMMITTER_EMAIL: "lab@example.invalid",
};
const limitWait = (promise, ms, what) =>
  Promise.race([promise, new Promise((_, no) => setTimeout(() => no(new Error("no answer: " + what)), ms).unref())]);

export async function claude({ limited, cwd, state, env = {}, resume, port, mcp }) {
  const { query } = await import("@anthropic-ai/claude-agent-sdk");
  let push;
  const queue = [];
  const prompt = (async function* () {
    for (;;) {
      if (!queue.length) await new Promise((resolve) => (push = resolve));
      const next = queue.shift();
      if (next === null) return;
      yield { type: "user", message: { role: "user", content: next }, parent_tool_use_id: null };
    }
  })();
  const send = (text) => (queue.push(text), push?.());
  let child;
  let stderr = "";
  const own = {
    CLAUDE_CONFIG_DIR: state,
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",
    ...(port ? { ANTHROPIC_BASE_URL: `http://127.0.0.1:${port}`, ANTHROPIC_API_KEY: "lab-key" } : {}),
    ...identity,
    ...env,
  };
  if (limited) await prepare(cwd);
  const began = performance.now();
  const sdkOnly = ["CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION"];
  const prepared = (options) => {
    const pass = { ...own };
    for (const key of sdkOnly) if (options.env[key]) pass[key] = options.env[key];
    return wrapSync(limited, options.command, options.args, { cwd, env: pass, signal: options.signal });
  };
  const stream = query({
    prompt,
    options: {
      cwd,
      env: { ...process.env, ...own },
      pathToClaudeCodeExecutable: exe.claude,
      permissionMode: "bypassPermissions",
      allowDangerouslySkipPermissions: true,
      settingSources: ["project"],
      ...(resume ? { resume } : {}),
      ...(mcp ? { mcpServers: { t3: { type: "http", url: mcp } } } : {}),
      spawnClaudeCodeProcess: (options) => {
        // The SDK wants the process at once; opening the limit's argv is asynchronous, so it is prepared first.
        child = prepared(options);
        child.stderr.on("data", (data) => (stderr = (stderr + data).slice(-3000)));
        return child;
      },
    },
  });
  let sessionId;
  let first;
  const turn = async (text, ms = 240000) => {
    send(text);
    const messages = [];
    await limitWait(
      (async () => {
        for (;;) {
          const { value, done } = await stream.next();
          if (done) throw new Error(`ended early, exit ${child?.exitCode}: ${stderr}`);
          first ??= Math.round(performance.now() - began);
          sessionId = value.session_id ?? sessionId;
          messages.push(value);
          if (value.type === "result") return;
        }
      })(),
      ms,
      text + " " + stderr,
    );
    const last = messages.at(-1);
    const init = messages.find((m) => m.subtype === "init");
    return { ok: last.subtype, text: last.result ?? last.errors, mcp: init?.mcp_servers };
  };
  const end = async () => {
    send(null);
    await limitWait(new Promise((resolve) => (child.exitCode === null ? child.once("exit", resolve) : resolve())), 15000, "exit").catch(
      () => child.kill(),
    );
  };
  return { turn, end, pid: () => child.pid, session: () => sessionId, first: () => first, stderr: () => stderr };
}

export async function codex({ limited, cwd, state, env = {}, resume, port, mcp, config = [], login, sandbox = "danger-full-access", approvalPolicy = "never" }) {
  const provider = port
    ? [
        'model_provider="lab"',
        `model_providers.lab={name="lab",base_url="http://127.0.0.1:${port}/v1",wire_api="responses",env_key="LAB_KEY",request_max_retries=1,stream_max_retries=1}`,
      ]
    : [];
  const all = [...provider, ...(mcp ? [`mcp_servers.t3={url="${mcp}"}`] : []), ...config];
  const began = performance.now();
  const child = await start(limited, exe.codex, ["app-server", ...all.flatMap((c) => ["-c", c])], {
    cwd,
    env: { CODEX_HOME: state, LAB_KEY: "lab-key", ...identity, ...env },
  });
  let stderr = "";
  child.stderr.on("data", (data) => (stderr = (stderr + data).slice(-3000)));
  const open = new Map();
  const notes = [];
  let wake = () => {};
  let n = 0;
  const handlers = {};
  readline.createInterface({ input: child.stdout }).on("line", (line) => {
    let m;
    try {
      m = JSON.parse(line);
    } catch {
      return say("not json", line.slice(0, 200));
    }
    if (m.id !== undefined && m.method) {
      const answer = handlers[m.method]?.(m.params) ?? { decision: "accept" };
      notes.push({ method: "REQUEST " + m.method, params: m.params });
      child.stdin.write(JSON.stringify({ id: m.id, result: answer }) + "\n");
    } else if (m.id !== undefined) {
      const { yes, no } = open.get(m.id);
      m.error ? no(new Error(JSON.stringify(m.error))) : yes(m.result);
    } else {
      notes.push(m);
      wake();
    }
  });
  const call = (method, params = {}) =>
    limitWait(
      new Promise((yes, no) => {
        open.set(++n, { yes, no });
        child.stdin.write(JSON.stringify({ id: n, method, params }) + "\n");
      }),
      60000,
      method + " " + stderr,
    );
  child.stdin.on("error", () => {});
  await call("initialize", { clientInfo: { name: "lab", title: "lab", version: "1" }, capabilities: { experimentalApi: true } });
  const first = Math.round(performance.now() - began);
  child.stdin.write(JSON.stringify({ method: "initialized" }) + "\n");
  if (login) await login(call, handlers);
  const setting = { cwd, sandbox, approvalPolicy };
  const opened = resume ? await call("thread/resume", { threadId: resume, ...setting }) : await call("thread/start", { model: "gpt-5.5-codex", ...setting });
  const threadId = opened.thread.id;
  const turn = async (text, ms = 240000) => {
    const from = notes.length;
    await call("turn/start", { threadId, input: [{ type: "text", text, text_elements: [] }] });
    const done = () => notes.slice(from).find((m) => m.method === "turn/completed" && m.params.threadId === threadId);
    await limitWait(
      (async () => {
        while (!done()) await new Promise((resolve) => ((wake = resolve), setTimeout(resolve, 1000)));
      })(),
      ms,
      text + " " + stderr,
    );
    const end = done().params.turn;
    return { ok: end.status, text: end.error?.message, asked: notes.slice(from).filter((m) => m.method.startsWith("REQUEST")).map((m) => m.method.slice(8)), warnings: notes.slice(from).filter((m) => /warn|error/i.test(m.method)).map((m) => JSON.stringify(m.params).slice(0, 300)) };
  };
  const end = async () => {
    child.stdin.end();
    await limitWait(new Promise((resolve) => (child.exitCode === null ? child.once("exit", resolve) : resolve())), 8000, "exit").catch(() => child.kill());
  };
  return { turn, end, call, notes, pid: () => child.pid, session: () => threadId, first: () => first, stderr: () => stderr };
}
