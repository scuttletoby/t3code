/**
 * Fork: a Claude turn that ends on an overload (529) goes on by itself after a wait. The turn
 * stays open meanwhile, as a Codex turn does on a capacity failure, so messages queued behind it
 * keep their place and a delegated child stays running. The adapter calls `make` and `hold`, one
 * seam line each.
 */
import type {
  SDKAssistantMessage,
  SDKMessage,
  SDKResultMessage,
  SDKUserMessage,
} from "@anthropic-ai/claude-agent-sdk";
import type * as SecureRandom from "effect/crypto/SecureRandom";
import * as Cause from "effect/Cause";
import * as Effect from "effect/Effect";
import * as Random from "effect/Random";
import * as Ref from "effect/Ref";
import type * as Semaphore from "effect/Semaphore";

import type { ClaudeAgentSdkQuerySession } from "../orchestration-v2/Adapters/ClaudeAdapterV2.ts";
import { addClaudeLedgerUsage, type ClaudeLedgerUsage } from "../provider/ClaudeTurnTokenUsage.ts";

/**
 * The longest wait before each try; the real one is a random 50-100% of it, so threads that failed
 * together do not come back together. Claude Code already retried for minutes before each 529.
 * Each stays well under the adapter's ten-minute limit on a silent retry.
 */
const WAITS_MS = [30_000, 60_000, 120_000, 240_000, 300_000, 300_000];
/** How long to look again when Claude is already working at the end of a wait. */
const RECHECK = "30 seconds";
const CONTINUE_PROMPT = "Continue where you left off.";

/** The adapter's turn context, as far as this file uses it. */
interface TurnLike<TurnId> {
  readonly providerTurnId: TurnId;
  readonly retryBudgetFailure?: unknown;
  readonly assistant: { lastReply: unknown };
  readonly pendingSteers: ReadonlyMap<string, unknown>;
  readonly steerUuids: Set<string>;
  readonly steeredSegmentUsage: Array<SDKResultMessage["usage"]>;
  steeredLedgerUsage: ClaudeLedgerUsage | undefined;
}

/** The adapter's live query. */
interface LiveLike {
  readonly query: ClaudeAgentSdkQuerySession;
  readonly resumed: boolean;
  readonly receivedInit: boolean;
  readonly stopping: boolean;
  readonly promptEchoMode: string;
}

/** A turn's latest wait; a new one replaces it, which ends the older one's timer. */
interface Overload {
  readonly tries: number;
  /** Claude started a native turn since the last result, so that turn is the next try. */
  working: boolean;
  /** Pending steers that failed with a result which did not name them. */
  readonly failedSteers: Set<string>;
}

const isOverload = (message: SDKMessage): message is SDKResultMessage =>
  message.type === "result" &&
  message.subtype === "success" &&
  message.api_error_status === 529 &&
  message.local_command == null &&
  message.terminal_reason !== "aborted_tools" &&
  message.terminal_reason !== "aborted_streaming";

const startsWork = (message: SDKMessage) =>
  // Claude took a prompt. The SDK's types do not have this frame.
  ((message.type as string) === "command_lifecycle" &&
    Reflect.get(message, "state") === "started") ||
  (message.type === "system" && message.subtype === "init") ||
  ((message.type === "assistant" || message.type === "stream_event") &&
    message.parent_tool_use_id === null);

/** The reply Claude Code writes itself before an overload result. */
const isOverloadText = (message: SDKMessage): message is SDKAssistantMessage =>
  message.type === "assistant" &&
  message.parent_tool_use_id === null &&
  message.message.model === "<synthetic>" &&
  message.error === "overloaded";

