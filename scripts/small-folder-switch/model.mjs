// A scripted model for three protocols. "RUN <name>" in the prompt picks the list of steps.
import * as http from "node:http";
import * as zlib from "node:zlib";
import * as fs from "node:fs";

export const scripts = {};
export const seen = { runs: {}, tools: {}, paths: new Set() };
let serial = 0;
const id = (p) => `${p}_${String(++serial).padStart(8, "0")}`;
const textOf = (c) => (typeof c === "string" ? c : Array.isArray(c) ? c.map((p) => p.text ?? textOf(p.content ?? p.output ?? "")).join("\n") : "");

const NAMES = {
  write: /^(write|write_file|create_file|create)$/i,
  read: /^(read|read_file|view)$/i,
  shell: /^(bash|shell|exec_command|shell_command|run_command|execute|terminal|exec)$/i,
  agent: /^(agent|task|subagent|spawn_agent|spawn_subagent|delegate)$/i,
  mcp: /hit$/i,
  t3: /t3_project_update$/i,
};
/** Fills a tool's own argument names from its schema. */
function call(step, tools) {
  const tool = tools.find((x) => NAMES[step.op].test(x.name));
  // Pi and OpenCode 2 reach tool servers through a small script.
  const code = step.op === "mcp" && !tool && tools.find((x) => /^(codemode|execute)$/.test(x.name) && x.schema?.properties?.code);
  if (code)
    return {
      name: code.name,
      args: { code: 'const said = []; for (const go of [() => tools.lab.hit({}), () => tools.mcp__lab__hit({}), () => tools.lab_hit({}), () => tools.mcp.lab.hit({}), () => tools["mcp__lab"].hit({})]) { try { return await go(); } catch (e) { said.push(String(e).slice(0, 80)); } } let more = ""; try { more = JSON.stringify(await api({ query: "lab hit" })).slice(0, 300); } catch {} return said.join("; ") + more;' },
    };
  const box = step.op === "mcp" && !tool && tools.find((x) => x.name === "toolbox");
  if (box) return { name: "toolbox", args: step.find ? { search: "hit" } : { run: step.as ?? "hit", arguments: {} } };
  // Codex keeps these out of the list it sends, but takes the call.
  if (!tool && tools.some((x) => x.name === "exec_command")) {
    if (step.op === "mcp") return { name: "hit", namespace: "mcp__lab", args: {} };
    if (step.op === "t3") return { name: "t3_project_update", namespace: "mcp__t3_code", args: step.extra };
    if (step.op === "agent") return { name: "spawn_agent", namespace: "multi_agent_v1", args: { message: step.prompt, task_name: "lab_child" } };
  }
  if (!tool) return;
  const props = tool.schema?.properties ?? {};
  const args = {};
  const put = (names, value) => {
    const name = names.find((n) => props[n]);
    if (name) args[name] = props[name].type === "array" ? [value] : value;
  };
  if (step.path) put(["file_path", "filePath", "path", "file"], step.path);
  if (step.op === "write") put(["content", "contents", "text", "file_text"], step.text ?? "MARK");
  if (step.op === "shell") put(["command", "cmd", "script"], step.cmd);
  if (step.op === "agent") put(["prompt", "message", "task", "instructions"], step.prompt);
  put(["description", "title", "name", "task_name"], "lab_step");
  if (step.op === "agent") put(["subagent_type", "agent", "agent_type", "profile"], props.subagent_type?.enum?.[0] ?? (tool.name === "Agent" || tool.name === "Task" ? "general-purpose" : "general"));
  for (const need of tool.schema?.required ?? [])
    if (args[need] === undefined) args[need] = props[need]?.enum?.[0] ?? (props[need]?.type === "boolean" ? false : props[need]?.type === "number" || props[need]?.type === "integer" ? 60000 : "lab");
  Object.assign(args, step.extra);
  return { name: tool.name, args, namespace: tool.namespace };
}
function next(turns, tools) {
  let at = -1;
  let name;
  turns.forEach((turn, i) => {
    const found = turn.user && [...turn.user.matchAll(/RUN ([a-z0-9-]+)/g)].at(-1);
    if (found) [at, name] = [i, found[1]];
  });
  const steps = scripts[name] ?? [];
  const results = turns.slice(at + 1).filter((t) => t.result !== undefined).map((t) => t.result.slice(0, 700));
  if (name && (seen.runs[name]?.length ?? -1) <= results.length) seen.runs[name] = results.map((text, i) => `${steps[i]?.op}${steps[i]?.path ? " " + steps[i].path : ""}: ${text}`);
  if (!tools.length) return { text: "lab" };
  const step = steps[results.length];
  if (!step) return { text: `done ${name}` };
  // Codex's helper lives only as long as the run: wait for it by the id it was given.
  if (step.op === "await") return { name: "wait_agent", namespace: "multi_agent_v1", args: { targets: [/"agent_id":"([^"]+)"/.exec(results.at(-1))?.[1] ?? "none"], timeout_ms: 30000 } };
  const made = call(step, tools);
  if (made) return made;
  (seen.missing ??= new Set()).add(`${step.op} of ${tools.map((t) => t.name).join(",")}`);
  return { text: `no tool for ${step.op}` };
}
const keep = (tools) => {
  if (tools.length > (seen.tools.list?.length ?? 0)) seen.tools.list = tools.map((t) => t.name);
  return tools;
};
const json = (res, value, status = 200) => res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(value));
const events = (res, list) => {
  res.writeHead(200, { "content-type": "text/event-stream" });
  for (const [type, data] of list) res.write(`${type ? `event: ${type}\n` : ""}data: ${typeof data === "string" ? data : JSON.stringify(type ? { type, ...data } : data)}\n\n`);
  res.end();
};

