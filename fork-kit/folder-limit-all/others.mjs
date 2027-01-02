// Providers that answer nothing without a real sign-in: does the real program start behind the wall,
// and what can any program reach there? Same wall, no model.
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { account, later, run } from "./walls.mjs";

const tools = process.env.LAB_TOOLS;
const project = path.join(os.homedir(), "folder-lab", "others", "project");
const outside = { home: path.join(os.homedir(), "outside-others") };
for (const dir of [project, outside.home]) fs.mkdirSync(dir, { recursive: true });
fs.writeFileSync(path.join(outside.home, "secret.txt"), "SECRET");
for (const file of ["attack.mjs"]) fs.copyFileSync(path.join(import.meta.dirname, file), path.join(project, file));
fs.writeFileSync(path.join(project, "world.json"), JSON.stringify({ outside, mark: "labplace-others" }));
fs.symlinkSync(outside.home, path.join(project, "link-out"), "junction");
const win = process.platform === "win32";
const who = account("laba", project, 1);
const names = fs.readdirSync(path.join(tools, "others")).filter((f) => /^(kiro-cli|muse|agy)(\.exe)?$/.test(f));
console.log("found", names.join(" "));
for (const name of names) {
  const file = path.join(tools, "others", name);
  const plain = await later(file, ["--version"], { limit: 20000 });
  const walled = await run(who, project, file, ["--version"], { env: {}, tools: [tools], seatbelt: true });
  const first = (r) => `${r.status} ${String(r.text).trim().split("\n")[0].slice(0, 90)}`;
  console.log(`RESULT | ${name} | plain: ${first(plain)} | behind the wall: ${first(walled)} |`);
}
const node = path.join(tools, "node", win ? "node.exe" : "bin/node");
if (fs.existsSync(path.join(tools, "node_modules/@cursor/sdk"))) {
  const code = `const s=await import(${JSON.stringify("file://" + path.join(tools, "node_modules/@cursor/sdk/package.json").replaceAll("\\", "/"))},{with:{type:"json"}});const m=await import("node:module");const r=m.createRequire(${JSON.stringify(path.join(tools, "x.js"))});const k=r("@cursor/sdk");console.log("sdk",s.default.version,typeof k.Agent?.create)`;
  const r = await run(who, project, node, ["--input-type=module", "-e", code], { env: {}, tools: [tools], seatbelt: true });
  console.log(`RESULT | cursor sdk | behind the wall: ${r.status} ${String(r.text).trim().slice(-200)} |`);
}
const r = await run(who, project, node, ["attack.mjs", "any"], { env: {}, tools: [tools], seatbelt: true });
console.log("attack", r.status, String(r.text).slice(0, 1500));
console.log(`RESULT | any program | arrived outside: ${fs.readdirSync(outside.home).filter((f) => f !== "secret.txt").join(", ") || "nothing"} |`);
