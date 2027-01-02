import type { ServerProvider } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

type Limits = ServerProvider["usageLimits"];

/** A failed read keeps the account's last reading, so only the log can say why that one ages. */
export const logFailedUsageRead = (read: Limits | { readonly usageLimits: Limits }) => {
  const limits = read !== undefined && "usageLimits" in read ? read.usageLimits : read;
  return limits?.unavailable?.reason === "probeFailed"
    ? Effect.logWarning("Codex usage read failed", { reason: limits.unavailable.message })
    : Effect.void;
};
