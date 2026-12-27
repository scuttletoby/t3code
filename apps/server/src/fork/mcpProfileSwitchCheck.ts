/**
 * Fork (MCP profiles): the check upstream's provider switch plan reads. ThreadManagementService loads
 * that plan and the profile resolver's imports lead back to ThreadManagementService, so import only
 * types from the resolver here; the check itself is in mcpProfileSwitchCheckLayer.ts.
 */
import type { ModelSelection } from "@t3tools/contracts/modelSelection";
import type { ProviderDriverKind } from "@t3tools/contracts/providerInstance";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import type { ClaudeMcpProfileError, LineageThread } from "./claudeMcpProfile.ts";

/** What the plan knows of an instance: its driver, or none when it is not registered. */
type InstanceDriver = Option.Option<{ readonly driver: ProviderDriverKind }>;

type SwitchCheck = (
  projection: { readonly thread: LineageThread },
  current: InstanceDriver,
  target: InstanceDriver,
  targetSelection: Pick<ModelSelection, "instanceId">,
) => Effect.Effect<void, ClaudeMcpProfileError>;

export class McpProfileSwitchCheck extends Context.Service<
  McpProfileSwitchCheck,
  { readonly check: SwitchCheck }
>()("t3/fork/mcpProfileSwitchCheck") {}

const NO_CHECK: SwitchCheck = () => Effect.void;

/**
 * The check for upstream's switch plan, read as its layer is built: none in a runtime without the
 * fork's layers (upstream's own tests). The span shows the real server's plan found it
 * (holdWork.boot.test.ts).
 */
export const switchCheck: Effect.Effect<SwitchCheck> = Effect.serviceOption(
  McpProfileSwitchCheck,
).pipe(
  Effect.flatMap(
    Option.match({
      onNone: () => Effect.succeed(NO_CHECK),
      onSome: (service) =>
        Effect.succeed(service.check).pipe(Effect.withSpan("McpProfileSwitchCheck.wired")),
    }),
  ),
);
