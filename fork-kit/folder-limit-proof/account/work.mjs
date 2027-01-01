// Ordinary work as the free-time account. usage: node work.mjs <node|dotnet|rust|agents|t3>
import * as fs from "node:fs";
import * as http from "node:http";
import { free, must, ps, say, wait } from "./lib.mjs";
const part = process.argv[2];
must(ps("install"));
if (part === "t3") {
  const before = performance.now();
  free("work-free.mjs", ["t3"], 70000).then((r) => say("server ended", (r.out ?? r.refused ?? "").slice(-1500) + (r.err ?? "").slice(-800)));
  let answer;
  for (let i = 0; i < 110 && !answer; i++) {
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
