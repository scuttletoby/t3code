/** Fork: the sign-in routes' question to fork/protectedDevices.ts, answered before a code is spent. */
import { type AuthTokenExchangeRequest, EnvironmentDeviceRefusedError } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import type * as HttpServerRequest from "effect/http/HttpServerRequest";

import * as ServerConfig from "../config.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import { signInRefusal } from "./protectedDevices.ts";

export const makeDeviceCheck = Effect.fnUntraced(function* (traceId: Effect.Effect<string>) {
  const policy = yield* ManagedPolicy.ManagedPolicy;
  const config = yield* ServerConfig.ServerConfig;
  return Effect.fn("ProtectedDevices.check")(function* (
    request: HttpServerRequest.HttpServerRequest,
    credential: string,
    payload?: Pick<AuthTokenExchangeRequest, "client_label" | "client_agents">,
  ) {
    const reason = yield* signInRefusal(policy, config, credential, {
      label: payload?.client_label,
      agents: payload?.client_agents,
      userAgent: request.headers["user-agent"],
    });
    if (reason === undefined) return;
    return yield* new EnvironmentDeviceRefusedError({
      code: "device_refused",
      reason,
      traceId: yield* traceId,
    });
  });
});
