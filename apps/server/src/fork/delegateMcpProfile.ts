/**
 * Fork: `delegate_task` `narrowMcpProfile` at seat 2. `check` refuses, before the slot gate, a
 * pick that names no profile or keeps more than the sub-agent gets without it. `claim`, last before
 * the dispatch, binds the call's pick to the child's id: first call wins, a record no child got is
 * removed. Accepted retries keep the first pick and refuse a different one.
 */
import { type CommandId, OrchestratorMcpFailure, type ThreadId } from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import type * as Scope from "effect/Scope";

import { type FindThread, type LineageThread, makeStarterPickCheck } from "./claudeMcpProfile.ts";
import {
  type StarterPickRecord,
  type StarterPickStore,
  makeStarterPickStore,
  unreadableStarterPicks,
} from "./starterMcpProfiles.ts";

export interface DelegateMcpProfileInput {
  /** A retry of a delegation that was accepted: its child runs already. */
  readonly isRetry: boolean;
  readonly callerThreadId: ThreadId;
  /** The call's command id (the child's id follows from it) and its input; absent: no pick. */
  readonly request?:
    | {
        readonly commandId: CommandId;
        readonly input: { readonly narrowMcpProfile?: string | undefined };
      }
    | undefined;
}

/** What a claim holds until the dispatch ends: `started` once the child is made. */
export interface StarterPickHold {
  readonly started: Effect.Effect<void>;
  /** Safe to run more than once; the call's scope runs it on every exit. */
  readonly release: Effect.Effect<void>;
}

const NO_HOLD: StarterPickHold = { started: Effect.void, release: Effect.void };

const failure = (code: OrchestratorMcpFailure["code"], message: string) =>
  new OrchestratorMcpFailure({ code, message });

const OMIT = "or omit narrowMcpProfile (the sub-agent then gets the profile it would get anyway)";

const named = (pick: string) =>
  pick === "" ? "no narrowMcpProfile" : `narrowMcpProfile "${pick}"`;

/** The refusal of an accepted retry whose pick differs from the first call's. */
export const acceptedRetryRefusal = (first: string, pick: string, what: string) =>
  failure(
    "invalid_request",
    `This call retries a delegate_task already accepted (the same clientRequestId), whose ${what} started with ${named(first)}, so it cannot be given ${named(pick)}: a running sub-agent's MCP profile does not change. Retry with ${named(first)}, or use a new clientRequestId for a new sub-agent.`,
  );

/**
 * Binds `pick` (`""`: none) to `key` under the store's lock, for a call not accepted yet: a call in
 * flight on the same key must name the same pick; a record left by a call that made nothing is
 * replaced (or dropped for no pick). `accepted`: the child or task was made; it keeps its record.
 */
export const bindStarterPick = Effect.fnUntraced(function* (
  store: StarterPickStore,
  input: {
    readonly key: string;
    readonly pick: string;
    readonly accepted: Effect.Effect<boolean>;
    readonly entry: Omit<StarterPickRecord, "profile">;
    readonly what: string;
    /** `false`: no claim is kept (a remote task, whose launch has no scope here to release it). */
    readonly hold?: boolean;
  },
) {
  const { key, pick } = input;
  return yield* store.locked(
    Effect.gen(function* () {
      const inFlight = store.claims.get(key);
      if (inFlight !== undefined) {
        if (inFlight.pick !== pick) {
          return yield* failure(
            "invalid_request",
            `Another delegate_task call with the same clientRequestId is starting this ${input.what} now with ${named(inFlight.pick)}, so this one, with ${named(pick)}, was refused. Retry with ${named(inFlight.pick)}, or use a new clientRequestId for a new sub-agent.`,
          );
        }
        inFlight.count += 1;
        return { claim: inFlight, accepted: false };
      }
      const accepted = yield* input.accepted;
      const loaded = yield* store.read;
      if (!loaded.ok) {
        // A call with no pick changes nothing here; the child's turns are refused while the
        // record cannot be read anyway.
        if (pick === "") return { claim: undefined, accepted };
        return yield* failure("invalid_request", unreadableStarterPicks(store.where, loaded.issue));
      }
      const first = loaded.picks.get(key)?.profile ?? "";
      if (accepted) {
        // No pick on a retry keeps the first one; a different one is refused.
        if (pick === "" || first === pick) return { claim: undefined, accepted };
        return yield* acceptedRetryRefusal(first, pick, input.what);
      }
      const wrote = pick !== "";
      if (wrote || loaded.picks.has(key)) {
        const picks = new Map(loaded.picks);
        if (wrote) picks.set(key, { ...input.entry, profile: pick });
        else picks.delete(key);
        yield* store
          .write(picks)
          .pipe(
            Effect.mapError((issue) =>
              failure(
                "invalid_request",
                `The ${input.what}'s MCP profile could not be recorded (${store.where}: ${issue}), so nothing was started: retry, ${OMIT}.`,
              ),
            ),
          );
      }
      if (input.hold === false) return { claim: undefined, accepted };
      const claim = { pick, count: 1, wrote, started: false };
      store.claims.set(key, claim);
      return { claim, accepted };
    }),
  );
});

/**
 * Drops one share of a claim. The last one removes a record it wrote when nothing was made
 * (`accepted` reads false): a refusal or a stop before the dispatch leaves no pick behind.
 */
