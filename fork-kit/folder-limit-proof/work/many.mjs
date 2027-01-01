// T3 holds many agents at once: one helper program per agent, each with its own limit.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import { install, lab, open, output, say } from "./lab.mjs";

const folder = (n) => path.join(lab, "many-" + n);
if (process.argv[2]) {
  const n = Number(process.argv[2]);
  const began = Date.now();
  try {
    await open({ write: [folder(n)] });
    const other = path.join(folder((n + 1) % 12), "from-other.txt");
    const code = `const fs=require("fs"),r=[];for(const f of [${JSON.stringify(path.join(folder(n), "own.txt"))},${JSON.stringify(other)}])try{fs.writeFileSync(f,"x");r.push("written")}catch(e){r.push(e.code)}console.log(r.join(" "))`;
    const r = await output(true, process.execPath, ["-e", code], { cwd: folder(n) });
    console.log(`open after ${Date.now() - began} ms; own folder, next project: ${r.text.slice(-200)}`);
  } catch (error) {
    console.log("REFUSED " + String(error.message).slice(0, 200));
  }
  // Every one stays open until the last has tried.
  await new Promise((resolve) => process.stdin.once("end", resolve).resume());
  process.exit(0);
}
for (let n = 0; n < 12; n++) fs.mkdirSync(folder(n), { recursive: true });
await install();
await open({ write: [folder(0)] });
const { close } = await import("./lab.mjs");
await close();
const children = Array.from({ length: 12 }, (_, n) => cp.spawn(process.execPath, [import.meta.filename, String(n)], { stdio: ["pipe", "pipe", "inherit"] }));
await Promise.all(children.map((child, n) => new Promise((resolve) => child.stdout.once("data", (data) => resolve(say("agent " + (n + 1), String(data).trim()))))));
for (const child of children) child.stdin.end();
process.exit(0);
