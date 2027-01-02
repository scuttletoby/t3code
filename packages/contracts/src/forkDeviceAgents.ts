/**
 * Fork: what a desktop app tells the computer it connects to: do agents run in the app's account?
 * A computer with a protected project lets it in only with "no".
 */
import * as Schema from "effect/Schema";
import * as HttpServerRespondable from "effect/http/HttpServerRespondable";
import * as HttpServerResponse from "effect/http/HttpServerResponse";

import { TrimmedNonEmptyString } from "./baseSchemas.ts";

export const ClientAgents = Schema.Literals(["yes", "no"]);
export type ClientAgents = typeof ClientAgents.Type;

/** The name every desktop app gives itself, also those from before it had to answer. */
export const DESKTOP_APP_LABEL = "T3 Code Desktop";

/** Where the answer travels in a socket's address. */
export const CLIENT_AGENTS_QUERY_PARAM = "clientAgents";

/** This device may not sign in here. `reason` is what the person reads. */
export class EnvironmentDeviceRefusedError extends Schema.TaggedError<EnvironmentDeviceRefusedError>()(
  "EnvironmentDeviceRefusedError",
  {
    code: Schema.Literal("device_refused"),
    reason: TrimmedNonEmptyString,
    traceId: TrimmedNonEmptyString,
  },
  { httpApiStatus: 403 },
) {
  [HttpServerRespondable.symbol]() {
    return HttpServerResponse.schemaJson(EnvironmentDeviceRefusedError)(this, { status: 403 });
  }

  override get message(): string {
    return this.reason;
  }
}
