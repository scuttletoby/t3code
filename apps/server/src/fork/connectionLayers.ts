/** Fork services scoped to a single client connection. */
import * as Layer from "effect/Layer";

import { layerPruningSettings } from "./accountThreadRulesPrune.ts";
import { layerClientRegistry } from "./fleetUsage/weeklyCost.ts";
import * as LiveWeb from "./liveWeb.ts";
import * as NewestSystemBuild from "./newestSystemBuild.ts";

export const layer = Layer.mergeAll(
  layerPruningSettings,
  layerClientRegistry,
  LiveWeb.layer,
  NewestSystemBuild.layer,
);
