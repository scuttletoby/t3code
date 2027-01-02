// Runs in a task: one job from job.json in the folder it is given, then ends.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
const base = process.argv[2];
const job = JSON.parse(NodeFS.readFileSync(base + "\\job.json", "utf8"));
const r = NodeChildProcess.spawnSync(
  process.execPath,
  ["C:\\lab-tools\\" + job.script, ...job.args],
  {
    cwd: base,
    encoding: "utf8",
    timeout: job.timeout,
    maxBuffer: 1e8,
  },
);
const answer = `${base}\\out\\${job.id}`;
NodeFS.writeFileSync(
  answer + ".part",
  JSON.stringify({
    status: r.error?.code ?? r.status,
    out: r.stdout ?? "",
    err: (r.stderr ?? "").slice(-3000),
  }),
);
NodeFS.renameSync(answer + ".part", answer + ".json");
