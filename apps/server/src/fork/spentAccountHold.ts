/**
 * Fork (issue 3118): an automatic start waits while its account reads out of usage, then takes its turn
 * with the resumes (limitResumeTurn.ts). Its asker keeps it, as for a full slot gate, so a restart
 * loses only the turns. Docs: settings/server.agentSlots.md.
 */
import type { ProviderInstanceId, ServerProvider, ThreadId } from "@t3tools/contracts";
import { exhaustedUsageWindow } from "@t3tools/shared/usageLimits";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import type * as SlotGate from "../slots/SlotGate.ts";
import * as LimitResumeTurn from "./limitResumeTurn.ts";

/** A wait is shown this long after its last ask, unless its place says longer (as the gate's line). */
const SHOWN = Duration.seconds(30);
/** A wait not asked for this long is over: its turn after the reset is forgotten. */
const FORGET = Duration.minutes(10);

/** Why a start waits for its account. `spent` is `null` once the usage is back: it waits its turn. */
export interface AccountWait {
  readonly type: "account";
  readonly instanceId: ProviderInstanceId;
  readonly name: string;
  readonly spent: { readonly label: string; readonly resetsAt: string } | null;
}

/** The spent window of the account that holds its work, with its later reset; null: room. */
export function spentUntil(
  provider: ServerProvider | undefined,
  model: string | null,
  nowMs: number,
): AccountWait["spent"] {
  const window = exhaustedUsageWindow(provider, nowMs, model);
  // A window with no reset clock is not evidence of when it opens: it holds nothing.
  if (window?.resetsAt == null || !(Date.parse(window.resetsAt) > nowMs)) return null;
  return { label: window.label, resetsAt: window.resetsAt };
}

/** Why, in one clause, for a history note, a log or an agent. */
export const accountWaitReason = ({ name, spent }: AccountWait) =>
  spent === null
    ? `the usage of ${name} is back and other threads on it go first`
    : `${name} is out of usage (${spent.label}) until ${spent.resetsAt}`;

interface Waiting {
  readonly threadId: ThreadId | null;
  readonly wait: AccountWait;
  readonly atMs: number;
  readonly shownMs: number;
}

export class SpentAccountHold extends Context.Service<
  SpentAccountHold,
  {
    /** `gate`, with every start that has a place in its line asked about its account first. */
    readonly over: (gate: SlotGate.SlotGate["Service"]) => SlotGate.SlotGate["Service"];
    /** What a message to this thread waits for now; `null`: nothing waits for its account. */
    readonly waitOf: (threadId: ThreadId) => Effect.Effect<AccountWait | null>;
  }
>()("t3/fork/spentAccountHold") {}

const make = Effect.gen(function* () {
  const threads = yield* ThreadManagement.ThreadManagementService;
  const registry = yield* ProviderRegistry;
  const turn = yield* LimitResumeTurn.LimitResumeTurn;
  /** Starts refused here and not yet let go, by their place's key. */
  const waiting = new Map<string, Waiting>();

  /** What the start waits for, or `null`. A start that waited out a reset has its turn taken. */
  const check = Effect.fn("SpentAccountHold.check")(function* (
    input: SlotGate.SlotAcquireInput,
    place: SlotGate.SlotPlace,
  ) {
    const nowMs = yield* Clock.currentTimeMillis;
    for (const [key, one] of waiting)
      if (nowMs - one.atMs > Duration.toMillis(FORGET)) waiting.delete(key);
    const instanceId = input.targetInstanceId;
    const provider = (yield* registry.getProviders).find((one) => one.instanceId === instanceId);
    const anySpent = exhaustedUsageWindow(provider, nowMs) !== undefined;
    if (!anySpent && !waiting.has(place.key)) return null;
    const threadId = input.intoThreadId ?? null;
    // A thread that cannot be read: its account's own windows decide, and it is asked again.
    const shell =
      threadId === null
        ? null
        : yield* threads.getThreadShell(threadId).pipe(Effect.orElseSucceed(() => null));
    // Into a thread that shows a run the message only queues: it starts nothing.
    if (shell !== null && shell.activeRunId !== null) return null;
    const model =
      input.model ??
      (shell?.modelSelection.instanceId === instanceId ? shell.modelSelection.model : null);
    const spent = spentUntil(provider, model, nowMs);
    if (spent === null) {
      if (!waiting.has(place.key)) return null;
      // Settings or live agents unreadable: only the turns are lost, and the slot gate still asks.
      const answer = yield* turn
        .take(threadId ?? place.key, instanceId)
        .pipe(Effect.orElseSucceed(() => ({ type: "go" }) as const));
      if (answer.type === "go") return null;
    }
    const wait: AccountWait = {
      type: "account",
      instanceId,
      name: provider?.displayName ?? instanceId,
      spent,
    };
    const shownMs = Math.max(
      Duration.toMillis(SHOWN),
      place.staleAfter === undefined ? 0 : Duration.toMillis(place.staleAfter),
    );
    waiting.set(place.key, { threadId, wait, atMs: nowMs, shownMs });
    return wait;
  });

  return SpentAccountHold.of({
    over: (gate) => ({
      ...gate,
      acquire: Effect.fn("SpentAccountHold.acquire")(function* (input) {
        const { place } = input;
        // No place: asked once, by a person or an agent that reads the answer. An outside sender
        // (`reserveMemory`) gets the gate's own answer, and a handoff has a rule of its own.
        if (place === undefined || place.reserveMemory === true || place.ownAccountRule === true)
          return yield* gate.acquire(input);
        const wait = yield* check(input, place);
        if (wait !== null) {
          // It may have waited for a slot before: no free slot is kept for it meanwhile.
          yield* gate.leave([place.key]);
          return {
            type: "refuse",
            message: `Not sent: ${accountWaitReason(wait)}.`,
            refusal: wait,
          };
        }
        const outcome = yield* gate.acquire(input);
        if (!waiting.has(place.key)) return outcome;
        if (outcome.type === "allow") waiting.delete(place.key);
        else yield* turn.giveBack(input.intoThreadId ?? place.key);
        return outcome;
      }),
      leave: Effect.fn("SpentAccountHold.leave")(function* (keys) {
        for (const key of keys) waiting.delete(key);
        yield* gate.leave(keys);
      }),
    }),
    waitOf: Effect.fn("SpentAccountHold.waitOf")(function* (threadId) {
      const nowMs = yield* Clock.currentTimeMillis;
      const shown = [...waiting.values()].filter(
        (one) => one.threadId === threadId && nowMs - one.atMs <= one.shownMs,
      );
      return shown.at(-1)?.wait ?? null;
    }),
  });
});

/** One for the server (layers memoize by reference): the gate's holds are the ones shown. */
export const layerOver = Layer.effect(SpentAccountHold, make);
export const layer = layerOver.pipe(Layer.provide(LimitResumeTurn.layer));
