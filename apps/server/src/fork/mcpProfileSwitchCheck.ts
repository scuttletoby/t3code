/**
 * Fork (MCP profiles, #879): upstream's switch plan (every move to another provider instance) refuses
 * a driver that cannot run the thread's profile before anything is written; there the turn check
 * (mcpProfileTurnCheck.ts) would refuse every turn. Same rule as that check and the model pickers.
 */
import type { ModelSelection, ProviderDriverKind } from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import {
  ClaudeMcpProfileError,
  type LineageThread,
  makeThreadMcpProfiles,
} from "./claudeMcpProfile.ts";
import { mcpProfileDriverRefusal } from "./mcpProfile.ts";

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

/**
 * Not refused: an unregistered target (upstream's plan refuses it), a move within the driver the
 * thread is on (no worse than now), or a profile that cannot be worked out (the turn check refuses
 * it on every provider alike).
 */
export const layer = Layer.effect(
  McpProfileSwitchCheck,
  Effect.gen(function* () {
    const profileFor = yield* makeThreadMcpProfiles;
    return McpProfileSwitchCheck.of({
      check: Effect.fn("McpProfileSwitchCheck.check")(function* (
        { thread },
        current,
        target,
        targetSelection,
      ) {
        if (Option.isNone(target)) return;
        if (Option.isSome(current) && current.value.driver === target.value.driver) return;
        const resolved = yield* profileFor(thread).pipe(Effect.orElseSucceed(() => null));
        if (resolved === null) return;
        const reason = mcpProfileDriverRefusal(
          resolved,
          target.value.driver,
          targetSelection.instanceId,
          "switch",
        );
        if (reason !== null) return yield* new ClaudeMcpProfileError({ reason });
      }),
    });
  }),
);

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
