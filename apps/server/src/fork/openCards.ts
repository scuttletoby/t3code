/**
 * Fork (issue 3364): the cards a person still sees for a thread's work that no run holds open
 * (commands a guard refused, steps from `needs_you_step`): an agent lists those of its own thread
 * and of its helpers, and takes one back. Taking back only removes; it can never allow a command.
 */
import { OrchestratorMcpFailure, RuntimeRequestId, ThreadId } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

import { readCaller } from "../mcp/threadAccess.ts";
import type * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { isLinkedTaskThread } from "./childPromptAnswer.ts";
import {
  type GuardThread,
  openRequests,
  upFrom,
  withdrawGuardRequest,
} from "./guardApprovals/guardApprovals.ts";
import { makeGuardApprovalsStore } from "./guardApprovals/guardApprovalsStore.ts";
import { shellOf } from "./guardApprovals/guardThreads.ts";
import { makeNeedsYouStore } from "./needsYou/needsYouStore.ts";
import { settleStep } from "./needsYou/needsYouSteps.ts";

export const OpenCard = Schema.Struct({
  requestId: RuntimeRequestId,
  kind: Schema.Literals(["guard", "step"]),
  threadId: ThreadId,
  /** The refused command's start, or the step's title. */
  text: Schema.String,
});
export type OpenCard = typeof OpenCard.Type;

export const WithdrawSuccess = Schema.Struct({
  requestId: RuntimeRequestId,
  /** `approved`, `declined`, `done`: the person was first, and that stands. */
  card: Schema.Literals(["withdrawn", "approved", "declined", "done"]),
});

const TEXT_MAX = 200;
/** Threads walked up from a card's thread, at most. */
const STEPS_MAX = 32;

const cut = (text: string) => {
  const chars = Array.from(text);
  return chars.length <= TEXT_MAX ? text : `${chars.slice(0, TEXT_MAX - 1).join("")}…`;
};

/** Every open card of this server whose thread is known; `unread`: a list that cannot be read. */
export const readOpenCards = Effect.fn("fork.openCards.read")(function* () {
  const now = yield* Clock.currentTimeMillis;
  const guard = yield* (yield* makeGuardApprovalsStore).read;
  const steps = yield* (yield* makeNeedsYouStore).read;
  const requests = guard.ok ? openRequests(guard, now).pending : [];
  const cards = [
    ...requests.flatMap((request) =>
      request.threadId === null
        ? []
        : [
            {
              requestId: RuntimeRequestId.make(request.id),
              kind: "guard" as const,
              threadId: ThreadId.make(request.threadId),
              text: cut(request.title ?? request.command),
            },
          ],
    ),
    ...(steps.ok ? steps.records : []).flatMap((record) =>
      record.state !== "open"
        ? []
        : [
            {
              requestId: RuntimeRequestId.make(record.id),
              kind: "step" as const,
              threadId: ThreadId.make(record.threadId),
              text: cut(record.step),
            },
          ],
    ),
  ] satisfies ReadonlyArray<OpenCard>;
  return { cards, requests, unread: !guard.ok || !steps.ok };
});

type Threads = ThreadManagement.ThreadManagementService["Service"];

/**
 * Whether the caller is the card's thread or one above it: parents of helpers, then the mark of a
 * sub-orchestrator. A fork's source is not above it. A thread that cannot be read ends the walk.
 */
