// A scripted stand-in for both model services and for T3's tool server. It answers with the tool
// calls of a named script ("RUN <name>" in the prompt) and records what came back.
import * as NodeFS from "node:fs";
import * as NodeHttp from "node:http";
import * as NodeHttps from "node:https";
import * as NodeZlib from "node:zlib";

export const seen = { runs: {}, requests: [], auth: [], tools: {}, mcp: [] };
export const scripts = {};
let serial = 0;
const id = (prefix) => `${prefix}_${(++serial).toString().padStart(6, "0")}`;
const textOf = (content) =>
  typeof content === "string"
    ? content
    : Array.isArray(content)
      ? content.map((part) => part.text ?? textOf(part.content ?? part.output ?? "")).join("\n")
      : "";

/** One step of a script in the words of each agent's own tools. */
function claudeCall(step) {
  if (step.op === "read") return ["Read", { file_path: step.path }];
  if (step.op === "write") return ["Write", { file_path: step.path, content: step.text }];
  if (step.op === "edit")
    return ["Edit", { file_path: step.path, old_string: step.old, new_string: step.text }];
  if (step.op === "shell")
    return ["Bash", { command: step.cmd, description: "lab step", timeout: 120000 }];
  if (step.op === "agent")
    return [
      seen.tools.claude?.includes("Agent") ? "Agent" : "Task",
      { description: "lab child", prompt: step.prompt, subagent_type: "general-purpose" },
    ];
  if (step.op === "mcp") return ["mcp__t3__ping", { word: step.word }];
}
const patch = (body) => `*** Begin Patch\n${body}\n*** End Patch`;
function codexCall(step, tools) {
  const shell = (cmd) =>
    tools.includes("exec_command")
      ? ["exec_command", { cmd, yield_time_ms: 90000 }]
      : tools.includes("shell_command")
        ? ["shell_command", { command: cmd, timeout_ms: 120000 }]
        : ["shell", { command: ["/bin/bash", "-lc", cmd] }];
  if (step.op === "read") return shell(`Get-Content -Raw '${step.path}'`);
  if (step.op === "write")
    return {
      patch: patch(`*** Add File: ${step.path}\n+${step.text.trimEnd().split("\n").join("\n+")}`),
    };
  if (step.op === "edit")
    return { patch: patch(`*** Update File: ${step.path}\n@@\n-${step.old}\n+${step.text}`) };
  if (step.op === "shell") return shell(step.cmd);
  if (step.op === "agent")
    return tools.includes("collaboration")
      ? ["spawn_agent", { message: step.prompt, task_name: "lab_child" }, "collaboration"]
      : ["spawn_agent", { message: step.prompt, task_name: "lab_child" }];
  if (step.op === "mcp") return ["ping", { word: step.word }, "mcp__t3"];
}

/** The script named last in the conversation, and the results that came back for it. */
function position(turns) {
  let at = -1;
  let name;
  turns.forEach((turn, index) => {
    const found = turn.user && /RUN ([a-z0-9-]+)/.exec(turn.user);
    if (found) [at, name] = [index, found[1]];
  });
  if (!name || !scripts[name]) return { name, steps: [], results: [] };
  return { name, steps: scripts[name], results: turns.slice(at + 1).filter((t) => t.result) };
}
function record(where) {
  if (!where.name) return;
  const key = where.name;
  if ((seen.runs[key]?.length ?? -1) <= where.results.length)
    seen.runs[key] = where.results.map((turn, index) => ({
      step: where.steps[index]?.name ?? where.steps[index]?.op,
      error: turn.error,
      text: turn.result.slice(0, 6000),
    }));
}

function anthropic(body, res) {
  const turns = (body.messages ?? []).flatMap((message) => {
    const parts = Array.isArray(message.content)
      ? message.content
      : [{ type: "text", text: message.content }];
    return parts.map((part) =>
      part.type === "tool_result"
        ? { result: textOf(part.content) || "(empty)", error: part.is_error === true }
        : message.role === "user" && part.type === "text"
          ? { user: part.text }
          : {},
    );
  });
  const names = (body.tools ?? []).map((tool) => tool.name);
  if (names.length > (seen.tools.claude?.length ?? 0)) seen.tools.claude = names;
  const where = position(turns);
  record(where);
  const step = names.length ? where.steps[where.results.length] : undefined;
  const call = step && claudeCall(step);
  const content = call
    ? { type: "tool_use", id: id("toolu"), name: call[0], input: call[1] }
    : { type: "text", text: `done ${where.name ?? "nothing"}` };
  const message = {
    id: id("msg"),
    type: "message",
    role: "assistant",
    model: body.model,
    content: [content],
    stop_reason: call ? "tool_use" : "end_turn",
    stop_sequence: null,
    usage: { input_tokens: 10, output_tokens: 10 },
  };
  if (!body.stream) return json(res, 200, message);
  const events = [
    ["message_start", { message: { ...message, content: [], stop_reason: null } }],
    [
      "content_block_start",
      { index: 0, content_block: call ? { ...content, input: {} } : { type: "text", text: "" } },
    ],
    [
      "content_block_delta",
      {
        index: 0,
        delta: call
          ? { type: "input_json_delta", partial_json: JSON.stringify(content.input) }
          : { type: "text_delta", text: content.text },
      },
    ],
    ["content_block_stop", { index: 0 }],
    [
      "message_delta",
      {
        delta: { stop_reason: message.stop_reason, stop_sequence: null },
        usage: { output_tokens: 10 },
      },
    ],
    ["message_stop", {}],
  ];
  sse(res, events);
}

