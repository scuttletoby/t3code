/**
 * Fork: the services one /ws connection gets in place of the server's own, in one layer line of
 * upstream's ws.ts: settings whose saves drop the rules of deleted threads, the provider registry
 * whose lists carry the learned weekly cost (fork issue 2781), and the self update that takes the
 * newest build there is for this system (fork issue 2828).
 */
import * as Layer from "effect/Layer";

import { layerPruningSettings } from "./accountThreadRulesPrune.ts";
import { layerClientRegistry } from "./fleetUsage/weeklyCost.ts";
import * as NewestSystemBuild from "./newestSystemBuild.ts";

export const layer = Layer.mergeAll(
  layerPruningSettings,
  layerClientRegistry,
  NewestSystemBuild.layer,
);