export const releaseStarterPick = (
  store: StarterPickStore,
  key: string,
  accepted: Effect.Effect<boolean>,
) =>
  store.locked(
    Effect.gen(function* () {
      const claim = store.claims.get(key);
      if (claim === undefined) return;
      claim.count -= 1;
      if (claim.count > 0) return;
      store.claims.delete(key);
      if (!claim.wrote || claim.started || (yield* accepted)) return;
      const loaded = yield* store.read;
      if (!loaded.ok || loaded.picks.get(key)?.profile !== claim.pick) return;
      const picks = new Map(loaded.picks);
      picks.delete(key);
      yield* store.write(picks).pipe(
        Effect.tapError((issue) =>
          Effect.logWarning("MCP profiles: a pick for a sub-agent never made stays recorded", {
            key,
            issue,
          }),
        ),
        Effect.ignore,
      );
    }),
  );

/**
 * The seat-2 check and claim. `hasReceipt` says whether a command was accepted (the thread
 * service's); `findThread` replaces the thread store (tests).
 */
export const makeDelegateMcpProfile = Effect.fnUntraced(function* (options: {
  readonly hasReceipt: (commandId: CommandId) => Effect.Effect<boolean>;
  readonly findThread?: FindThread;
}) {
  const { check: checkPick, findThread } = yield* makeStarterPickCheck(options.findThread);
  const store = yield* makeStarterPickStore;
  const pickOf = (input: DelegateMcpProfileInput) =>
    input.request?.input.narrowMcpProfile?.trim() ?? "";

  /** The pick, checked before anything is held: refused unless within what the child gets. */
  const check = Effect.fn("DelegateMcpProfile.check")(function* (input: DelegateMcpProfileInput) {
    const request = input.request;
    const pick = pickOf(input);
    // A retry's pick is matched against the first call's in `claim`.
    if (request === undefined || pick === "" || input.isRetry) return;
    if (store === undefined) {
      return yield* failure(
        "invalid_request",
        `This T3 server has no state folder to record a sub-agent's MCP profile in, so narrowMcpProfile "${pick}" cannot be taken and nothing was started: ${OMIT}.`,
      );
    }
    const parent = findThread === undefined ? null : yield* findThread(input.callerThreadId);
    if (parent === null) {
      return yield* failure(
        "invalid_request",
        `This thread cannot be read from T3's store, so its sub-agent's MCP profile cannot be checked and nothing was started: retry, ${OMIT}.`,
      );
    }
    const childId = IdAllocator.derive.delegatedTaskThread({ commandId: request.commandId });
    const child: LineageThread = {
      id: childId,
      projectId: parent.projectId,
      lineage: {
        parentThreadId: parent.id,
        relationshipToParent: "subagent",
        rootThreadId: parent.lineage?.rootThreadId ?? parent.id,
      },
    };
    const checked = yield* checkPick(child, pick, true).pipe(
      Effect.mapError((refusal) =>
        failure(
          "invalid_request",
          `The sub-agent's MCP profile cannot be worked out, so narrowMcpProfile "${pick}" cannot be checked and nothing was started. ${refusal.reason}`,
        ),
      ),
    );
    const picked = checked.pick;
    if (picked.ok) return;
    return yield* picked.problem === "wider"
      ? failure(
          "capability_denied",
          `The sub-agent would get MCP profile "${checked.base.name}", and narrowMcpProfile "${pick}" keeps ${picked.parts} that one does not, so nothing was started: a pick may only take tools away. Pick a profile within "${checked.base.name}", ${OMIT}.`,
        )
      : failure(
          "invalid_request",
          `${picked.message} So narrowMcpProfile "${pick}" cannot be given to the sub-agent and nothing was started: name a profile from Settings, ${OMIT}.`,
        );
  });

  /**
   * Binds the call's pick to the child's id, last before the dispatch; released with the call's
   * scope. Every call takes part, with a pick or not, so two calls with one id agree.
   */
  const claim = (
    input: DelegateMcpProfileInput,
  ): Effect.Effect<StarterPickHold, OrchestratorMcpFailure, Scope.Scope> => {
    const request = input.request;
    if (request === undefined || store === undefined) return Effect.succeed(NO_HOLD);
    const key = IdAllocator.derive.delegatedTaskThread({ commandId: request.commandId });
    const accepted = options.hasReceipt(request.commandId).pipe(Effect.orElseSucceed(() => false));
    // Each call drops its share once, from `release` or from its scope, whichever runs first.
    let dropped = false;
    const drop = Effect.suspend(() => {
      if (dropped) return Effect.void;
      dropped = true;
      return releaseStarterPick(store, key, accepted);
    });
    return Effect.gen(function* () {
      const recordedAt = DateTime.formatIso(yield* DateTime.now);
      return yield* Effect.acquireRelease(
        bindStarterPick(store, {
          key,
          pick: pickOf(input),
          accepted: input.isRetry ? Effect.succeed(true) : accepted,
          entry: { parentThreadId: input.callerThreadId, recordedAt },
          what: "sub-agent",
        }),
        ({ claim: held }) => (held === undefined ? Effect.void : drop),
      ).pipe(
        Effect.map(({ claim: held }) =>
          held === undefined
            ? NO_HOLD
            : {
                started: Effect.sync(() => {
                  held.started = true;
                }),
                release: drop,
              },
        ),
      );
    });
  };

  return { check, claim, store };
});
