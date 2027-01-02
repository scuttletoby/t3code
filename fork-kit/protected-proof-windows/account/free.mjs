// Runs as the free-time account: one job from the person's side, then ends.
import * as cp from "node:child_process";
import * as fs from "node:fs";
const base = "C:\\T3FreeTime";
const job = JSON.parse(fs.readFileSync(base + "\\job.json", "utf8"));
const r = cp.spawnSync(process.execPath, ["C:\\lab-tools\\account\\" + job.script, ...(job.args ?? [])], { cwd: base, encoding: "utf8", timeout: job.timeout ?? 120000, maxBuffer: 1e8 });
fs.writeFileSync(`${base}\\out\\${job.id}.part`, JSON.stringify({ status: r.error?.code ?? r.status, out: r.stdout, err: (r.stderr ?? "").slice(-3000) }));
fs.renameSync(`${base}\\out\\${job.id}.part`, `${base}\\out\\${job.id}.json`);
