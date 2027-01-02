// As the free-time account: everything two accounts share when both run without a window in session 0.
import * as cp from "node:child_process";
const r = cp.spawnSync("powershell.exe", ["-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", "C:\\lab-tools\\account\\session0.ps1"], { encoding: "utf8", timeout: 50000 });
const out = {}; for (const l of (r.stdout + r.stderr).split(/\r?\n/)) { const i = l.indexOf("="); if (i > 0) out["session 0: " + l.slice(0, i)] = l.slice(i + 1).trim().slice(0, 300); }
console.log(JSON.stringify(out));
