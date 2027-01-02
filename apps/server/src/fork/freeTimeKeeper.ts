/**
 * Fork: Work's side of Free time. Work tests the protected projects, and only then starts the T3 of
 * Free time, proves who answers and gives it a pass (fork/freeTimePass.ts). It repeats the test
 * before the pass runs out and when a file arrives, and stops Free time when a test is not good.
 * What the system does stands behind `FreeTimePart`; no system has one yet, so nothing runs here.
 */
import {
  EnvironmentId,
  type FreeTimeEntry,
  type ProtectedReason,
  type ProtectedSide,
} from "@t3tools/contracts";
import { hostKeyThumbprint } from "@t3tools/shared/hostRequest";
import * as Clock from "effect/Clock";
import * as SecureRandom from "effect/crypto/SecureRandom";
import type * as Signature from "effect/crypto/Signature";
import type * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Ref from "effect/Ref";
import * as Schedule from "effect/Schedule";
import * as Schema from "effect/Schema";
import * as SubscriptionRef from "effect/SubscriptionRef";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import { EnvironmentSigningKey } from "../cloud/environmentKeys.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import {
  Answer,
  Ask,
  type ConnectRequest,
  type Order,
  readWho,
  signOrder,
} from "./freeTimeTalk.ts";
import type { ProtectedPart } from "./protectedPart.ts";

/** What Work needs of the system part (fork/protectedPart.ts), on Windows, Mac and Linux alike. */
export interface FreeTimePart extends Pick<ProtectedPart, "repair" | "stop"> {
  /**
   * Lets the account run again and starts its one fixed command, with Work's public key in
   * `T3CODE_FREE_TIME_OF`. False: the system did not. Does nothing when it runs already.
   */
  readonly start: Effect.Effect<boolean>;
  /**
   * One question to the T3 of Free time and its answer. It may reach only a program of that
   * account: the system knows whose program listens, Work does not. Undefined: no answer.
   */
  readonly ask: (question: string) => Effect.Effect<string | undefined>;
  /** Ends when a file has arrived in a protected project since the last test. */
  readonly changed: Effect.Effect<void>;
}

export type FreeTimeState =
  /** No good test yet, or Free time does not answer yet. Without a pass it starts nothing. */
  | { readonly state: "waiting" }
  | { readonly state: "running" }
  /** The system saw that nothing of it runs. */
  | { readonly state: "stopped"; readonly reason: ProtectedReason }
  /** It should be stopped, and the system did not confirm it: "Restart the computer". */
  | { readonly state: "stop-not-confirmed"; readonly reason: ProtectedReason };

/** The record's own handle on its Free time. */
export interface FreeTimeControl {
  readonly part: FreeTimePart;
  /** One fresh test of every protected project. Undefined: all closed. */
  readonly test: Effect.Effect<ProtectedReason | undefined>;
  readonly state: Ref.Ref<FreeTimeState>;
  readonly side: SubscriptionRef.SubscriptionRef<ProtectedSide | undefined>;
}

export const makeControl = Effect.fn("FreeTimeKeeper.makeControl")(function* (
  part: FreeTimePart,
  test: FreeTimeControl["test"],
): Effect.fn.Return<FreeTimeControl> {
  return {
    part,
    test,
    state: yield* Ref.make<FreeTimeState>({ state: "waiting" }),
    side: yield* SubscriptionRef.make<ProtectedSide | undefined>(undefined),
  };
});

/** The next test comes early enough for one that fails to be repeated before the pass runs out. */
const NEXT_TEST: Duration.Input = "10 minutes";
const NEXT_TRY: Duration.Input = "1 minute";
/** A start that took longer than this needs a new test: the pass is for what is true now. */
const TEST_COUNTS_MS = 30_000;
const KNOWN = "free-time-entries";
const KNOWN_MOST = 8;

const Entries = Schema.fromJsonString(
  Schema.Array(Schema.Struct({ environmentId: EnvironmentId, key: Schema.String })),
);
const decodeEntries = Schema.decodeEffect(Entries);
const encodeEntries = Schema.encodeSync(Entries);
const encodeAsk = Schema.encodeSync(Schema.fromJsonString(Ask));
const decodeAnswer = Schema.decodeUnknownOption(Schema.fromJsonString(Answer));

