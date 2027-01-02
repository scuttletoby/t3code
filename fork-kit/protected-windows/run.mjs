// Runs a program in the account of the task and hands on what it prints.
import * as NodeChildProcess from "node:child_process";
const r = NodeChildProcess.spawnSync(process.argv[2], process.argv.slice(3), { stdio: "inherit" });
process.exit(r.status ?? 1);
