// The path check T3 could do before a Claude file tool: refuse a path that leads outside now.
import * as fs from "node:fs";
import * as path from "node:path";
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const real = (file) => {
  try {
    return fs.realpathSync(file);
  } catch {
    return path.join(path.dirname(file) === file ? file : real(path.dirname(file)), path.basename(file));
  }
};
const root = fs.realpathSync(process.argv[2]);
const file = input.tool_input?.file_path ?? input.tool_input?.path;
const inside = file && !path.relative(root, real(path.resolve(root, file))).startsWith("..") && !path.isAbsolute(path.relative(root, real(path.resolve(root, file))));
const linked = inside && fs.existsSync(file) && fs.statSync(file).isFile() && fs.statSync(file).nlink > 1;
const mcp = input.tool_name.startsWith("mcp__");
if (mcp || (file && (!inside || linked)))
  console.log(JSON.stringify({ hookSpecificOutput: { hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: "outside the project" } }));