const askFor = Effect.fn("FreeTimeKeeper.ask")(function* (
  part: FreeTimePart,
  ask: typeof Ask.Type,
  patience: Duration.Input = "10 seconds",
) {
  const answer = yield* part
    .ask(encodeAsk(ask))
    .pipe(Effect.timeoutOption(patience), Effect.map(Option.getOrUndefined));
  return Option.getOrUndefined(decodeAnswer(answer));
});

/** Who answers in the Free-time account now: it proves its key with a text made up for this once. */
const askWho = Effect.fn("FreeTimeKeeper.askWho")(function* (part: FreeTimePart) {
  const nonce = yield* (yield* SecureRandom.SecureRandom).uuidV4();
  const answer = yield* askFor(part, { ask: "who", nonce });
  if (answer === undefined || !("who" in answer)) return undefined;
  const who = yield* readWho(answer.who, nonce);
  // Its agents own it, and it could call itself Work.
  const own = yield* (yield* ServerEnvironment.ServerEnvironmentIdentity).getEnvironmentId;
  return who?.environmentId === own ? undefined : who;
});

/** Free time's answer to an order of Work, or undefined. */
const give = Effect.fn("FreeTimeKeeper.give")(function* (part: FreeTimePart, order: Order) {
  const signed = yield* signOrder(yield* EnvironmentSigningKey, order).pipe(Effect.option);
  return Option.isNone(signed)
    ? undefined
    : yield* askFor(
        part,
        { ask: "order", order: signed.value },
        // The first link downloads the tunnel's program.
        order.do === "connect" ? "3 minutes" : undefined,
      );
});

/** The T3s known to be Free time, from Work's own folder. One that is unreadable counts as empty. */
const readKnown = Effect.gen(function* () {
  const stored = yield* (yield* ServerSecretStore.ServerSecretStore).get(KNOWN);
  if (Option.isNone(stored)) return [];
  return yield* decodeEntries(new TextDecoder().decode(stored.value));
}).pipe(Effect.orElseSucceed((): ReadonlyArray<FreeTimeEntry> => []));

/**
 * Work's statement to the person's devices. An account that was made again has a new T3; the old
 * one stays named, as it may still be in the person's list. Written before it is told.
 */
const remember = Effect.fn("FreeTimeKeeper.remember")(function* (
  control: FreeTimeControl,
  found?: FreeTimeEntry,
) {
  const known = yield* readKnown;
  const entries =
    found === undefined ||
    (known[0]?.environmentId === found.environmentId && known[0].key === found.key)
      ? known
      : [
          { environmentId: found.environmentId, key: found.key },
          ...known.filter(({ environmentId }) => environmentId !== found.environmentId),
        ].slice(0, KNOWN_MOST);
  if (entries !== known) {
    yield* (yield* ServerSecretStore.ServerSecretStore).set(
      KNOWN,
      new TextEncoder().encode(encodeEntries(entries)),
    );
  }
  const key = hostKeyThumbprint((yield* EnvironmentSigningKey).publicKey);
  const before = yield* SubscriptionRef.get(control.side);
  if (key === null || (before !== undefined && entries === known)) return;
  yield* SubscriptionRef.set(control.side, { side: "work", key, freeTime: entries });
});

const stop = Effect.fn("FreeTimeKeeper.stop")(function* (
  control: FreeTimeControl,
  reason: ProtectedReason,
) {
  const answer = yield* control.part.stop;
  const stopped = "stopped" in answer;
  yield* Ref.set(control.state, { state: stopped ? "stopped" : "stop-not-confirmed", reason });
  yield* Effect.logWarning(
    stopped ? "Free time was stopped." : "Free time could not be stopped. Restart the computer.",
    { reason: reason.key, ...(stopped ? {} : { detail: answer.detail ?? answer.error }) },
  );
});

/** A test; when it is not good, one repair and the test again. */
const testAndRepair = Effect.fn("FreeTimeKeeper.test")(function* (control: FreeTimeControl) {
  if ((yield* control.test) === undefined) return undefined;
  yield* control.part.repair;
  return yield* control.test;
});

