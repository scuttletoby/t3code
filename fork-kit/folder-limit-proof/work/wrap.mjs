// The limit's command line for one program. Claude's SDK wants the child process at once, so the
// asynchronous part is made ahead of time.
import * as cp from "node:child_process";
import * as crypto from "node:crypto";
import * as net from "node:net";
import * as path from "node:path";
import { PassThrough } from "node:stream";
import { srt } from "./lab.mjs";

export const bridgePort = 18556;
const waiting = new Map();
const server = net.createServer((socket) => {
  socket.on("error", () => {});
  socket.once("data", (data) => {
    const key = String(data).trim();
    const input = waiting.get(key);
    waiting.delete(key);
    input ? input.pipe(socket) : socket.destroy();
  });
});
// A second program of the lab on the same machine has no agents to feed.
server.on("error", () => {});
server.listen(bridgePort, "127.0.0.1").unref();

let ready;
export const prepare = async (cwd) => (ready = await srt.SandboxManager.wrapWithSandboxArgv("x", undefined, undefined, undefined, cwd));
export function wrapSync(limited, file, args, { cwd, env = {}, signal, bridge = true }) {
  if (!limited) return cp.spawn(file, args, { cwd, env: { ...process.env, ...env }, signal, stdio: "pipe", windowsHide: true });
  const key = crypto.randomBytes(24).toString("hex");
  const at = ready.argv.indexOf("--");
  const all = bridge ? { ...env, LAB_BRIDGE: `${bridgePort}:${key}` } : env;
  // The program itself instead of a shell line, so no argument passes through cmd's quoting.
  const argv = [
    ...ready.argv.slice(1, at),
    ...Object.entries(all).flatMap(([k, v]) => ["--env", `${k}=${v}`]),
    "--",
    ...(bridge ? [process.execPath, path.join(import.meta.dirname, "bridge.mjs")] : []),
    file,
    ...args,
  ];
  const child = cp.spawn(ready.argv[0], argv, { cwd, env: ready.env, signal, stdio: "pipe", windowsHide: true });
  if (bridge) {
    const input = new PassThrough();
    waiting.set(key, input);
    child.stdin.on("error", () => {});
    Object.defineProperty(child, "stdin", { value: input });
  }
  return child;
}
