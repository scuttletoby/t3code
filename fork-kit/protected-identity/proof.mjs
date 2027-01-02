// Prints what protectedSystem.ts answers on this machine, and fails when a folder has no number.
import * as Effect from "effect/Effect";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as fs from "node:fs"; import * as os from "node:os"; import * as path from "node:path";
import { hostSystem } from "./src/fork/protectedSystem.ts";
const run = (e) => Effect.runPromise(Effect.provide(e, NodeServices.layer));
const system = await run(hostSystem(process.platform));
const root = fs.mkdtempSync(path.join(process.env.RUNNER_TEMP ?? os.tmpdir(), "proof-"));
const at = (n) => path.join(root, n); const number = (n) => run(system.folderNumber(at(n)));
console.log(JSON.stringify({ kind: system.kind, version: await run(system.version), account: await run(system.account), node: process.version }, null, 1));
fs.mkdirSync(at("app")); const first = await number("app");
fs.renameSync(at("app"), at("moved")); const moved = await number("moved");
fs.mkdirSync(at("app")); const beside = await number("app");
fs.rmdirSync(at("moved")); fs.mkdirSync(at("moved")); const again = await number("moved");
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const result = { first, beside, again, sameAfterRename: same(first, moved), otherBeside: !same(first, beside), otherAfterDelete: !same(first, again) };
console.log(JSON.stringify(result, null, 1));
if (!first || !result.sameAfterRename || !result.otherBeside || !result.otherAfterDelete) process.exit(1);
