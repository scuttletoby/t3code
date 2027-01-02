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
  protectedReasonText,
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
import * as Semaphore from "effect/Semaphore";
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
  | { readonly state: "waiting"; readonly reason?: ProtectedReason | undefined }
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
  /** One at a time writes the list of names. */
  readonly naming: Semaphore.Semaphore;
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
    naming: yield* Semaphore.make(1),
  };
});

/** The next test comes early enough for one that fails to be repeated before the pass runs out. */
const NEXT_TEST: Duration.Input = "10 minutes";
const NEXT_TRY: Duration.Input = "1 minute";
/**
 * Each question to the system ends after this, answered or not. A test, its repair, the test after it
 * and the stop together still end before a pass from the round before runs out.
 */
const PATIENCE: Duration.Input = "1 minute";
/** A start that took longer than this needs a new test: the pass is for what is true now. */
const TEST_COUNTS_MS = 30_000;
const KNOWN = "free-time-entries";
const KNOWN_MOST = 8;
const NOT_FINISHED: ProtectedReason = { key: "test-not-finished" };

const Entries = Schema.fromJsonString(
  Schema.Array(Schema.Struct({ environmentId: EnvironmentId, key: Schema.String })),
);
const decodeEntries = Schema.decodeEffect(Entries);
const encodeEntries = Schema.encodeSync(Entries);
const encodeAsk = Schema.encodeSync(Schema.fromJsonString(Ask));
const decodeAnswer = Schema.decodeUnknownOption(Schema.fromJsonString(Answer));

/** The system's answer, or what came instead: a fault, or nothing in time. */
const answerOf = <A, R>(asked: Effect.Effect<A, never, R>) =>
  asked.pipe(
    Effect.timeoutOption(PATIENCE),
    Effect.map(
      Option.match({
        onNone: () => ({ fault: "no answer in time" as unknown }),
        onSome: (answer) => ({ answer }),
      }),
    ),
    Effect.catchCause((cause) => Effect.succeed({ fault: cause as unknown })),
  );

/** The same, where the fault goes into the log. */
const answerTo = <A, R>(what: string, asked: Effect.Effect<A, never, R>) =>
  Effect.tap(answerOf(asked), (got) =>
    "fault" in got
      ? Effect.logWarning("The system did not answer Work.", { what, fault: got.fault })
      : Effect.void,
  );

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

/**
 * The T3s known to be Free time, from Work's own folder. A missing list is empty; undefined is one
 * that cannot be read, and whose names must not be written over.
 */
const readKnown = Effect.gen(function* () {
  const stored = yield* (yield* ServerSecretStore.ServerSecretStore).get(KNOWN);
  if (Option.isNone(stored)) return [];
  return yield* decodeEntries(new TextDecoder().decode(stored.value));
}).pipe(Effect.orElseSucceed((): ReadonlyArray<FreeTimeEntry> | undefined => undefined));

/**
 * Work's statement to the person's devices. An account that was made again has a new T3; the old
 * one stays named, as it may still be in the person's list. Its agents can show a new one at any time,
 * so no name ever makes room for another. Written before it is told. Returns why `found` has no name:
 * then it gets no pass and no link.
 */
const remember = Effect.fn("FreeTimeKeeper.remember")(
  function* (
    control: FreeTimeControl,
    found?: FreeTimeEntry,
  ): Effect.fn.Return<
    ProtectedReason | undefined,
    ServerSecretStore.SecretStoreError,
    EnvironmentSigningKey | ServerSecretStore.ServerSecretStore
  > {
    const key = hostKeyThumbprint((yield* EnvironmentSigningKey).publicKey);
    if (key === null) return yield* Effect.die("Work cannot read its own key");
    const before = yield* SubscriptionRef.get(control.side);
    // What was told counts, whatever happened to the file since.
    const known = before?.side === "work" ? before.freeTime : yield* readKnown;
    if (known === undefined) return { key: "free-time-list-unreadable" };
    const isFound = (entry: FreeTimeEntry | undefined) =>
      entry?.environmentId === found?.environmentId && entry?.key === found?.key;
    if (found !== undefined && known.length >= KNOWN_MOST && !known.some(isFound)) {
      return { key: "free-time-list-full", blanks: { count: String(KNOWN_MOST) } };
    }
    const entries =
      found === undefined || isFound(known[0])
        ? known
        : [
            { environmentId: found.environmentId, key: found.key },
            ...known.filter((entry) => !isFound(entry)),
          ];
    if (entries !== known) {
      yield* (yield* ServerSecretStore.ServerSecretStore).set(
        KNOWN,
        new TextEncoder().encode(encodeEntries(entries)),
      );
    }
    if (before === undefined || entries !== known) {
      yield* SubscriptionRef.set(control.side, { side: "work", key, freeTime: entries });
    }
    return undefined;
  },
  (remembered, control) => control.naming.withPermit(remembered),
);

