// oxlint-disable effecttsgo/node-builtin-import -- tests use real files and processes of this machine.
// Fork: check-changed.ts as one `heavy` job (scripts/fork-heavy-run.ts). A stand-in script imports it, as
// check-changed.ts does, and a `heavy` shim on PATH writes down its calls.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";

import * as HostProcess from "@t3tools/shared/HostProcess";
import { describe, expect, it } from "vite-plus/test";

const MODULE = NodeURL.fileURLToPath(new URL("./fork-heavy-run.ts", import.meta.url));

/** A folder with the stand-in script and, with `answer`, a heavy whose `reservation` prints it. */
function project(answer?: string, job = 'shift 5; "$@"; exit $?') {
  const dir = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "fork-heavy-run-"));
  const calls = NodePath.join(dir, "calls");
  const script = NodePath.join(dir, "check-changed.ts");
  NodeFS.writeFileSync(NodePath.join(dir, "package.json"), '{"type":"module"}');
  NodeFS.writeFileSync(
    script,
    `import ${JSON.stringify(NodeURL.pathToFileURL(MODULE).href)};\nconsole.log("ran", ...process.argv.slice(2));\nprocess.exitCode = 3;\n`,
  );
  if (answer !== undefined) {
    NodeFS.writeFileSync(
      NodePath.join(dir, "heavy"),
      `#!/bin/sh\nif [ "$1" = reservation ]; then ${answer}; exit $?; fi\necho "$@" >> "${calls}"\nexport NESTED=1\n${job}\n`,
      { mode: 0o755 },
    );
  }
  return {
    script,
    env: {
      ...process.env,
      PATH: [dir, NodePath.dirname(process.execPath), "/usr/bin", "/bin"].join(NodePath.delimiter),
    },
    calls: () => (NodeFS.existsSync(calls) ? NodeFS.readFileSync(calls, "utf8").trim() : ""),
    [Symbol.dispose]: () => NodeFS.rmSync(dir, { recursive: true, force: true }),
  };
}

// The shim's answer, as `heavy reservation --json` gives it outside and inside a heavy job.
const QUEUES = `[ -n "$NESTED" ] && echo '{"v":1,"inHeavy":true}' || echo '{"v":1,"inHeavy":false}'`;
const windows = HostProcess.Platform.defaultValue() === "win32";

describe("check:changed through heavy", () => {
  it.skipIf(windows)("runs once, as one job, and keeps the arguments and the exit code", () => {
    using p = project(QUEUES);
    const r = NodeChildProcess.spawnSync(process.execPath, [p.script, "HEAD", "--compact"], {
      env: p.env,
      encoding: "utf8",
    });
    expect(r.stdout).toBe("ran HEAD --compact\n");
    expect(r.status).toBe(3);
    expect(p.calls()).toBe(
      `--kind typecheck.changed --mb 5248 -- ${process.execPath} ${p.script} HEAD --compact`,
    );
  });

  it.each([
    ["no heavy on PATH", undefined],
    ["inside a heavy job already, so it never waits for itself", `echo '{"v":1,"inHeavy":true}'`],
    ["a heavy that gives no answer", "exit 1"],
    ["a heavy that answers something else", "echo hello"],
  ])("runs the script itself: %s", (_name, answer) => {
    if (windows && answer !== undefined) return;
    using p = project(answer);
    const r = NodeChildProcess.spawnSync(process.execPath, [p.script, "HEAD"], {
      env: p.env,
      encoding: "utf8",
    });
    expect(r.stdout).toBe("ran HEAD\n");
    expect(r.status).toBe(3);
    expect(p.calls()).toBe("");
  });

  it.skipIf(windows)("ends its job, also a waiting one, when the caller is gone", async () => {
    using p = project(
      QUEUES,
      `trap 'echo stopped >> "$0.end"; exit 1' TERM; while :; do sleep 0.1; done`,
    );
    const caller = NodeChildProcess.spawn(
      "/bin/sh",
      ["-c", '"$0" "$1" & wait', process.execPath, p.script],
      { env: p.env, stdio: "ignore" },
    );
    const poll = { timeout: 20_000, interval: 50 };
    await expect.poll(p.calls, poll).not.toBe("");
    caller.kill("SIGKILL");
    const end = NodePath.join(NodePath.dirname(p.script), "heavy.end");
    await expect.poll(() => NodeFS.existsSync(end), poll).toBe(true);
  });
});