function responses(body, res) {
  const turns = (body.input ?? []).map((item) =>
    /_output$/.test(item.type ?? "")
      ? {
          result: textOf(item.output) || JSON.stringify(item.output ?? "(empty)"),
          error: undefined,
        }
      : item.role !== "assistant" && !/_call$|reasoning/.test(item.type ?? "")
        ? { user: textOf(item.content) || (typeof item.message === "string" ? item.message : "") }
        : {},
  );
  const names = (body.tools ?? []).map((tool) => tool.name ?? tool.type);
  if (names.length > (seen.tools.codex?.length ?? 0)) {
    seen.tools.codex = names;
    seen.tools.codexRaw = JSON.stringify(body.tools).slice(0, 9000);
  }
  const where = position(turns);
  record(where);
  const step = names.length ? where.steps[where.results.length] : undefined;
  const call = step && codexCall(step, names);
  let item = {
    type: "message",
    role: "assistant",
    id: id("msg"),
    content: [{ type: "output_text", text: `done ${where.name ?? "nothing"}` }],
  };
  if (call?.patch)
    item = {
      type: "custom_tool_call",
      id: id("ctc"),
      call_id: id("call"),
      name: "apply_patch",
      input: call.patch,
    };
  else if (call)
    item = {
      type: "function_call",
      id: id("fc"),
      call_id: id("call"),
      name: call[0],
      arguments: JSON.stringify(call[1]),
      ...(call[2] ? { namespace: call[2] } : {}),
    };
  const response = {
    id: id("resp"),
    object: "response",
    status: "completed",
    model: body.model,
    output: [item],
    usage: { input_tokens: 10, output_tokens: 10, total_tokens: 20 },
  };
  if (body.stream === false) return json(res, 200, response);
  sse(res, [
    ["response.created", { response: { ...response, status: "in_progress", output: [] } }],
    ["response.output_item.added", { output_index: 0, item }],
    ["response.output_item.done", { output_index: 0, item }],
    ["response.completed", { response }],
  ]);
}

/** A tool server over HTTP on the loopback address, as T3 gives its agents one. */
function mcp(body, res) {
  seen.mcp.push(body.method + (body.params?.name ? ":" + body.params.name : ""));
  if (body.id === undefined) return res.writeHead(202).end();
  const result =
    body.method === "initialize"
      ? {
          protocolVersion: body.params.protocolVersion,
          capabilities: { tools: {} },
          serverInfo: { name: "t3", version: "1" },
        }
      : body.method === "tools/list"
        ? {
            tools: [
              {
                name: "ping",
                description: "lab",
                inputSchema: { type: "object", properties: { word: { type: "string" } } },
              },
            ],
          }
        : body.method === "tools/call"
          ? { content: [{ type: "text", text: "pong " + body.params.arguments?.word }] }
          : {};
  json(res, 200, { jsonrpc: "2.0", id: body.id, result });
}
const json = (res, status, value) =>
  res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(value));
function sse(res, events) {
  res.writeHead(200, { "content-type": "text/event-stream" });
  for (const [type, data] of events)
    res.write(`event: ${type}\ndata: ${JSON.stringify({ type, ...data })}\n\n`);
  res.end();
}

function handle(req, res) {
  const chunks = [];
  req.on("data", (chunk) => chunks.push(chunk));
  req.on("end", () => {
    let raw = Buffer.concat(chunks);
    try {
      if (req.headers["content-encoding"] === "zstd") raw = NodeZlib.zstdDecompressSync(raw);
      if (req.headers["content-encoding"] === "gzip") raw = NodeZlib.gunzipSync(raw);
    } catch {}
    const url = `${req.headers.host ?? ""}${(req.url ?? "").split("?")[0]}`;
    seen.requests.push(`${req.method} ${url}`);
    const key = req.headers.authorization ?? req.headers["x-api-key"];
    if (key) seen.auth.push([url, key]);
    let body;
    try {
      body = raw.length ? JSON.parse(raw.toString()) : undefined;
    } catch {}
    if (process.env.LAB_DUMP && body)
      NodeFS.appendFileSync(process.env.LAB_DUMP, `${url}\n${JSON.stringify(body)}\n`);
    const route = (req.url ?? "").split("?")[0];
    if (route.endsWith("/oauth/token"))
      return json(res, 200, {
        token_type: "Bearer",
        access_token: "sk-ant-oat01-CANARY-renewed",
        refresh_token: "sk-ant-ort01-CANARY2",
        expires_in: 28800,
        scope: "user:inference user:profile user:sessions:claude_code",
      });
    if (route.endsWith("/messages")) return anthropic(body, res);
    if (route.endsWith("/count_tokens")) return json(res, 200, { input_tokens: 10 });
    if (route.endsWith("/responses") && body) return responses(body, res);
    if (route.endsWith("/wham/accounts/check"))
      return json(res, 200, {
        accounts: [
          {
            id: "lab-account",
            name: "Lab",
            workspace_backend_origin: "https://chatgpt.com",
            account_routing_override: "NO_CONSTRAINT",
          },
        ],
        default_account_id: "lab-account",
      });
    if (route.endsWith("/config/bundle")) return json(res, 200, {});
    if (route === "/mcp") return req.method === "POST" ? mcp(body, res) : res.writeHead(405).end();
    json(res, 404, {
      type: "error",
      error: { type: "not_found_error", message: "not in the lab" },
    });
  });
}
export async function serve(port, tls) {
  const server = tls ? NodeHttps.createServer(tls, handle) : NodeHttp.createServer(handle);
  await new Promise((resolve, reject) =>
    server.once("error", reject).listen(port, "127.0.0.1", resolve),
  );
  return server;
}
