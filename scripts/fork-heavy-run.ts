// oxlint-disable effecttsgo/node-builtin-import, effecttsgo/global-timers -- It starts a program before any of check-changed.ts runs.
// Fork: check-changed.ts imports this first. Run as the program on a machine where the fork's `heavy`
// (fork-kit/heavy) works, the whole run becomes one `heavy` job: it waits for memory in the queue, its size is
// learned, and this process ends with its exit code (#2840). Anywhere else (no heavy: Windows, Mac, most computers; a
// heavy that gives no answer; already inside a heavy job) this does nothing and the script runs as it always did.
import * as NodeChildProcess from "node:child_process";
import * as NodePath from "node:path";

const KIND = "typecheck.changed";
// The lint of a server change peaks at 4.5 GB (web 3.3, contracts 6.1), plus heavy's 15 %. heavy learns more from there.
const START_MB = 5248;

/** True when a job started here would queue: heavy answers, and this is not inside a heavy job already. */
function heavyQueues(): boolean {
  const asked = NodeChildProcess.spawnSync("heavy", ["reservation", "--json"], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "ignore"],
    timeout: 15_000,
  });
  if (asked.status !== 0) return false;
  try {
    return JSON.parse(asked.stdout).inHeavy === false;
  } catch {
    return false;
  }
}

async function runAsJob(): Promise<number> {
  const job = NodeChildProcess.spawn(
    "heavy",
    ["--kind", KIND, "--mb", String(START_MB), "--", process.execPath, ...process.argv.slice(1)],
    { stdio: "inherit" },
  );
  // `vp run` exits on SIGTERM without passing it on, so a new parent means the caller is gone. heavy does not watch
  // for that: stopped here, it ends its job, waiting or running.
  const caller = process.ppid;
  const watch = setInterval(() => {
    if (process.ppid !== caller) job.kill("SIGTERM");
  }, 1000);
  for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"] as const)
    process.on(signal, () => job.kill(signal));
  return new Promise((resolve) => {
    job.once("error", () => resolve(1));
    job.once("exit", (code) => {
      clearInterval(watch);
      resolve(code ?? 1);
    });
  });
}

if (NodePath.basename(process.argv[1] ?? "") === "check-changed.ts" && heavyQueues()) {
  process.exit(await runAsJob());
}