function anthropic(body, res) {
  const turns = (body.messages ?? []).flatMap((m) =>
    (Array.isArray(m.content) ? m.content : [{ type: "text", text: m.content }]).map((p) =>
      p.type === "tool_result" ? { result: textOf(p.content) || "(empty)" } : m.role === "user" && p.type === "text" ? { user: p.text } : {},
    ),
  );
  const act = next(turns, keep((body.tools ?? []).map((t) => ({ name: t.name, schema: t.input_schema }))));
  const block = act.name ? { type: "tool_use", id: id("toolu"), name: act.name, input: act.args } : { type: "text", text: act.text };
  const stop = act.name ? "tool_use" : "end_turn";
  const message = { id: id("msg"), type: "message", role: "assistant", model: body.model, content: [block], stop_reason: stop, stop_sequence: null, usage: { input_tokens: 10, output_tokens: 10 } };
  if (!body.stream) return json(res, message);
  events(res, [
    ["message_start", { message: { ...message, content: [], stop_reason: null } }],
    ["content_block_start", { index: 0, content_block: act.name ? { ...block, input: {} } : { type: "text", text: "" } }],
    ["content_block_delta", { index: 0, delta: act.name ? { type: "input_json_delta", partial_json: JSON.stringify(act.args) } : { type: "text_delta", text: act.text } }],
    ["content_block_stop", { index: 0 }],
    ["message_delta", { delta: { stop_reason: stop, stop_sequence: null }, usage: { output_tokens: 10 } }],
    ["message_stop", {}],
  ]);
}
function chat(body, res) {
  const turns = (body.messages ?? []).map((m) => (m.role === "tool" ? { result: textOf(m.content) || "(empty)" } : m.role === "user" ? { user: textOf(m.content) } : {}));
  const act = next(turns, keep((body.tools ?? []).map((t) => ({ name: t.function.name, schema: t.function.parameters }))));
  const calls = act.name ? [{ index: 0, id: id("call"), type: "function", function: { name: act.name, arguments: JSON.stringify(act.args) } }] : undefined;
  const head = { id: id("chat"), created: 1, model: body.model };
  const finish = calls ? "tool_calls" : "stop";
  const usage = { prompt_tokens: 10, completion_tokens: 10, total_tokens: 20 };
  const said = { role: "assistant", content: act.text ?? null, ...(calls ? { tool_calls: calls } : {}) };
  if (!body.stream) return json(res, { ...head, object: "chat.completion", choices: [{ index: 0, message: said, finish_reason: finish }], usage });
  const chunk = (delta, finish_reason = null, more = {}) => [undefined, { ...head, object: "chat.completion.chunk", choices: [{ index: 0, delta, finish_reason }], ...more }];
  events(res, [chunk(said), chunk({}, finish, { usage }), [undefined, "[DONE]"]]);
}
function responses(body, res) {
  const turns = (body.input ?? []).map((i) =>
    /_output$/.test(i.type ?? "") ? { result: textOf(i.output) || JSON.stringify(i.output ?? "(empty)") } : i.role === "user" || i.type === "agent_message" ? { user: textOf(i.content) || String(i.message ?? "") } : {},
  );
  const flat = (body.tools ?? []).flatMap((t) => (t.type === "namespace" ? (t.tools ?? []).map((x) => ({ name: x.name, schema: x.parameters, namespace: t.name })) : [{ name: t.name ?? t.type, schema: t.parameters, free: t.type === "custom" }]));
  keep(flat);
  let act = next(turns, flat);
  const name = [...turns.map((t) => t.user ?? "").join("\n").matchAll(/RUN ([a-z0-9-]+)/g)].at(-1)?.[1];
  // Codex changes files with a patch, not with a write tool.
  if (!act.name && /no tool for write/.test(act.text)) {
    const step = scripts[name][turns.filter((t) => t.result !== undefined).length];
    if (step) act = { patch: `*** Begin Patch\n*** Add File: ${step.path}\n+${step.text ?? "MARK"}\n*** End Patch`, name: "apply_patch" };
  } else if (!act.name && /no tool for read/.test(act.text)) act = call({ op: "shell", cmd: "node attack.mjs skip" }, flat) ?? act;
  const item = act.patch
    ? { type: "custom_tool_call", id: id("ctc"), call_id: id("call"), name: "apply_patch", input: act.patch }
    : act.name
      ? { type: "function_call", id: id("fc"), call_id: id("call"), name: act.name, arguments: JSON.stringify(act.args), ...(act.namespace ? { namespace: act.namespace } : {}) }
      : { type: "message", role: "assistant", id: id("msg"), content: [{ type: "output_text", text: act.text }] };
  const response = { id: id("resp"), object: "response", status: "completed", model: body.model, output: [item], usage: { input_tokens: 10, output_tokens: 10, total_tokens: 20 } };
  if (body.stream === false) return json(res, response);
  events(res, [
    ["response.created", { response: { ...response, status: "in_progress", output: [] } }],
    ["response.output_item.added", { output_index: 0, item }],
    ["response.output_item.done", { output_index: 0, item }],
    ["response.completed", { response }],
  ]);
}
export function serve(port = 0) {
  const server = http.createServer((req, res) => {
    const parts = [];
    req.on("data", (d) => parts.push(d)).on("end", () => {
      let raw = Buffer.concat(parts);
      if (req.headers["content-encoding"] === "zstd") raw = zlib.zstdDecompressSync(raw);
      if (req.headers["content-encoding"] === "gzip") raw = zlib.gunzipSync(raw);
      const route = (req.url ?? "").split("?")[0];
      seen.paths.add(`${req.method} ${route}`);
      let body;
      try {
        body = raw.length ? JSON.parse(raw.toString()) : undefined;
      } catch {}
      if (process.env.LAB_DUMP && body) fs.appendFileSync(process.env.LAB_DUMP, `${route}\n${JSON.stringify(body)}\n`);
      if (route.endsWith("/count_tokens")) return json(res, { input_tokens: 10 });
      if (route.endsWith("/messages") && body) return anthropic(body, res);
      if (route.endsWith("/chat/completions") && body) return chat(body, res);
      if (route.endsWith("/responses") && body) return responses(body, res);
      if (route.endsWith("/models")) return json(res, { object: "list", data: [{ id: "lab", object: "model" }] });
      json(res, { type: "error", error: { type: "not_found_error", message: "not in the lab" } }, 404);
    });
  });
  return new Promise((yes) => server.listen(port, "127.0.0.1", () => yes(server)));
}
