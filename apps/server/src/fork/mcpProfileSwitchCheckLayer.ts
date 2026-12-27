/**
 * Fork (MCP profiles): a switch onto a driver that cannot run the thread's profile is refused before
 * anything is written; there the turn check (mcpProfileTurnCheck.ts) would refuse every turn.
 */
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import { ClaudeMcpProfileError, makeThreadMcpProfiles } from "./claudeMcpProfile.ts";
import { mcpProfileDriverRefusal } from "./mcpProfile.ts";
import { McpProfileSwitchCheck } from "./mcpProfileSwitchCheck.ts";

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
