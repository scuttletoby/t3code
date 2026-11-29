/**
 * Fork: the slot gate's machine count (`SlotGate.usage`) beside server-runtime.json, for the
 * agent-slots hook instead of a process count (fork issue 849). A reader counts it only for the pid
 * in server-runtime.json and while fresh, so a stopped server's file counts for nothing.
 */
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schedule from "effect/Schedule";
import * as Schema from "effect/Schema";

import * as ServerConfig from "../config.ts";
import * as SlotGate from "../slots/SlotGate.ts";

/** The file's name, in the folder of the server's server-runtime.json. */
export const AGENT_SLOTS_COUNT_FILE = "agent-slots.json";

/** How often the count is written again; the hook counts a file older than 90 s as stale. */
export const AGENT_SLOTS_COUNT_INTERVAL = Duration.seconds(20);

const CountContents = Schema.Struct({
  version: Schema.Literal(1),
  pid: Schema.Number,
  writtenAt: Schema.String,
  /** null: agent slots are off, or the gate could not read the running agents or the held slots. */
  slots: Schema.NullOr(
    Schema.Struct({
      used: Schema.Number,
      /** null: no limit for the whole machine. */
      max: Schema.NullOr(Schema.Number),
    }),
  ),
});
type AgentSlotsCount = typeof CountContents.Type;
const encodeCount = Schema.encodeEffect(Schema.fromJsonString(CountContents));

/** What the file holds for the process `pid`, from one `SlotGate.usage` read. */
const countContents = (
  pid: number,
  writtenAt: string,
  usage: SlotGate.SlotUsage | null,
): AgentSlotsCount => ({
  version: 1,
  pid,
  writtenAt,
  slots: usage === null ? null : { used: usage.machine.used, max: usage.machine.max },
});

/** One write of the gate's current count. A failed write only logs: the hook then counts processes. */
export const writeCount = Effect.gen(function* () {
  const config = yield* ServerConfig.ServerConfig;
  const path = yield* Path.Path;
  const gate = yield* SlotGate.SlotGate;
  const filePath = path.join(path.dirname(config.serverRuntimeStatePath), AGENT_SLOTS_COUNT_FILE);
  const usage = yield* gate.usage;
  const now = DateTime.formatIso(yield* DateTime.now);
  yield* encodeCount(countContents(process.pid, now, usage)).pipe(
    Effect.flatMap((json) => writeFileStringAtomically({ filePath, contents: `${json}\n` })),
    Effect.catchCause((cause) =>
      Effect.logWarning("agent slots count file: write failed", { filePath, cause }),
    ),
  );
}).pipe(Effect.withSpan("fork.agentSlotsCountFile.write"));

/**
 * In server.ts's runtime services, beside the slot gate (fork/forkLayers.ts): the first write at
 * once, before the layer is built, then one every `AGENT_SLOTS_COUNT_INTERVAL`.
 */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    yield* writeCount;
    yield* writeCount.pipe(
      Effect.delay(AGENT_SLOTS_COUNT_INTERVAL),
      Effect.repeat(Schedule.forever),
      Effect.forkScoped,
    );
  }),
);
