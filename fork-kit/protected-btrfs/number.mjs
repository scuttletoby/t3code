// Prints what protectedSystem.ts answers for the system and for each folder given.
import * as Effect from "effect/Effect";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { protectedReasonText } from "@t3tools/contracts";
import { PROVEN_HOSTS, provenHost } from "./src/fork/protectedProven.ts";
import { hostSystem } from "./src/fork/protectedSystem.ts";
const run = (e) => Effect.runPromise(Effect.provide(e, NodeServices.layer));
const system = await run(hostSystem(process.platform));
const version = await run(system.version);
const proven = provenHost(PROVEN_HOSTS, "linux", version);
const folders = {};
for (const p of process.argv.slice(2)) folders[p] = (await run(system.folderNumber(p))) ?? null;
console.log(JSON.stringify({ version, gate: "key" in proven ? protectedReasonText(proven) : "listed", folders }));
