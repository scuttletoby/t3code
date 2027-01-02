// oxlint-disable effecttsgo/node-builtin-import -- a random key and its check, before any service runs.
/**
 * Fork: Free time's T3 starts agents only for 15 minutes after Work's good test. It signs a question
 * with Free time's own time in it, so no clocks have to agree and an old pass fits nothing. This only
 * keeps an honest T3 from starting early: its agents own it, so the wall is the system's.
 */
import * as NodeCrypto from "node:crypto";

import { FREE_TIME_OF } from "@t3tools/contracts";
import { hostKeyThumbprint } from "@t3tools/shared/hostRequest";
import * as Clock from "effect/Clock";
import * as Config from "effect/Config";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as CliError from "effect/cli/CliError";

export const PASS_MINUTES = 15;
const PASS_MS = PASS_MINUTES * 60_000;
/** A clock is set right by a little all the time; more than this backwards and its time means nothing. */
const CLOCK_SLACK_MS = 5_000;

const PEM = /-----(?:BEGIN|END) PUBLIC KEY-----|\s/gu;

/** What the system part puts into `FREE_TIME_OF`. */
export const startValueOf = (publicKeyPem: string) =>
  publicKeyPem.replace(PEM, "").replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");

/** The key as its thumbprint and as text, or undefined when the value is none. */
export const workKeyOf = (value: string) => {
  const body = Buffer.from(value, "base64url");
  try {
    const key = NodeCrypto.createPublicKey({ key: body, format: "der", type: "spki" });
    if (key.asymmetricKeyType !== "ed25519") return undefined;
    const publicKey = key.export({ format: "pem", type: "spki" }).toString();
    const thumbprint = hostKeyThumbprint(publicKey);
    return thumbprint === null ? undefined : { publicKey, thumbprint };
  } catch {
    return undefined;
  }
};
export type WorkKey = NonNullable<ReturnType<typeof workKeyOf>>;

/** Set: this process is the T3 of Free time, or was started by one. */
export const freeTimeOf = Config.option(Config.String(FREE_TIME_OF)).pipe(
  Effect.map(Option.filter((value) => value !== "")),
  Effect.orElseSucceed(() => Option.none<string>()),
);

export const isFreeTime = Effect.map(freeTimeOf, Option.isSome);

/**
 * Nobody sits at Free time's account, and a sign-in page that answers to `localhost` answers to
 * whoever listens there. So its sign-ins are always by a code on the person's own device.
 */
export const signInByCode = <
  Input extends { readonly callbackMode?: "server" | "client" | undefined },
>(
  input: Input,
): Effect.Effect<Input> =>
  Effect.map(isFreeTime, (free) => (free ? { ...input, callbackMode: "client" } : input));

const NO_OWN_START =
  "This is Free time: Work starts it after a good test, so it has no background service of its own.";

export class FreeTimeHasNoServiceError extends Schema.TaggedError<FreeTimeHasNoServiceError>()(
  "FreeTimeHasNoServiceError",
  { message: Schema.String },
) {
  // The command prints the sentence, not a stack trace.
  override get [CliError.userMessage]() {
    return this.message;
  }
}

/** In front of everything that sets up a background service. */
export const refuseOwnStart = <E>(refusal: (message: string) => E) =>
  Effect.flatMap(isFreeTime, (free) => (free ? Effect.fail(refusal(NO_OWN_START)) : Effect.void));

/** In place of each offer of a command for root: the agents of Free time could have changed it. */
export class FreeTimeRootStepError extends Schema.TaggedError<FreeTimeRootStepError>()(
  "FreeTimeRootStepError",
  { needs: Schema.String },
) {
  override get message() {
    return `${this.needs} needs a step as administrator, and this is Free time, which never asks for one. Do it from your own T3 on this computer (Work).`;
  }
  override get [CliError.userMessage]() {
    return this.message;
  }
}
export const BROWSER_SETUP = new FreeTimeRootStepError({ needs: "T3's browser" });
export const TAILSCALE_OPERATOR = new FreeTimeRootStepError({ needs: "Tailscale Serve" });

