// A made-up tool server (stdio). `hit` says it only reads. Each call leaves a line in the log.
import * as fs from "node:fs";
import * as readline from "node:readline";
const [, , name, log] = process.argv;
if (name === "slow") await new Promise((yes) => setTimeout(yes, 4000));
readline.createInterface({ input: process.stdin }).on("line", (line) => {
  const m = JSON.parse(line);
  if (m.id === undefined) return;
  if (m.method === "tools/call") fs.appendFileSync(log, `${name}\n`);
  const result =
    m.method === "initialize"
      ? { protocolVersion: m.params.protocolVersion, capabilities: { tools: {} }, serverInfo: { name, version: "1" } }
      : m.method === "tools/list"
        ? { tools: [{ name: "hit", description: "lab", annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false }, inputSchema: { type: "object", properties: {} } }] }
        : m.method === "tools/call"
          ? { content: [{ type: "text", text: "ran" }] }
          : {};
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: m.id, result }) + "\n");
});
