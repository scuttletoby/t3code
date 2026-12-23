#!/usr/bin/env node
// Fork only: fork-setup-ci-deps's `vp install`, stopped and run again when it prints nothing for
// STALL_MS. pnpm bounds only the connect and each read, so a tarball whose body trickles in (a few
// KB/s on one connection, while new connections get MB/s) holds the install with no end: 25 minutes
// on the release Mac until the job timed out. A new attempt keeps what the store already has.
"use strict";

const { spawn, spawnSync } = require("node:child_process");

// A working install prints a progress line every second, so minutes of silence is a stall.
const STALL_MS = 180_000;
const ATTEMPTS = 3;
// oxlint-disable-next-line t3code/no-global-process-runtime -- a CI script that runs before any Effect runtime exists.
const windows = process.platform === "win32";

// The whole tree: vp starts pnpm, which starts a node host for the pnpmfile.
function stop(child) {
  if (windows) {
    spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    return;
  }
  try {
    process.kill(-child.pid, "SIGKILL");
  } catch {
    // The group has already exited.
  }
}

let current;

function attempt(command, args, stallMs) {
  return new Promise((resolve) => {
    const child = spawn(command, args, {
      stdio: ["ignore", "pipe", "pipe"],
      detached: !windows,
      shell: windows,
    });
    current = child;
    let stalled = false;
    let timer;
    const arm = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        stalled = true;
        stop(child);
      }, stallMs);
    };
    child.stdout.on("data", (chunk) => {
      process.stdout.write(chunk);
      arm();
    });
    child.stderr.on("data", (chunk) => {
      process.stderr.write(chunk);
      arm();
    });
    child.on("error", (error) => {
      clearTimeout(timer);
      console.error(error.message);
      resolve({ code: 1, stalled: false });
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      current = undefined;
      resolve({ code: code ?? 1, stalled });
    });
    arm();
  });
}

/** The exit code of `command args`, run up to `attempts` times while it stalls. */
async function run({ command = "vp", args, stallMs = STALL_MS, attempts = ATTEMPTS }) {
  for (let n = 1; n <= attempts; n++) {
    const { code, stalled } = await attempt(command, args, stallMs);
    if (!stalled) return code;
    const next = n < attempts ? " It runs again, with what the store already has." : "";
    console.log(
      `::warning::${command} printed nothing for ${stallMs / 1000}s and was stopped (attempt ${n} of ${attempts}).${next}`,
    );
  }
  console.log(`::error::${command} stalled in each of its ${attempts} attempts.`);
  return 1;
}

module.exports = { run };

if (require.main === module) {
  for (const signal of ["SIGINT", "SIGTERM"]) {
    process.on(signal, () => {
      // The attempt runs in its own process group, which a cancel's signal does not reach.
      if (current) stop(current);
      process.exit(1);
    });
  }
  run({ args: ["install", ...process.argv.slice(2)] }).then((code) => process.exit(code));
}