export const refuseRootStep = (refusal: FreeTimeRootStepError) =>
  Effect.flatMap(isFreeTime, (free) => (free ? Effect.fail(refusal) : Effect.void));

/** The failure with the tag `offers` names such a command: in Free time `refusal` comes instead. */
export const noRootStep =
  (offers: string, refusal: FreeTimeRootStepError) =>
  <A, E extends { readonly _tag: string }, R>(self: Effect.Effect<A, E, R>) =>
    Effect.tapError(self, (error) =>
      error._tag === offers ? refuseRootStep(refusal) : Effect.void,
    );

const WAITING =
  "Free time starts nothing yet: Work on this computer first has to test that your protected projects are closed. If this stays, open Work and look there.";
const TOO_OLD = `Free time starts nothing now: Work has not repeated its test of your protected projects for ${PASS_MINUTES} minutes. If this stays, open Work and look there.`;

export interface FreeTimeDesk {
  readonly work: WorkKey;
  /** A question only this desk can have asked, with the time it was asked. */
  readonly question: Effect.Effect<string>;
  /** Whether this desk asked it less than 15 minutes ago. */
  readonly asked: (question: string) => Effect.Effect<boolean>;
  /** Work signed `question`. False: not asked here, or too long ago. */
  readonly pass: (question: string) => Effect.Effect<boolean>;
  /** Why nothing may start now, or undefined. */
  readonly refusal: Effect.Effect<string | undefined>;
}

interface Moment {
  /** Time that only goes forward, but may stand still while the computer sleeps. */
  readonly running: number;
  /** The computer's clock: goes on in sleep, but anybody may set it. */
  readonly clock: number;
}

const now = Effect.all({
  running: Effect.map(Clock.monotonicTimeNanos, (nanos) => Number(nanos / 1_000_000n)),
  clock: Clock.currentTimeMillis,
});

/** Both clocks have to agree that it was less than 15 minutes ago. */
const isFresh = (then: Moment, at: Moment) =>
  at.running - then.running < PASS_MS &&
  at.clock - then.clock < PASS_MS &&
  at.clock - then.clock > -CLOCK_SLACK_MS;

export const makeDesk = (work: WorkKey): FreeTimeDesk => {
  const secret = NodeCrypto.randomBytes(32);
  const seal = (text: string) =>
    NodeCrypto.createHmac("sha256", secret).update(text).digest("base64url");
  let passed: Moment | undefined;

  /** When this desk asked it, or undefined. */
  const askedAt = (question: string): Moment | undefined => {
    const [running = "", clock = "", sealed = ""] = question.split(".");
    const wanted = Buffer.from(seal(`${running}.${clock}`));
    const given = Buffer.from(sealed);
    return given.length === wanted.length && NodeCrypto.timingSafeEqual(given, wanted)
      ? { running: Number(running), clock: Number(clock) }
      : undefined;
  };
  const fresh = (question: string) =>
    Effect.map(now, (at) => {
      const then = askedAt(question);
      return then !== undefined && isFresh(then, at) ? then : undefined;
    });

  return {
    work,
    question: Effect.map(now, ({ running, clock }) => {
      const text = `${running}.${clock}`;
      return `${text}.${seal(text)}`;
    }),
    asked: (question) => Effect.map(fresh(question), (then) => then !== undefined),
    pass: (question) =>
      Effect.map(fresh(question), (then) => {
        if (then === undefined) return false;
        // Two answers can arrive the wrong way round: the later test counts.
        if (passed === undefined || then.running > passed.running) passed = then;
        return true;
      }),
    refusal: Effect.map(now, (at) =>
      passed === undefined ? WAITING : isFresh(passed, at) ? undefined : TOO_OLD,
    ),
  };
};
