/**
 * Fork: files beside server-runtime.json for host kits: `agent-slots.json`, the slot gate's machine
 * count for the agent-slots hook (fork issue 849; fresh and own pid only), and `agent-ended.json`,
 * written again at each delegated child's end so the slot filler's path unit fills it at once (882).
 */
import type { OrchestrationV2DomainEvent } from "@t3tools/contracts/orchestrationV2";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schedule from "effect/Schedule";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import * as ServerConfig from "../config.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { isDelegatedTask, isEndedTask } from "./delegatedResults/delegatedResults.ts";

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

/** The file's name, in the folder of the server's server-runtime.json. */
export const AGENT_ENDED_FILE = "agent-ended.json";

const EndedContents = Schema.Struct({
  version: Schema.Literal(1),
  pid: Schema.Number,
  endedAt: Schema.String,
  /** Delegated children this process has seen end; each new end writes the file again. */
  ends: Schema.Number,
});
const encodeEnded = Schema.encodeEffect(Schema.fromJsonString(EndedContents));

/**
 * Writes `agent-ended.json` once per delegated child's end in `events` (a child here or a thread on
 * a linked machine). A repeated final update of the same task writes nothing; a task that is live
 * again and ends again writes again. Runs until `events` ends. A failed write only logs: the filler's
 * timer still runs it.
 */
export const writeOnEnds = Effect.fn("fork.agentEndedFile.writeOnEnds")(function* <E>(
  events: Stream.Stream<OrchestrationV2DomainEvent, E>,
) {
  const config = yield* ServerConfig.ServerConfig;
  const path = yield* Path.Path;
  const filePath = path.join(path.dirname(config.serverRuntimeStatePath), AGENT_ENDED_FILE);
  // In memory, one id per ended task: the analytics of finished tasks keep the same per process.
  const ended = new Set<string>();
  let ends = 0;
  const write = Effect.gen(function* () {
    const endedAt = DateTime.formatIso(yield* DateTime.now);
    yield* encodeEnded({ version: 1, pid: process.pid, endedAt, ends }).pipe(
      Effect.flatMap((json) => writeFileStringAtomically({ filePath, contents: `${json}\n` })),
      Effect.catchCause((cause) =>
        Effect.logWarning("agent ended file: write failed", { filePath, cause }),
      ),
    );
  });
  yield* Stream.runForEach(events, (event) => {
    if (event.type !== "subagent.updated" || !isDelegatedTask(event.payload)) return Effect.void;
    const task = event.payload;
    if (!isEndedTask(task)) {
      ended.delete(task.id);
      return Effect.void;
    }
    if (ended.has(task.id)) return Effect.void;
    ended.add(task.id);
    ends += 1;
    return write;
  });
});

/** In server.ts's runtime services (fork/forkLayers.ts), started with the server's other workers. */
export const endedLayer = Layer.effectDiscard(
  Effect.gen(function* () {
    const threads = yield* ThreadManagement.ThreadManagementService;
    yield* forkParked(writeOnEnds(threads.streamDomainEvents));
  }),
);
