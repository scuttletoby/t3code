/** The slot filler's optional per-agent reading. Never publish thread ids or cgroup paths. */
import { NonNegativeInt } from "@t3tools/contracts";
import { AgentScope, type AgentControlGroups } from "@t3tools/shared/AgentScope";
import {
  CGROUPS_AT_ONCE,
  inGroups,
  nodeCapacityHost,
  type CapacityHost,
} from "@t3tools/shared/capacityReadings";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import { linkedSnapshotHash } from "../peer/linkedSnapshotHash.ts";

export const AgentMemory = Schema.Struct({
  availableMb: NonNegativeInt,
  sliceFreeMb: NonNegativeInt,
  residentMb: Schema.Record(Schema.String, NonNegativeInt),
});

export const memoryKey = (threadId: string) => linkedSnapshotHash(`agent-memory:${threadId}`);

const MiB = 1024 ** 2;

export async function sampleAgentMemory(
  host: Pick<CapacityHost, "readFile">,
  groups: AgentControlGroups,
): Promise<typeof AgentMemory.Type | undefined> {
  const read = async (path: string) => {
    const file = await host.readFile(path);
    return "text" in file ? file.text.trim() : "";
  };
  // Only private scopes. Credit resident anonymous memory, never file cache, peaks or swap.
  const scopes = groups.scopes.filter((scope) => scope.threadId !== undefined);
  const resident = await inGroups(scopes, CGROUPS_AT_ONCE, async ({ path, threadId }) => {
    const stat = await read(`/sys/fs/cgroup${path}/memory.stat`);
    const bytes = Number(/^anon (\d+)$/m.exec(stat)?.[1]);
    return threadId && Number.isSafeInteger(bytes)
      ? [[memoryKey(threadId), Math.floor(bytes / MiB)] as const]
      : [];
  });
  // Re-read host availability after the scopes: the ordinary host snapshot can be cached.
  const base = `/sys/fs/cgroup${groups.slice}`;
  const [high, max, current, info] = await Promise.all([
    read(`${base}/memory.high`),
    read(`${base}/memory.max`),
    read(`${base}/memory.current`),
    read("/proc/meminfo"),
  ]);
  const limit = (s: string) => (s === "max" ? Infinity : /^\d+$/.test(s) ? Number(s) : NaN);
  const cap = Math.min(limit(high), limit(max));
  const available = Number(/^MemAvailable:\s+(\d+) kB$/m.exec(info)?.[1]);
  if (
    !Number.isSafeInteger(cap) ||
    !Number.isSafeInteger(available) ||
    !/^\d+$/.test(current) ||
    !Number.isSafeInteger(Number(current))
  )
    return undefined;
  return {
    availableMb: Math.floor(available / 1024),
    sliceFreeMb: Math.max(0, Math.floor((cap - Number(current)) / MiB)),
    residentMb: Object.fromEntries(resident.flat()),
  };
}

export const readAgentMemory = Effect.gen(function* () {
  const groups = yield* (yield* AgentScope).controlGroups;
  if (groups === undefined) return undefined;
  const host = nodeCapacityHost(yield* HostProcess.Platform);
  return yield* Effect.tryPromise({
    try: () => sampleAgentMemory(host, groups),
    catch: () => "unreadable" as const,
  });
}).pipe(
  Effect.timeout("500 millis"),
  Effect.catchCause(() => Effect.undefined),
);