/** `turns` is the adapter's own state; `segments` are its helpers for a part of a turn that ended. */
export const make = Effect.fn("ClaudeOverloadRetry.make")(function* <
  TurnId,
  C extends TurnLike<TurnId>,
  Live extends LiveLike,
>(
  turns: {
    readonly activeTurn: Ref.Ref<C | null>;
    readonly queryContext: Ref.Ref<Live | null>;
    readonly interruptedTurns: Ref.Ref<Set<TurnId>>;
    readonly random: SecureRandom.SecureRandom["Service"];
  },
  segments: {
    readonly absorbHeldResult: (context: C) => void;
    readonly cutOffStreamedText: (context: C) => Effect.Effect<void>;
    readonly resultLedgerUsage: WeakMap<SDKMessage, ClaudeLedgerUsage>;
  },
  /** The adapter holds it while it handles a frame, `hold` included. */
  sdkMessageLock: Semaphore.Semaphore,
) {
  const scope = yield* Effect.scope;
  const overloads = new WeakMap<C, Overload>();

  const continueAfter = Effect.fn("ClaudeOverloadRetry.continueAfter")(function* (
    context: C,
    live: Live,
    overload: Overload,
    delayMs: number,
  ) {
    const uuid = yield* turns.random.uuidV4();
    /** Whether the wait is over: the prompt is sent, or no longer wanted. */
    const trySend = Effect.gen(function* () {
      if (
        overloads.get(context) !== overload ||
        (yield* Ref.get(turns.activeTurn)) !== context ||
        (yield* Ref.get(turns.queryContext)) !== live ||
        live.stopping ||
        context.retryBudgetFailure !== undefined ||
        (yield* Ref.get(turns.interruptedTurns)).has(context.providerTurnId)
      ) {
        return true;
      }
      // Claude answers a steer in a native turn of its own. A steer it dropped, or that could not
      // be sent, is no longer pending.
      if (
        overload.working ||
        [...context.pendingSteers.keys()].some((steer) => !overload.failedSteers.has(steer))
      ) {
        return false;
      }
      // A result can echo only this prompt's uuid, as it can a steer's.
      context.steerUuids.add(uuid);
      yield* live.query.offer({
        type: "user",
        message: { role: "user", content: CONTINUE_PROMPT },
        parent_tool_use_id: null,
        priority: "next",
        uuid: uuid as NonNullable<SDKUserMessage["uuid"]>,
      });
      return true;
    });
    yield* Effect.sleep(delayMs);
    // Under the lock no frame is half handled: a result that ends the turn has ended it. Only the
    // check and the send hold it, and the send only queues the prompt; a Stop does not take it.
    while (!(yield* sdkMessageLock.withPermits(1)(trySend))) {
      yield* Effect.sleep(RECHECK);
    }
  });

  /**
   * Sees every frame on its way to the adapter's handler. An overload result that still has a try
   * left comes back as Claude Code's own retry notice, which shows the wait and fails a turn that
   * stays silent, and Claude Code's own text about it comes back empty; every other frame comes
   * back as it is.
   */
  const hold = Effect.fnUntraced(function* (input: {
    readonly query: ClaudeAgentSdkQuerySession;
    readonly message: SDKMessage;
  }) {
    const { message } = input;
    const context = yield* Ref.get(turns.activeTurn);
    const live = yield* Ref.get(turns.queryContext);
    if (context === null || live === null || live.query !== input.query) return message;
    const known = overloads.get(context);
    if (known !== undefined) {
      if (startsWork(message)) known.working = true;
      if (message.type === "result") known.working = false;
    }
    const tries = known?.tries ?? 0;
    const longest = WAITS_MS[tries];
    if (
      !(isOverload(message) || isOverloadText(message)) ||
      longest === undefined ||
      live.stopping ||
      // Without a session there is nothing to continue.
      !(live.resumed || live.receivedInit) ||
      context.retryBudgetFailure !== undefined ||
      (yield* Ref.get(turns.interruptedTurns)).has(context.providerTurnId)
    ) {
      return message;
    }
    // The retry notice says it, and the thread would get this text at every try.
    if (message.type === "assistant") {
      return { ...message, message: { ...message.message, content: [] } };
    }
    const delayMs = Math.round(longest * (0.5 + 0.5 * (yield* Random.next)));
    const overload: Overload = {
      tries: tries + 1,
      working: false,
      failedSteers: new Set(
        // A Claude Code that names the prompts it answers has already taken these off the list, so
        // one still on it is unread and gets its own turn. An older one never names them.
        live.promptEchoMode === "unknown" && (message.origin?.kind ?? "human") === "human"
          ? context.pendingSteers.keys()
          : known?.failedSteers,
      ),
    };
    overloads.set(context, overload);
    // The failed part ends here, as a part that a steer cut off does.
    segments.absorbHeldResult(context);
    yield* segments.cutOffStreamedText(context);
    context.assistant.lastReply = null;
    context.steeredSegmentUsage.push(message.usage);
    context.steeredLedgerUsage = addClaudeLedgerUsage(
      context.steeredLedgerUsage,
      segments.resultLedgerUsage.get(message),
    );
    yield* Effect.logWarning("orchestration-v2.claude-overload-wait", {
      providerTurnId: context.providerTurnId,
      attempt: overload.tries,
      delayMs,
    });
    yield* continueAfter(context, live, overload, delayMs).pipe(
      // A process that cannot take the prompt ends the turn by its exit or by its silence.
      Effect.catchCauseIf(
        (cause) => !Cause.hasInterruptsOnly(cause),
        (cause) => Effect.logWarning("orchestration-v2.claude-overload-continue-failed", { cause }),
      ),
      Effect.forkIn(scope),
    );
    return {
      type: "system",
      subtype: "api_retry",
      attempt: overload.tries,
      max_retries: WAITS_MS.length,
      retry_delay_ms: delayMs,
      error_status: 529,
      error: "overloaded",
      uuid: message.uuid,
      session_id: message.session_id,
    } satisfies SDKMessage;
  });

  return { hold };
});
