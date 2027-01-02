// Windows: what the second account's task runs. Starts the program named in job.json and keeps its words.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
const home = process.argv[2];
const job = JSON.parse(fs.readFileSync(path.join(home, "job.json"), "utf8"));
for (const dir of [job.env.TEMP, job.env.APPDATA, job.env.LOCALAPPDATA]) fs.mkdirSync(dir, { recursive: true });
const r = cp.spawnSync(job.file, job.args, { cwd: job.cwd, env: { ...process.env, ...job.env }, encoding: "utf8", timeout: 75000, input: "", maxBuffer: 1e8 });
fs.writeFileSync(job.out + ".part", JSON.stringify({ status: r.error?.code ?? r.status, text: ((r.stdout ?? "") + (r.stderr ?? "")).trim() }));
fs.renameSync(job.out + ".part", job.out);