/** Without a pass for now. A reason is logged when it is a new one, not at each try. */
const wait = Effect.fn("FreeTimeKeeper.wait")(function* (
  control: FreeTimeControl,
  reason?: ProtectedReason,
) {
  const before = yield* Ref.getAndSet(
    control.state,
    reason === undefined ? { state: "waiting" } : { state: "waiting", reason },
  );
  if (reason === undefined || (before.state === "waiting" && before.reason?.key === reason.key)) {
    return;
  }
  yield* Effect.logWarning("Free time gets no pass.", { reason: protectedReasonText(reason) });
});

const isStopped = (got: object) =>
  "answer" in got &&
  typeof got.answer === "object" &&
  got.answer !== null &&
  "stopped" in got.answer;

const stop = Effect.fn("FreeTimeKeeper.stop")(function* (
  control: FreeTimeControl,
  reason: ProtectedReason,
) {
  const got = yield* answerOf(control.part.stop);
  const stopped = isStopped(got);
  yield* Ref.set(control.state, { state: stopped ? "stopped" : "stop-not-confirmed", reason });
  yield* Effect.logWarning(
    stopped ? "Free time was stopped." : "Free time could not be stopped. Restart the computer.",
    { reason: reason.key, ...(stopped ? {} : { got }) },
  );
});

/**
 * A test; when it is not good, one repair and the test again. A test without an answer is a bad one
 * too, with nothing to repair: nobody knows then whether the folders are closed.
 */
const testAndRepair = Effect.fn("FreeTimeKeeper.test")(function* (control: FreeTimeControl) {
  const test = Effect.map(answerTo("test", control.test), (got) =>
    "answer" in got ? got.answer : NOT_FINISHED,
  );
  const first = yield* test;
  if (first === undefined || first === NOT_FINISHED) return first;
  yield* answerTo("repair", control.part.repair);
  return yield* test;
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
    yield* wait(control);
    const started = yield* answerTo("start", part.start);
    if (!("answer" in started) || !started.answer) return NEXT_TRY;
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
  const unnamed = yield* remember(control, who);
  if (unnamed !== undefined) {
    yield* wait(control, unnamed);
    return NEXT_TRY;
  }
  const answer = yield* give(part, { do: "pass", question: who.question });
  const passed = answer !== undefined && "done" in answer && answer.done === "pass";
  if (!passed) {
    yield* wait(control);
    return NEXT_TRY;
  }
  yield* Ref.set(control.state, { state: "running" });
  return NEXT_TEST;
});

/** Asked when Work stops for any reason: Free time has nobody then who would test. */
const CLOSING: ProtectedReason = { key: "check-old", blanks: { time: "the end of Work" } };

/** As long as Work runs. Ends with Free time stopped. */
export const keep = Effect.fn("FreeTimeKeeper.keep")(
  function* (control: FreeTimeControl) {
    while (true) {
      // The names first, also of a Free time that will not run. Nothing new once they are told.
      yield* remember(control).pipe(Effect.ignoreCause({ log: "Warn" }));
      const next = yield* keepOnce(control).pipe(
        // The test was good; what failed after it, such as writing the list, only ends the pass.
        Effect.catchCause((cause) =>
          Effect.logWarning("Work could not keep Free time; its pass is not renewed.", {
            cause,
          }).pipe(Effect.andThen(wait(control)), Effect.as(NEXT_TRY)),
        ),
      );
      yield* control.part.changed.pipe(
        Effect.timeoutOption(next),
        // Nobody would say that a file arrived: test more often.
        Effect.catchCause((cause) =>
          Effect.logWarning("Work is not told of new files in the protected projects.", {
            cause,
          }).pipe(Effect.andThen(Effect.sleep(NEXT_TRY))),
        ),
      );
    }
  },
  // After the last round, so that no start comes behind it.
  (kept, control) => Effect.ensuring(kept, stop(control, CLOSING)),
);

/**
 * Work cannot use its record, or a setup was cut off: what an earlier Work started has nobody who
 * tests. It tries until the system saw it stopped.
 */
export const stopLeftOver = Effect.fn("FreeTimeKeeper.stopLeftOver")(function* (
  part: Pick<FreeTimePart, "stop">,
) {
  let told = false;
  while (true) {
    const got = yield* answerOf(part.stop);
    if (isStopped(got)) return;
    if (!told) {
      yield* Effect.logWarning(
        "Free time could not be stopped. Restart the computer. T3 goes on trying.",
        { got },
      );
    }
    told = true;
    yield* Effect.sleep(NEXT_TRY);
  }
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
  const unnamed = yield* remember(control, who);
  if (unnamed !== undefined) return { refused: protectedReasonText(unnamed) };
  const answer = yield* give(control.part, { do: "connect", question: who.question, address });
  if (answer === undefined) return undefined;
  if ("refused" in answer) return answer;
  return "done" in answer && answer.done === "connect" ? answer.request : undefined;
});
