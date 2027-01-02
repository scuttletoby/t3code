/** Fork: a computer with a protected project that refused this device; the sentence is its own. */
import type { EnvironmentDeviceRefusedError } from "@t3tools/contracts";

import { ConnectionBlockedError } from "../connection/model.ts";

/** Blocked, so the app does not try again by itself: only the person can change the answer. */
export const deviceRefused = (
  error: EnvironmentDeviceRefusedError,
  via: ConnectionBlockedError["via"],
) =>
  new ConnectionBlockedError({
    reason: "permission",
    detail: error.reason,
    traceId: error.traceId,
    hop: "server",
    ...(via === undefined ? {} : { via }),
  });
