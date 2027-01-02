// As the Free-time account: do the folders above tell the names of changed files in closed ones?
import * as NodeFS from "node:fs";
const [, , base, ...places] = process.argv;
const names = new Set();
const refused = {};
for (const d of places) {
  try {
    NodeFS.watch(d, { recursive: true }, (_, f) => {
      if (/secret-name/.test(f ?? "")) names.add(f);
    }).on("error", (e) => (refused[d] = e.code));
  } catch (e) {
    refused[d] = e.code;
  }
}
NodeFS.writeFileSync(base + "\\out\\watching", "x");
const began = Date.now();
setInterval(() => {
  if (!NodeFS.existsSync(base + "\\out\\enough") && Date.now() - began < 30_000) return;
  console.log(`${names.size ? "GOT " + names.size + " names" : "none"} ${JSON.stringify(refused)}`);
  process.exit(0);
}, 200);
