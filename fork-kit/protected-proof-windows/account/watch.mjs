// Names of changed files in closed folders, before and after the folders above refuse listing.
import * as fs from "node:fs";
import * as os from "node:os";
import { free, must, ps, say, sh, wait } from "./lib.mjs";
const secret = "C:\\lab-work\\secret", home = os.homedir() + "\\lab-closed"; for (const d of [secret + "\\sub", home]) fs.mkdirSync(d, { recursive: true });
must(ps("install"));
const look = async (title) => {
  for (const f of ["watching", "enough"]) fs.rmSync("C:\\T3FreeTime\\out\\" + f, { force: true });
  const seen = free("names.mjs", [], 25000); for (let i = 0; i < 60 && !fs.existsSync("C:\\T3FreeTime\\out\\watching"); i++) await wait(200);
  for (let i = 0; i < 12; i++) { const f = `${secret}\\sub\\secret-name-${i}-${Date.now()}.txt`; fs.writeFileSync(f, "x"); fs.writeFileSync(home + `\\secret-name-${i}.txt`, "x" + Date.now()); await wait(200); }
  await wait(500); fs.writeFileSync("C:\\T3FreeTime\\out\\enough", "x"); const r = await seen; say(title, (r.out ?? r.refused) + (r.err ?? "").slice(-200));
};
const before = ["C:\\", "C:\\Users", "C:\\lab-work"].map((d) => sh("icacls", [d]).text);
await look("open folder (control)"); must(ps("protect", secret)); must(ps("parents", secret)); await look("closed folder, names by watching"); const t = performance.now(); say("no listing above", must(ps("quiet", `${secret};${os.homedir()}`)).text + ` ${Math.round(performance.now() - t)} ms`); await look("names after that");
const again = ["C:\\", "C:\\Users", "C:\\lab-work"].map((d) => sh("icacls", [d]).text); say("only one line more each", again.map((x, i) => x.split("\n").length - before[i].split("\n").length));
say("a folder below C:\\ keeps its rights", !/t3-free/.test(sh("icacls", ["C:\\Windows"]).text + sh("icacls", ["C:\\Program Files"]).text));
process.exit(0);
