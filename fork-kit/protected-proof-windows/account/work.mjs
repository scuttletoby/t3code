// Ordinary work as the free-time account. usage: node work.mjs <node|dotnet|rust|agents|t3>
import * as fs from "node:fs";
import * as http from "node:http";
import { free, must, ps, say, sh, wait } from "./lib.mjs";
const part = process.argv[2];
must(ps("install"));
if (process.argv[3] === "quiet") say("no listing above", must(ps("quiet", "C:\\lab-work\\secret;" + process.env.USERPROFILE)).text);
if (part === "policy") {
  // A T3 that does not know the protection record (here: the published release) must not start at all.
  const serve = (name, port) => { const r = sh("C:\\lab-tools\\t3app\\t3.exe", ["serve", "--host", "127.0.0.1", "--port", String(port), "--base-dir", "C:\\lab-tools\\home" + port], { timeout: 15000 }); say(name, r.status + " " + r.text.replace(/[A-Za-z0-9_-]{24,}/g, "***").slice(-500)); };
  serve("older T3 without the record", 18991);
  fs.mkdirSync("C:\\Program Files\\T3Code", { recursive: true });
  fs.writeFileSync("C:\\Program Files\\T3Code\\policy.json", JSON.stringify({ schemaVersion: 1, organization: "This computer", protectedProjects: [] }));
  serve("older T3 with the record", 18992);
  process.exit(0);
}
if (part === "t3") {
  const before = performance.now();
  free("work-free.mjs", ["t3"], 150000).then((r) => say("server ended", (r.out ?? r.refused ?? "").slice(-1500) + (r.err ?? "").slice(-800)));
  let answer;
  for (let i = 0; i < 260 && !/^200/.test(answer ?? ""); i++) {
    await wait(500);
    answer = await new Promise((ok) => http.get("http://127.0.0.1:18990/.well-known/t3/environment", (r) => { let b = ""; r.on("data", (d) => (b += d)).on("end", () => ok(r.statusCode + " " + b.slice(0, 600))); }).on("error", () => ok()));
  }
  say("the person's side reaches the free-time T3 after ms", Math.round(performance.now() - before)); say("answer", answer ?? "none");
  for (const path of ["/", "/api/auth/session", "/mcp", "/api/preview/tunnel"]) say("without a pairing " + path, await new Promise((ok) => http.get("http://127.0.0.1:18990" + path, (r) => { let b = ""; r.on("data", (d) => (b += d)).on("end", () => ok(r.statusCode + " " + b.slice(0, 160).replace(/\s+/g, " "))); }).on("error", (e) => ok(e.code))));
  process.exit(0);
}
const r = await free("work-free.mjs", [part], 240000);
console.log(r.out ?? r.refused, r.err ?? "");
if (r.status !== 0) process.exitCode = 1;
