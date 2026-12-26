/**
 * Fork: the services one /ws connection gets in place of the server's own, in one layer line of
 * upstream's ws.ts: settings whose saves drop the rules of deleted threads, and the provider
 * registry whose lists carry the learned weekly cost (fork issue 2781).
 */
import * as Layer from "effect/Layer";

import { layerPruningSettings } from "./accountThreadRulesPrune.ts";
import { layerClientRegistry } from "./fleetUsage/weeklyCost.ts";

export const layer = Layer.mergeAll(layerPruningSettings, layerClientRegistry);
