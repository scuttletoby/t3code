import type { OrchestrationV2Run } from "@t3tools/contracts";

/** Fork (issue 3116): a typed message that only waits for its account's usage; nobody paused it. */
export const waitsForUsage = (run: OrchestrationV2Run): boolean =>
  run.status === "queued" && run.queueHeld !== true && run.usageHold !== undefined;
