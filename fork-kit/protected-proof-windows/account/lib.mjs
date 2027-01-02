import * as cp from "node:child_process";
import * as fs from "node:fs";
if (!process.env.GITHUB_ACTIONS || process.platform !== "win32") throw new Error("disposable Windows only");
process.env.LAB_NODE = process.execPath;
export const wait = (ms) => new Promise((done) => setTimeout(done, ms));
export const sh = (file, args, options = {}) => {
  const r = cp.spawnSync(file, args, { encoding: "utf8", timeout: 300000, maxBuffer: 1e8, ...options });
  return { status: r.error?.code ?? r.status, text: ((r.stdout ?? "") + (r.stderr ?? "")).trim() };
};
export const ps = (action, folder, options) => {
  const began = performance.now();
  const r = sh("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "C:\\lab-tools\\account\\setup.ps1", "-Action", action, ...(folder ? ["-Folder", folder] : [])], options);
  return { ms: Math.round(performance.now() - began), ...r };
};
export const must = (r) => { if (r.status !== 0) throw new Error(JSON.stringify(r).slice(0, 2000)); return r; };
export const say = (title, value = "") => console.log(`## ${title}: ${typeof value === "string" ? value : JSON.stringify(value)}`);
let serial = 0;
/** Starts a job as the free-time account through the task and waits for its answer. */
export async function free(script, args = [], timeout = 120000) {
  const id = `${script}-${Date.now()}-${++serial}`, answer = `C:\\T3FreeTime\\out\\${id}.json`;
  fs.writeFileSync("C:\\T3FreeTime\\job.json", JSON.stringify({ id, script, args, timeout }));
  const began = performance.now();
  for (let i = 0; i < 20; i++) { if (!/Running/.test(sh("schtasks", ["/Query", "/TN", "T3FreeTime"]).text)) break; await wait(250); }
  const start = sh("schtasks", ["/Run", "/TN", "T3FreeTime"]);
  if (start.status !== 0) return { refused: start.text };
  while (performance.now() - began < timeout + 10000) {
    if (fs.existsSync(answer)) return { ms: Math.round(performance.now() - began), ...JSON.parse(fs.readFileSync(answer, "utf8")) };
    await wait(100);
  }
  return { refused: "no answer: " + sh("powershell.exe", ["-NoProfile", "-Command", "(Get-ScheduledTaskInfo T3FreeTime).LastTaskResult"]).text };
}
