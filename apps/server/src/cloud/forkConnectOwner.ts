import { EnvironmentHttpForbiddenError } from "@t3tools/contracts";
import { isForkRelease } from "@t3tools/shared/forkReleases";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import type { EnvironmentAuth } from "../auth/EnvironmentAuth.ts";

// A stock server, including one predating these flags, uses unprefixed Connect secrets.
export const forkRuntimeFields = {
  workHeld: Schema.optional(Schema.Boolean),
  forkConnect: Schema.optional(Schema.Boolean),
};
export const forkRuntimeFlags = (holdWork: boolean | undefined) => ({
  ...(holdWork === true ? { workHeld: true } : {}),
  ...(isForkRelease ? { forkConnect: true } : {}),
});

const connectCliSubject = isForkRelease ? "fork:cli" : "cli";

// Only the local unlink request uses this subject. Keep the scope, lifetime and revocation.
export const withConnectSubject = (
  auth: EnvironmentAuth["Service"],
): EnvironmentAuth["Service"] => ({
  ...auth,
  issueSession: (input) => auth.issueSession({ ...input, subject: connectCliSubject }),
});

export class ConnectOwnerMismatch extends Schema.TaggedError<ConnectOwnerMismatch>()(
  "ConnectOwnerMismatch",
  {},
) {
  override get message() {
    return "Use the CLI from the build running this server to manage T3 Connect.";
  }
}

export const requireConnectOwner = (forkConnect: boolean | undefined) =>
  (forkConnect === true) === isForkRelease ? Effect.void : Effect.fail(new ConnectOwnerMismatch());

// An unmodified stock CLI doesn't check the owner. Check its signed session on the
// server too. Paired clients and desktop sessions keep the normal relay:write check.
export const checkUnlinkSubject = ({ subject }: { readonly subject: string }) =>
  (subject === "cli" || subject === "fork:cli") && subject !== connectCliSubject
    ? Effect.fail(
        new EnvironmentHttpForbiddenError({ message: new ConnectOwnerMismatch().message }),
      )
    : Effect.void;
