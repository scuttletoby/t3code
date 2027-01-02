/**
 * Fork (issue 3169): after a usage reset, threads resume a few at a time per account, not all at
 * once. A resume goes while fewer than `limitResumesPerAccount` agents are live on the account,
 * whoever started them, or after `STARVED_AFTER_MS` with none gone. Nothing is stored: a waiting thread stays failed and armed, and its order
 * comes from its own records, so a restart finds both again. Docs: settings/server.limitResumesPerAccount.md.
 */
import {
  isDelegatedAppThread,
  type OrchestrationV2ThreadShell,
  type ProviderInstanceId,
  type ServerProvider,
  type ThreadId,
} from "@t3tools/contracts";
import { runningAgents } from "@t3tools/shared/agentSlots";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import type * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as ActiveRunShells from "../slots/ActiveRunShells.ts";
import { sameAccount } from "../usage/UsagePacingGate.ts";
import * as ThreadQueueGate from "./threadQueueGate.ts";

type Candidate = Pick<
  ProjectionStore.ProjectionLimitRecoveryCandidate,
  "id" | "latestRunCompletedAt" | "latestRunRequestedAt" | "updatedAt"
>;

/** One read of the live agents serves a sweep's asks; the resumes sent since are added to it. */
const LIVE_FRESH_MS = 1_000;
/** A resume counts from its go until its run shows, this long at most (a run that ended at once). */
const SENT_COUNTS_MS = 10_000;
/**
 * At the limit, one waiting start still goes once none has gone on the account for this long: agents
 * that never wait for a turn can keep an account at the limit for ever.
 */
const STARVED_AFTER_MS = 2 * 60_000;

const stoppedMs = (one: Candidate) =>
  DateTime.toEpochMillis(one.latestRunCompletedAt ?? one.latestRunRequestedAt ?? one.updatedAt);

/** Threads a person or an agent opened first, then delegated children; each the first stopped first. */
const resumeOrder = <T extends Candidate>(
  candidates: ReadonlyArray<T>,
  delegated: ReadonlySet<ThreadId>,
): ReadonlyArray<T> =>
  candidates.toSorted(
    (a, b) =>
      Number(delegated.has(a.id)) - Number(delegated.has(b.id)) ||
      stoppedMs(a) - stoppedMs(b) ||
      (a.id < b.id ? -1 : 1),
  );

/** The instances that share `instanceId`'s login, itself too: they share one set of limits. */
function accountInstances(
  instanceId: ProviderInstanceId,
  providers: ReadonlyArray<ServerProvider>,
): ReadonlySet<string> {
  const own = providers.find((provider) => provider.instanceId === instanceId);
  return new Set<string>([
    instanceId,
    ...(own === undefined
      ? []
      : providers.filter((one) => sameAccount(own, one)).map((one) => one.instanceId)),
  ]);
}

export type ResumeTurn =
  | { readonly type: "go" }
  | { readonly type: "wait"; readonly live: number; readonly max: number };

export class LimitResumeTurn extends Context.Service<
  LimitResumeTurn,
  {
    /** `candidates` in the order they resume. A thread whose records cannot be read goes last. */
    readonly order: <T extends Candidate>(
      candidates: ReadonlyArray<T>,
    ) => Effect.Effect<ReadonlyArray<T>>;
    /**
     * A go counts the thread as live on the account at once; `giveBack` it when nothing was sent.
     * A start whose thread is not made yet names itself (its place in the slot line).
     */
    readonly take: (
      threadId: string,
      instanceId: ProviderInstanceId,
    ) => Effect.Effect<
      ResumeTurn,
      | Effect.Error<ActiveRunShells.ActiveRunShells["Service"]["read"]>
      | Effect.Error<ServerSettings.ServerSettingsService["Service"]["getSettings"]>
    >;
    readonly giveBack: (threadId: string) => Effect.Effect<void>;
  }
>()("t3/fork/limitResumeTurn") {}

