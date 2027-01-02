/**
 * Fork (issue 3377): sends the take-backs kept while a linked machine was away (cardWithdrawals.ts)
 * once it answers, each until that machine took it, refused it or no longer knows the card.
 */
import type { EnvironmentId } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";

import type { McpThreadInvocationScope as ThreadScope } from "../mcp/McpInvocationContext.ts";
import { ThreadToolkit } from "../mcp/toolkits/thread/tools.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import { type CardWithdrawal, makeCardWithdrawals, sameCard } from "./cardWithdrawals.ts";
import type { ReadRemotePrompts } from "./remoteTaskPrompts.ts";

const EVERY = Duration.seconds(15);
/** A machine away for longer keeps its card; the owner or an agent can still take it back. */
const KEEP_MS = 7 * 24 * 60 * 60 * 1000;
/** The other machine's own "no": asking again gets the same. */
const FINAL: ReadonlySet<string> = new Set([
  "invalid_request",
  "capability_denied",
  "thread_not_found",
]);

export const flush = Effect.fn("fork.cardWithdrawals.flush")(function* (input: {
  readonly here: EnvironmentId;
  readonly read: ReadRemotePrompts;
  readonly forwarding: Pick<PeerForwarding.PeerForwarding["Service"], "call">;
}) {
  const store = yield* makeCardWithdrawals;
  const waiting = yield* store.read;
  const now = yield* Clock.currentTimeMillis;
  const away = new Set<EnvironmentId>();
  for (const each of waiting) {
    if (away.has(each.environmentId)) continue;
    const drop = (outcome: string) =>
      store
        .update((kept) => kept.filter((other) => !sameCard(other, each)))
        .pipe(
          Effect.andThen(
            Effect.logInfo("card take-back for a linked machine ended", {
              requestId: each.requestId,
              outcome,
            }),
          ),
        );
    if (now - each.at > KEEP_MS) {
      yield* drop("too old");
      continue;
    }
    const answer = yield* input.read(each);
    if (answer.type === "unknown" && answer.reason !== "older" && answer.reason !== "refused") {
      away.add(each.environmentId);
      continue;
    }
    yield* input.forwarding
      .call(scopeOf(input.here, each), ThreadToolkit.tools.t3_pending_request, each.environmentId, {
        action: "respond",
        threadId: each.threadId,
        requestId: each.requestId,
        withdraw: each.reason,
      })
      .pipe(
        Effect.matchEffect({
          onSuccess: () => drop("taken back"),
          onFailure: (error) => (FINAL.has(error.code) ? drop(error.message) : Effect.void),
        }),
      );
  }
});

/** As the thread that took it back, as peer/RemoteDelegation.ts `followScope` does. */
const scopeOf = (here: EnvironmentId, each: CardWithdrawal): ThreadScope => ({
  environmentId: here,
  requestNamespace: `card-withdrawal:${each.parentThreadId}`,
  thread: {
    threadId: each.parentThreadId,
    providerSessionId: `card-withdrawal:${each.threadId}`,
    providerInstanceId: each.providerInstanceId,
  },
  client: undefined,
  capabilities: new Set(["orchestration"]),
  issuedAt: 0,
});

/** The loop, for the linked tasks' watcher (remoteTaskPromptWakes.ts). */
export const make = Effect.fn("fork.cardWithdrawals.make")(function* (read: ReadRemotePrompts) {
  const forwarding = yield* PeerForwarding.PeerForwarding;
  const environment = yield* ServerEnvironment.ServerEnvironment;
  const here = yield* environment.getEnvironmentId;
  return flush({ here, read, forwarding }).pipe(
    Effect.catchCause((cause) =>
      Effect.logWarning("card take-backs for linked machines could not be sent", { cause }),
    ),
    Effect.andThen(Effect.sleep(EVERY)),
    Effect.forever,
  );
});