const reach = Effect.fn("fork.openCards.reach")(function* () {
  const { caller, scope, threads } = yield* readCaller();
  const settings = yield* Effect.serviceOption(ServerSettingsService);
  const link = scope.client?.linked === true ? scope.client : undefined;
  const isCaller = (threadId: ThreadId): Effect.Effect<boolean> => {
    if (caller !== undefined) return Effect.succeed(threadId === caller.id);
    if (link === undefined) return Effect.succeed(false);
    return (threads as Pick<Threads, "getThreadShell">).getThreadShell(threadId).pipe(
      Effect.map((shell) => shell !== null && isLinkedTaskThread(shell, link)),
      Effect.orElseSucceed(() => false),
    );
  };
  const noRoles = { getSettings: Effect.fail("no settings") } as never;
  const world = {
    shell: shellOf(
      threads,
      Option.getOrElse(settings, () => noRoles),
    ),
  };
  return Effect.fnUntraced(function* (start: string | null) {
    if (start === null) return false;
    const seen = new Set<string>();
    let id: string | null = start;
    for (let step = 0; id !== null && step < STEPS_MAX && !seen.has(id); step++) {
      seen.add(id);
      if (yield* isCaller(ThreadId.make(id))) return true;
      const shell: GuardThread | null = yield* world.shell(id);
      const up: { readonly id: string } | null =
        shell === null || shell.fork === true ? null : yield* upFrom(world, shell);
      id = up?.id ?? null;
    }
    return false;
  });
});

/** The open cards the caller may take back: all its work's, or one thread's. */
export const listOpenCards = Effect.fn("fork.openCards.list")(function* (
  threadId: ThreadId | undefined,
) {
  const { cards, unread } = yield* readOpenCards();
  const mine = yield* reach();
  const own = yield* Effect.filter(
    cards.filter((card) => threadId === undefined || card.threadId === threadId),
    (card) => mine(card.threadId),
  );
  return { cards: own, ...(unread ? { cardsUnread: true as const } : {}) };
});

const unknownCard = new OrchestratorMcpFailure({
  code: "invalid_request",
  message:
    "No open guard card or step with that id in this thread's work (answered, expired, or not yours). A provider approval: `decision` cancel. A question: `answers`.",
});
const unreadableCard = new OrchestratorMcpFailure({
  code: "orchestration_error",
  message: "The card's state could not be read or changed. It stays for the person.",
});

/** Takes one card back with a reason; the person's own answer, when it came first, stands. */
export const withdrawOpenCard = Effect.fn("fork.openCards.withdraw")(function* (input: {
  readonly threadId?: ThreadId | undefined;
  readonly requestId?: RuntimeRequestId | undefined;
  readonly reason: string;
}) {
  const { requestId } = input;
  if (requestId === undefined || input.reason.trim() === "")
    return yield* new OrchestratorMcpFailure({
      code: "invalid_request",
      message: "Taking a card back needs its `requestId` (list's `cards`) and a reason.",
    });
  const now = yield* Clock.currentTimeMillis;
  const mine = yield* reach();
  const mayTake = (threadId: string | null) =>
    input.threadId !== undefined && input.threadId !== threadId
      ? Effect.succeed(false)
      : mine(threadId);
  const guard = yield* withdrawGuardRequest(
    yield* makeGuardApprovalsStore,
    requestId,
    mayTake,
    now,
  );
  if (guard === "unreadable") return yield* unreadableCard;
  if (guard !== "unknown") return yield* taken(requestId, guard, input.reason);

  const steps = yield* makeNeedsYouStore;
  const loaded = yield* steps.read;
  if (!loaded.ok) return yield* unreadableCard;
  const step = loaded.records.find((record) => record.id === requestId);
  if (step === undefined || !(yield* mayTake(step.threadId))) return yield* unknownCard;
  const state = yield* steps
    .update((records) => {
      const by = { kind: "thread", threadId: step.threadId } as const;
      const settled = settleStep(records, { id: step.id, by, now });
      return settled.type === "settled"
        ? { records: settled.records, answer: "withdrawn" as const }
        : { records: null, answer: settled.type === "already" ? settled.record.state : null };
    })
    .pipe(Effect.mapError(() => unreadableCard));
  if (state === null || state === "open") return yield* unknownCard;
  return yield* taken(requestId, state, input.reason);
});

const taken = (
  requestId: RuntimeRequestId,
  card: (typeof WithdrawSuccess.Type)["card"],
  reason: string,
) =>
  Effect.logInfo("open card taken back by an agent", { requestId, card, reason: cut(reason) }).pipe(
    Effect.as({ requestId, card }),
  );