const make = Effect.gen(function* () {
  const threads = yield* ThreadManagement.ThreadManagementService;
  const settings = yield* ServerSettings.ServerSettingsService;
  const registry = yield* ProviderRegistry;
  const shells = yield* ActiveRunShells.ActiveRunShells;
  const queues = yield* Effect.serviceOption(ThreadQueueGate.ThreadQueueGate);
  /** Where a thread comes from never changes: each waiting thread is read once. */
  const delegatedById = new Map<ThreadId, boolean>();
  const sent = new Map<string, { readonly instanceId: string; readonly atMs: number }>();
  /** When a start was first refused, by instance: from then on the wait for a go is measured. */
  const refusedSince = new Map<string, number>();
  let read: { readonly atMs: number; readonly live: ReadonlyMap<string, string> } | undefined;

  const isDelegated = Effect.fn("LimitResumeTurn.isDelegated")(function* (threadId: ThreadId) {
    const known = delegatedById.get(threadId);
    if (known !== undefined) return known;
    const shell = yield* threads
      .getThreadShell(threadId)
      .pipe(Effect.orElseSucceed((): OrchestrationV2ThreadShell | null => null));
    if (shell === null) return true;
    const delegated = isDelegatedAppThread(shell);
    delegatedById.set(threadId, delegated);
    return delegated;
  });

  return LimitResumeTurn.of({
    order: Effect.fn("LimitResumeTurn.order")(function* (candidates) {
      const listed = new Set(candidates.map((one) => one.id));
      for (const id of delegatedById.keys()) if (!listed.has(id)) delegatedById.delete(id);
      if (candidates.length < 2) return candidates;
      const delegated = new Set<ThreadId>();
      for (const one of candidates) if (yield* isDelegated(one.id)) delegated.add(one.id);
      return resumeOrder(candidates, delegated);
    }),
    take: Effect.fn("LimitResumeTurn.take")(function* (threadId, instanceId) {
      const max = (yield* settings.getSettings).limitResumesPerAccount;
      const providers = yield* registry.getProviders;
      // A typed message that waited for the same usage starts first (usageHold.ts).
      if (
        Option.isSome(queues) &&
        (yield* queues.value.typedFirst(accountInstances(instanceId, providers)))
      )
        return { type: "wait", live: 0, max } as const;
      if (max === 0) return { type: "go" } as const;
      const nowMs = yield* Clock.currentTimeMillis;
      if (read === undefined || nowMs - read.atMs >= LIVE_FRESH_MS || nowMs < read.atMs) {
        const snapshot = yield* shells.read;
        read = {
          atMs: nowMs,
          live: new Map(
            runningAgents([...snapshot.threads, ...snapshot.archivedThreads], null).map((agent) => [
              agent.threadId,
              agent.instanceId,
            ]),
          ),
        };
      }
      const live = new Map(read.live);
      const account = accountInstances(instanceId, providers);
      let goneLately = false;
      for (const [id, one] of sent) {
        const ageMs = nowMs - one.atMs;
        if (ageMs < 0 || ageMs >= STARVED_AFTER_MS) {
          sent.delete(id);
          continue;
        }
        if (ageMs < SENT_COUNTS_MS) live.set(id, one.instanceId);
        goneLately ||= account.has(one.instanceId);
      }
      live.delete(threadId);
      const used = live.values().reduce((n, id) => (account.has(id) ? n + 1 : n), 0);
      if (used >= max) {
        const since = Math.min(
          ...[...account].map((id) => refusedSince.get(id) ?? Number.POSITIVE_INFINITY),
        );
        // No start refused before, or a clock that went back: measured from now.
        if (!(since <= nowMs)) refusedSince.set(instanceId, nowMs);
        if (!(nowMs - since >= STARVED_AFTER_MS) || goneLately)
          return { type: "wait", live: used, max } as const;
      }
      sent.set(threadId, { instanceId, atMs: nowMs });
      return { type: "go" } as const;
    }),
    giveBack: Effect.fn("LimitResumeTurn.giveBack")(function* (threadId) {
      yield* Effect.sync(() => sent.delete(threadId));
    }),
  });
});

/** One for the server, so every path that resumes stopped threads shares one count. */
export const layerOver = Layer.effect(LimitResumeTurn, make);
export const layer = layerOver.pipe(
  Layer.provide(ActiveRunShells.layer),
  Layer.provide(ThreadQueueGate.layer),
);
