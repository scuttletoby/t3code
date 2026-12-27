/**
 * A host that reads as idle, for tests that build the runtime core (which holds the agent slot
 * gate, and the gate reads host memory) but never start an agent.
 */
import { CALM_HOST_PRESSURE } from "@t3tools/contracts/resourceTelemetry";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import * as HostResources from "../resourceTelemetry/HostResources.ts";

export const layerIdleHost = Layer.succeed(
  HostResources.HostResources,
  HostResources.HostResources.of({
    read: Effect.succeed({
      sampledAt: 0,
      cpuUtilization: null,
      cpuCount: 1,
      availableMemoryBytes: 0,
      totalMemoryBytes: 0,
      diskFreeBytes: null,
      diskTotalBytes: null,
    }),
    pressure: Stream.never,
    readPressure: Effect.succeed(CALM_HOST_PRESSURE),
  }),
);