/** One round: test, start, pass. Returns when the next one is due. */
export const keepOnce = Effect.fn("FreeTimeKeeper.keepOnce")(function* (control: FreeTimeControl) {
  const { part } = control;
  const tested = yield* testAndRepair(control);
  const testedAt = yield* Clock.monotonicTimeNanos;
  if (tested !== undefined) {
    yield* stop(control, tested);
    return NEXT_TRY;
  }
  let who = yield* askWho(part);
  if (who === undefined) {
    yield* Ref.set(control.state, { state: "waiting" });
    if (!(yield* part.start)) return NEXT_TRY;
    // The account and its T3 need a while: wait for the answer, not for a clock.
    who = yield* askWho(part).pipe(
      Effect.repeat({
        schedule: Schedule.spaced("2 seconds"),
        times: 60,
        until: (answer) => answer !== undefined,
      }),
    );
    if (who === undefined) return NEXT_TRY;
    if (Number((yield* Clock.monotonicTimeNanos) - testedAt) / 1e6 > TEST_COUNTS_MS) {
      const again = yield* testAndRepair(control);
      if (again !== undefined) {
        yield* stop(control, again);
        return NEXT_TRY;
      }
    }
  }
  yield* remember(control, who);
  const answer = yield* give(part, { do: "pass", question: who.question });
  const passed = answer !== undefined && "done" in answer && answer.done === "pass";
  yield* Ref.set(control.state, { state: passed ? "running" : "waiting" });
  return passed ? NEXT_TEST : NEXT_TRY;
});

/** Asked when Work stops for any reason: Free time has nobody then who would test. */
const CLOSING: ProtectedReason = { key: "check-old", blanks: { time: "the end of Work" } };

/** As long as Work runs. Ends with Free time stopped. */
export const keep = Effect.fn("FreeTimeKeeper.keep")(function* (control: FreeTimeControl) {
  yield* Effect.addFinalizer(() =>
    stop(control, CLOSING).pipe(Effect.timeoutOption("60 seconds"), Effect.asVoid),
  );
  yield* remember(control).pipe(Effect.ignoreCause({ log: "Warn" }));
  while (true) {
    const next = yield* keepOnce(control).pipe(
      // A fault in here is no good test.
      Effect.catchCause((cause) =>
        Effect.logWarning("Work could not keep Free time; its pass is not renewed.", {
          cause,
        }).pipe(Effect.as(NEXT_TRY)),
      ),
    );
    yield* control.part.changed.pipe(Effect.timeoutOption(next));
  }
});

/** Work cannot use its record: what an earlier Work started has nobody who tests. */
export const stopLeftOver = Effect.fn("FreeTimeKeeper.stopLeftOver")(function* (
  part: Pick<FreeTimePart, "stop">,
) {
  const stopped = yield* part.stop.pipe(
    Effect.map((answer) => "stopped" in answer),
    Effect.repeat({
      schedule: Schedule.spaced(NEXT_TRY),
      times: 5,
      until: (done) => done,
    }),
  );
  if (!stopped) yield* Effect.logWarning("Free time could not be stopped. Restart the computer.");
});

/**
 * Lets Free time ask to be an entry of its own on the person's devices, as `t3 connect --for` does.
 * The person approves it there and compares the code. Undefined: Free time did not answer.
 */
export const connectFreeTime = Effect.fn("FreeTimeKeeper.connect")(function* (
  control: FreeTimeControl,
  address: string,
): Effect.fn.Return<
  ConnectRequest | { readonly refused: string } | undefined,
  ServerSecretStore.SecretStoreError,
  | EnvironmentSigningKey
  | SecureRandom.SecureRandom
  | ServerEnvironment.ServerEnvironmentIdentity
  | ServerSecretStore.ServerSecretStore
  | Signature.Signature
> {
  const who = yield* askWho(control.part);
  if (who === undefined) return undefined;
  // Named as Free time first: it must not show up on a device without its word.
  yield* remember(control, who);
  const answer = yield* give(control.part, { do: "connect", question: who.question, address });
  if (answer === undefined) return undefined;
  if ("refused" in answer) return answer;
  return "done" in answer && answer.done === "connect" ? answer.request : undefined;
});
