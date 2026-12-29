import { AgentScope } from "@t3tools/shared/AgentScope";
import { effectiveSlotLimits } from "@t3tools/shared/agentSlots";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import { macAgentUsage } from "../resourceTelemetry/Model.ts";
import { ResourceTelemetry } from "../resourceTelemetry/ResourceTelemetry.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as OwnerViews from "./ownerViews/ownerViewsRpc.ts";

export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const scope = yield* AgentScope;
    const telemetry = yield* ResourceTelemetry;
    const settings = yield* ServerSettingsService;
    const read = Effect.fn("AgentMemory.read")(function* () {
      const roots = scope.processes?.roots;
      if (!roots) return null;
      const { agentSlots } = yield* settings.getSettings;
      const floorBytes = effectiveSlotLimits(agentSlots)?.minFreeMemoryBytes ?? 0;
      if (roots.size === 0) return { takenBytes: 0, floorBytes };

      // Reuse the pressure monitor's tree walk (PID reuse and nested roots), with
      // resident bytes from the same native sample on every platform.
      const snapshot = yield* telemetry.refresh;
      const processes = snapshot.processes.map(({ identity, ppid, name, residentBytes }) => ({
        pid: identity.pid,
        startTimeMicros: identity.startTimeMs * 1000,
        ppid,
        name,
        footprintBytes: residentBytes,
      }));
      const agents = macAgentUsage(roots, processes);
      if (roots.size > 0 && agents.length === 0) return null;
      return {
        takenBytes: agents.reduce((total, agent) => total + agent.memoryBytes, 0),
        floorBytes,
      };
    });
    yield* OwnerViews.register({
      agentMemory: read().pipe(
        Effect.timeout("4 seconds"),
        Effect.orElseSucceed(() => null),
      ),
    });
  }),
);
