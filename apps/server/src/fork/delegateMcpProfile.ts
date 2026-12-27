/**
 * Fork: `delegate_task` `narrowMcpProfile` at seat 2. `check` refuses, before the slot gate, a
 * pick that names no profile or keeps more than the sub-agent gets without it. `claim`, last before
 * the dispatch, binds the call's pick to the child's id: first call wins, a record no child got is
 * removed. Accepted retries keep the first pick and refuse a different one.
 */
import { type CommandId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import type * as Scope from "effect/Scope";
import * as SqlClient from "effect/sql/SqlClient";

import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import { serviceOnSql } from "./storeOnSql.ts";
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
interface StarterPickHold {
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
const acceptedRetryRefusal = (first: string, pick: string, what: string) =>
  failure(
    "invalid_request",
    `This call retries a delegate_task already accepted (the same clientRequestId), whose ${what} started with ${named(first)}, so it cannot be given ${named(pick)}: a running sub-agent's MCP profile does not change. Retry with ${named(first)}, or use a new clientRequestId for a new sub-agent.`,
  );

/**
 * Binds `pick` (`""`: none) to the child `key` under the store's lock. A call in flight on the same
 * key must name the same pick, or none once the child is made. A made child (`accepted`) keeps its record; a record no child got is
 * replaced (or dropped for no pick). `accepted` failing to read refuses: it never means "not made".
 */
const bindStarterPick = Effect.fnUntraced(function* (
  store: StarterPickStore,
  input: {
    readonly key: string;
    readonly pick: string;
    readonly accepted: Effect.Effect<boolean, string>;
    readonly entry: Omit<StarterPickRecord, "profile">;
  },
) {
  const { key, pick } = input;
  return yield* store.locked(
    Effect.gen(function* () {
      const inFlight = store.claims.get(key);
      if (inFlight !== undefined) {
        // A made child (still being prepared) is a retry's: no pick keeps its first one (or it had
        // none), as after.
        if (inFlight.started && pick === "") return undefined;
        if (inFlight.pick !== pick) {
          return yield* failure(
            "invalid_request",
            inFlight.started
              ? `This sub-agent was just made with ${named(inFlight.pick)} and is still being prepared (its workspace), so this call, with ${named(pick)}, was refused: a running sub-agent's MCP profile does not change. Retry with the same clientRequestId and ${named(inFlight.pick)} or none (which keeps it), or use a new clientRequestId for a new sub-agent.`
              : `Another delegate_task call with the same clientRequestId is starting this sub-agent now with ${named(inFlight.pick)}, so this one, with ${named(pick)}, was refused. Retry with ${named(inFlight.pick)}, or use a new clientRequestId for a new sub-agent.`,
          );
        }
        inFlight.count += 1;
        return inFlight;
      }
      const loaded = yield* store.read;
      if (!loaded.ok) {
        // A call with no pick changes nothing here; the child's turns are refused while the
        // record cannot be read anyway.
        if (pick === "") return undefined;
        return yield* failure("invalid_request", unreadableStarterPicks(store.where, loaded.issue));
      }
      const has = loaded.picks.has(key);
      // Only a call that would change the record needs to know whether the child was made.
      if (pick === "" && !has) {
        const claim = { pick, count: 1, wrote: false, started: false };
        store.claims.set(key, claim);
        return claim;
      }
      const accepted = yield* input.accepted.pipe(
        Effect.mapError((issue) =>
          failure(
            "invalid_request",
            `Whether this sub-agent was already made cannot be read (${issue}), so its MCP profile is not changed and nothing was started: retry.`,
          ),
        ),
      );
      const first = loaded.picks.get(key)?.profile ?? "";
      if (accepted) {
        // No pick on a retry keeps the first one; a different one is refused.
        if (pick === "" || first === pick) return undefined;
        return yield* acceptedRetryRefusal(first, pick, "sub-agent");
      }
      const wrote = pick !== "";
      const picks = new Map(loaded.picks);
      if (wrote) picks.set(key, { ...input.entry, profile: pick });
      else picks.delete(key);
      yield* store
        .write(picks)
        .pipe(
          Effect.mapError((issue) =>
            failure(
              "invalid_request",
              `The sub-agent's MCP profile could not be recorded (${store.where}: ${issue}), so nothing was started: retry, ${OMIT}.`,
            ),
          ),
        );
      const claim = { pick, count: 1, wrote, started: false };
      store.claims.set(key, claim);
      return claim;
    }),
  );
});

/**
 * Drops one share of a claim. The last one removes a record it wrote only when it is known that no
 * child was made: a failed read keeps it (a record left over only narrows).
 */
const releaseStarterPick = (
  store: StarterPickStore,
  key: string,
  accepted: Effect.Effect<boolean, string>,
) =>
  store.locked(
    Effect.gen(function* () {
      const claim = store.claims.get(key);
      if (claim === undefined) return;
      claim.count -= 1;
      if (claim.count > 0) return;
      store.claims.delete(key);
      if (!claim.wrote || claim.started) return;
      if (yield* accepted.pipe(Effect.orElseSucceed(() => true))) return;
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
 * A task for another machine, per clientRequestId (`key`): the first pick sent stands (`""` for
 * none). A later call naming another is refused; one naming none carries the first. Recorded under
 * the lock after the checks there, last before the launch, so a refused call leaves nothing.
 */
export const remoteStarterPick = {
  /** The pick to send: the call's, or the recorded one when it names none; refused if different. */
  resolve: Effect.fnUntraced(function* (store: StarterPickStore, key: string, pick: string) {
    const loaded = yield* store.read;
    if (!loaded.ok) {
      if (pick === "") return pick;
      return yield* failure("invalid_request", unreadableStarterPicks(store.where, loaded.issue));
    }
    const first = loaded.picks.get(key)?.profile;
    if (first === undefined || first === pick) return pick;
    if (pick === "") return first;
    return yield* acceptedRetryRefusal(first, pick, "task on another machine");
  }),
  /** Records the pick sent, unless one is: two calls at once that differ, the second is refused. */
  record: (
    store: StarterPickStore,
    key: string,
    pick: string,
    entry: Omit<StarterPickRecord, "profile">,
  ) =>
    store.locked(
      Effect.gen(function* () {
        const loaded = yield* store.read;
        if (!loaded.ok) {
          if (pick === "") return;
          return yield* failure(
            "invalid_request",
            unreadableStarterPicks(store.where, loaded.issue),
          );
        }
        const first = loaded.picks.get(key)?.profile;
        if (first === pick) return;
        if (first !== undefined)
          return yield* acceptedRetryRefusal(first, pick, "task on another machine");
        const picks = new Map(loaded.picks);
        picks.set(key, { ...entry, profile: pick });
        yield* store
          .write(picks)
          .pipe(
            Effect.mapError((issue) =>
              failure(
                "invalid_request",
                `The task's MCP profile could not be recorded (${store.where}: ${issue}), so it was not sent: retry, or omit narrowMcpProfile.`,
              ),
            ),
          );
      }),
    ),
};

/**
 * The seat-2 check and claim. A child counts as made when the thread store has it or the command
 * has a receipt; either read failing is an error, never "not made". `findThread` and `receipts`
 * replace the stores (tests).
 */
export const makeDelegateMcpProfile = Effect.fnUntraced(function* (
  options: {
    readonly findThread?: FindThread;
    readonly receipts?: (commandId: CommandId) => Effect.Effect<boolean, string>;
  } = {},
) {
  const {
    check: checkPick,
    findThread,
    threadExists,
  } = yield* makeStarterPickCheck(options.findThread);
  const store = yield* makeStarterPickStore;
  const sql = yield* Effect.serviceOption(SqlClient.SqlClient);
  const receiptStore = Option.isSome(sql)
    ? yield* serviceOnSql(
        CommandReceiptStore.CommandReceiptStoreV2,
        CommandReceiptStore.layer,
        sql.value,
      )
    : undefined;
  const hasReceipt =
    options.receipts ??
    ((commandId: CommandId): Effect.Effect<boolean, string> =>
      receiptStore === undefined
        ? Effect.fail("this T3 server has no receipt store to read it from")
        : receiptStore.getByCommandId(commandId).pipe(
            Effect.map(Option.isSome),
            Effect.mapError((error) => `its receipt cannot be read (${error.message})`),
          ));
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
    const accepted: Effect.Effect<boolean, string> = threadExists(key).pipe(
      Effect.flatMap((made) => (made ? Effect.succeed(true) : hasReceipt(request.commandId))),
    );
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
        }),
        (held) => (held === undefined ? Effect.void : drop),
      ).pipe(
        Effect.map((held) =>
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
