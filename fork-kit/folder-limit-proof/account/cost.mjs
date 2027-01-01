import * as fs from "node:fs";
import { must, ps, say, wait } from "./lib.mjs";
must(ps("install"));
for (const count of [Number(process.argv[2])]) {
  const root = `C:\\lab-cost\\p${count}`;
  for (let i = 0; i < count; i++) { if (i % 200 === 0) fs.mkdirSync(`${root}\\d${i / 200}`, { recursive: true }); fs.writeFileSync(`${root}\\d${Math.floor(i / 200)}\\f${i}.txt`, "x"); }
  const row = { files: count };
  row.protect = must(ps("protect", root)).ms; row.scan = ps("scan", root).ms; row.scanAgain = ps("scan", root); row.scanAgain = [row.scanAgain.ms, row.scanAgain.text.slice(0, 200)];
  if (count === 30000) {
    fs.writeFileSync("C:\\lab-cost\\in.txt", "x"); let seen; const w = fs.watch(root, { recursive: true }, (_, f) => { if (/in\.txt/.test(f ?? "")) seen ??= performance.now(); });
    await wait(500); const t = performance.now(); fs.renameSync("C:\\lab-cost\\in.txt", root + "\\d0\\in.txt"); await wait(1500); w.close();
    row.watcherSawMoveMs = seen && Math.round(seen - t); row.scanFinds = ps("scan", root).text;
  }
  row.unprotect = ps("unprotect", root).ms; say("cost ms", row);
}
