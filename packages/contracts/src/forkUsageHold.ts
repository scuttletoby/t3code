/**
 * Fork (issue 3116): on a queued run, why a typed message is not sent yet: its account read out of
 * usage for its model until `resetsAt`. Written by apps/server/src/fork/usageHold.ts. It stays on the
 * run once it is sent, so that a message the provider refuses again is held again.
 */
import * as Schema from "effect/Schema";

import { ProviderInstanceId } from "./providerInstance.ts";

export const ForkUsageHold = Schema.Struct({
  instanceId: ProviderInstanceId,
  model: Schema.String,
  /** The account's name as it was then. */
  name: Schema.String,
  resetsAt: Schema.String,
});
export type ForkUsageHold = typeof ForkUsageHold.Type;
