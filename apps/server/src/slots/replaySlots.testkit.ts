/** Fork: what upstream's replay tests give the slot gate their graph brings along (SlotGate.Replay). */
import * as Layer from "effect/Layer";

import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as SlotGate from "./SlotGate.ts";

export const layer = Layer.merge(
  Layer.mock(HostResources.HostResources)({}),
  Layer.succeed(SlotGate.Replay, true),
);
