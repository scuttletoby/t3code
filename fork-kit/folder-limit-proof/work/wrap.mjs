// Claude's SDK wants the child process at once, so the limit's command line is made ahead of time.
import * as cp from "node:child_process";
import { srt } from "./lab.mjs";

let ready;
export const prepare = async (cwd) => (ready = await srt.SandboxManager.wrapWithSandboxArgv("x", undefined, undefined, undefined, cwd));
export function wrapSync(limited, file, args, { cwd, env, signal }) {
  if (!limited) return cp.spawn(file, args, { cwd, env: { ...process.env, ...env }, signal, stdio: "pipe", windowsHide: true });
  const at = ready.argv.indexOf("--");
  const argv = [...ready.argv.slice(1, at), ...Object.entries(env).flatMap(([k, v]) => ["--env", `${k}=${v}`]), "--", file, ...args];
  return cp.spawn(ready.argv[0], argv, { cwd, env: ready.env, signal, stdio: "pipe", windowsHide: true });
}
