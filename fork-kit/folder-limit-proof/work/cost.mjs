// Seconds the limit adds to a start, on a small folder and on one with 100,000 files.
import * as fs from "node:fs";
import * as path from "node:path";
import { close, git, install, lab, open, output, resolved, say, sh, srt, srtWin, timed } from "./lab.mjs";

const node = process.execPath;
const rows = [];
const folders = process.argv[2] === "large" ? { "100,000 files": [1000, 100] } : { "50 files": [5, 10] };
for (const [name, [dirs, files]] of Object.entries(folders)) {
  const project = path.join(lab, name.replaceAll(/\W/g, ""));
  for (let d = 0; d < dirs; d++) {
    const dir = path.join(project, "d" + (d % 20), String(d));
    fs.mkdirSync(dir, { recursive: true });
    for (let f = 0; f < files; f++) fs.writeFileSync(path.join(dir, f + ".js"), "x".repeat(200));
  }
  sh(git, ["init", "-q"], { cwd: project });
  folders[name] = project;
}
const [setup] = await timed(() => install());
rows.push(["setup, once per computer", setup]);
say("setup", setup);
const warm = path.join(lab, "warm");
fs.mkdirSync(warm, { recursive: true });
const [first] = await timed(() => open({ write: [warm] }));
await close();
rows.push(["first use after setup, in an empty folder (Windows makes the account's profile)", first]);
const columns = [];
for (const project of Object.values(folders)) {
  const r = {};
  const plain = async (limited) => {
    const runs = [];
    for (let i = 0; i < 5; i++) runs.push((await output(limited, node, ["-e", "0"], { cwd: project })).ms);
    return runs.sort((a, b) => a - b)[2];
  };
  r["start a program without the limit"] = await plain(false);
  [r["open the limit, first time in this folder"]] = await timed(() => open({ write: [project] }));
  r["start a program inside the limit"] = await plain(true);
  r["git status inside"] = (await output(true, git, ["status", "--short"], { cwd: project })).ms;
  [r["close the limit"]] = await timed(() => close());
  [r["open the limit again"]] = await timed(() => open({ write: [project] }));
  await close();
  r["git status without the limit"] = (await output(false, git, ["status", "--short"], { cwd: project })).ms;
  const inner = `import("./lab.mjs").then(async l=>{const t=performance.now();await l.open({write:[process.argv[1]]});console.log(Math.round(performance.now()-t));process.exit(0)})`;
  const [whole, text] = await timed(() => sh(node, ["-e", inner, project], { cwd: import.meta.dirname }));
  r["open in a new program (the whole program)"] = `${text.text.split("\n")[0]} (${whole})`;
  let linked = 0;
  let count = 0;
  [r["look for hard links in the whole folder"]] = await timed(async () => {
    const walk = (dir) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const file = path.join(dir, entry.name);
        if (entry.isDirectory()) walk(file);
        else if (entry.isFile() && (count++, fs.lstatSync(file).nlink > 1)) linked++;
      }
    };
    walk(project);
  });
  say("files seen and linked", [count, linked]);
  [r["take the permissions off again"]] = await timed(() => say("forget", srtWin("acl", "forget", project).text.slice(0, 300)));
  say("measured", r);
  columns.push(r);
}
await timed(() => srt.uninstallWindowsSandbox({ srtWin: resolved })).then(([ms]) => rows.push(["uninstall", ms]));
for (const name of Object.keys(columns[0])) rows.push([name, columns[0][name]]);
const lines = [`| ms | ${Object.keys(folders).join(" | ")} |`, "| --- | --- |", ...rows.map((r) => `| ${r.join(" | ")} |`)];
console.log("\n" + lines.join("\n"));
fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, lines.join("\n") + "\n");
process.exit(0);
