// As the free-time account: watch every open folder above and see whether names inside closed folders come out.
import * as fs from "node:fs";
const names = new Set(), out = {};
for (const d of ["C:\\", "C:\\Users"]) try { fs.watch(d, { recursive: true }, (_, f) => { if (/secret-name/.test(f ?? "")) names.add(d + " -> " + f); }).on("error", (e) => (out[d] = e.code)); } catch (e) { out[d] = e.code; }
fs.writeFileSync("C:\\T3FreeTime\\out\\watching", "x");
const t = Date.now(); const i = setInterval(() => { if (fs.existsSync("C:\\T3FreeTime\\out\\enough") || Date.now() - t > 18000) { clearInterval(i); console.log((names.size ? "GOT " + names.size + " names: " : "none ") + [...names].slice(0, 2).join(" ; ") + " " + JSON.stringify(out)); process.exit(0); } }, 200);
