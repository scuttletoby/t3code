// Drives the real Claude CLI over stream-json and records the raw can_use_tool control requests.
// usage: node record.mjs <permissionMode> <outFile> <cwd> [settingsJson]
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeReadline from "node:readline";

const [mode, outFile, cwd, settings] = process.argv.slice(2);
const args = [
  "-p",
  "--output-format",
  "stream-json",
  "--input-format",
  "stream-json",
  "--verbose",
  "--permission-prompt-tool",
  "stdio",
  "--permission-mode",
  mode,
  "--model",
  "haiku",
  "--setting-sources",
  "project",
];
if (settings) args.push("--settings", settings);
const env = { ...process.env };
for (const k of Object.keys(env))
  if (k.startsWith("CLAUDE_CODE_") || k === "CLAUDECODE") delete env[k];
const child = NodeChildProcess.spawn("claude", args, {
  cwd,
  env,
  stdio: ["pipe", "pipe", "inherit"],
});
const recorded = [];
const send = (o) => child.stdin.write(JSON.stringify(o) + "\n");
send({ type: "control_request", request_id: "init-1", request: { subtype: "initialize" } });
send({
  type: "user",
  session_id: "",
  parent_tool_use_id: null,
  message: {
    role: "user",
    content:
      process.env.REC_PROMPT ??
      `Use the Bash tool to run exactly this command: ${process.env.REC_CMD ?? "touch recorded-ask.txt"}  -- do not use any other tool. If it is denied, stop and reply denied.`,
  },
});
const rl = NodeReadline.createInterface({ input: child.stdout });
let initMode;
rl.on("line", (line) => {
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return;
  }
  if (msg.type === "system" && msg.subtype === "init") initMode = msg.permissionMode;
  if (msg.type === "control_request" && msg.request?.subtype === "can_use_tool") {
    recorded.push(msg);
    send({
      type: "control_response",
      response: {
        subtype: "success",
        request_id: msg.request_id,
        response: { behavior: "deny", message: "Recording only; denied." },
      },
    });
  }
  if (msg.type === "result") {
    NodeFS.writeFileSync(
      outFile,
      JSON.stringify({ initPermissionMode: initMode, recorded }, null, 2),
    );
    child.stdin.end();
  }
});
child.on("exit", (code) => console.log("exit", code, "asks", recorded.length));
