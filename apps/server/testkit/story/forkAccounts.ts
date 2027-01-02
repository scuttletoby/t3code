/**
 * Fork (issue 3116): a story's accounts with usage readings, and the services that hold typed
 * messages and resume stopped threads over them, on a scheduler the story ticks.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { assert } from "@effect/vitest";
import {
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
  type ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as Scope from "effect/Scope";

import * as ThreadQueueGate from "../../src/fork/threadQueueGate.ts";
import * as UsageHold from "../../src/fork/usageHold.ts";
import * as Orchestrator from "../../src/orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../../src/orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../../src/orchestration-v2/ThreadManagementService.ts";
import * as UsageLimitRecoveryWorker from "../../src/orchestration-v2/UsageLimitRecoveryWorker.ts";
import * as ProviderRegistry from "../../src/provider/ProviderRegistry.ts";
import * as Scheduler from "../../src/scheduling/Scheduler.ts";
import * as ServerSettings from "../../src/serverSettings.ts";
import type { AttachContext } from "./Runner.ts";
import { act, advance, type Step } from "./Step.ts";

type Reading = "none" | "failed" | "room" | { readonly spentFor: Duration.Input | null };

export function forkAccounts(options: { readonly autoResume?: boolean } = {}) {
  let providers: ReadonlyArray<ServerProvider> = [];
  let sources: Array<Effect.Effect<void>> = [];
  let runtime: Context.Context<AttachContext> | undefined;
  let running: Scope.Closeable | undefined;
  const unreadable = new Set<ThreadId>();

  const layerScheduler = Layer.succeed(Scheduler.Scheduler, {
    register: Effect.fnUntraced(function* <E, R>(_name: string, work: Effect.Effect<void, E, R>) {
      const context = yield* Effect.context<R>();
      // As in the server's scheduler: a source that fails is logged and runs again at the next tick.
      sources.push(
        work.pipe(
          Effect.provideContext(context),
          Effect.catchCause((cause) => Effect.logWarning("Scheduler source failed", cause)),
        ),
      );
    }),
  });
  const layerThreads = Layer.effect(
    ThreadManagement.ThreadManagementService,
    Effect.map(Orchestrator.OrchestratorV2, ({ dispatch }) =>
      ThreadManagement.ThreadManagementService.of({ dispatch } as never),
    ),
  );
  const layerProviders = Layer.effect(
    ProviderRegistry.ProviderRegistry,
    Effect.map(ProviderRegistry.ProviderRegistry, (registry) =>
      ProviderRegistry.ProviderRegistry.of({
        ...registry,
        getProviders: Effect.sync(() => providers),
      }),
    ),
  ).pipe(Layer.provide(ProviderRegistry.layerEmpty));
  const layerRecords = Layer.effect(
    ProjectionStore.ProjectionStoreV2,
    Effect.map(ProjectionStore.ProjectionStoreV2, (store) =>
      ProjectionStore.ProjectionStoreV2.of({
        ...store,
        getThreadRecords: (threadId, fields, filter) =>
          unreadable.has(threadId)
            ? Effect.fail(
                new ProjectionStore.ProjectionStoreReadError({ threadId, cause: "unreadable" }),
              )
            : store.getThreadRecords(threadId, fields, filter),
      }),
    ),
  );
  const start = Effect.gen(function* () {
    if (running !== undefined) yield* Scope.close(running, Exit.void);
    sources = [];
    running = yield* Scope.make();
    yield* Layer.buildWithScope(
      Layer.mergeAll(
        UsageLimitRecoveryWorker.layer.pipe(Layer.provide(layerThreads)),
        UsageHold.layerOver.pipe(Layer.provide(layerRecords)),
      ).pipe(
        Layer.provide(
          Layer.mergeAll(
            layerScheduler,
            IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
            layerProviders,
            ServerSettings.layerTest({
              autoResumeLimitedThreads: options.autoResume ?? false,
              snoozeLimitedThreads: false,
            }),
          ),
        ),
        Layer.provide(Layer.succeedContext(runtime!)),
      ),
      running,
    ).pipe(Effect.orDie);
  });
  const tick = Effect.suspend(() => Effect.forEach(sources, (work) => work, { discard: true }));

  return {
    attach: (context: Context.Context<AttachContext>) =>
      Effect.suspend(() => {
        runtime = context;
        return start;
      }).pipe(
        Effect.andThen(
          Effect.addFinalizer(() =>
            running === undefined ? Effect.void : Scope.close(running, Exit.void),
          ),
        ),
      ),
    /** The account's newest usage reading. */
    reads: (instance: string, reading: Reading): Step =>
      act(
        `${instance} reads ${typeof reading === "string" ? reading : `spent for ${String(reading.spentFor)}`}`,
        Effect.gen(function* () {
          const now = yield* DateTime.now;
          const checkedAt = DateTime.formatIso(now);
          const windows =
            typeof reading === "string"
              ? [{ id: "five_hour", label: "5h", usedPercent: 10 }]
              : [
                  {
                    id: "five_hour",
                    label: "5h",
                    usedPercent: 100,
                    ...(reading.spentFor === null
                      ? {}
                      : {
                          resetsAt: DateTime.formatIso(DateTime.addDuration(now, reading.spentFor)),
                        }),
                  },
                ];
          const provider = {
            instanceId: ProviderInstanceId.make(instance),
            driver: ProviderDriverKind.make("codex"),
            displayName: instance,
            ...(reading === "none"
              ? {}
              : {
                  usageLimits:
                    reading === "failed"
                      ? { checkedAt, windows: [], unavailable: { reason: "probeFailed" } }
                      : { checkedAt, windows },
                }),
          } as unknown as ServerProvider;
          providers = [
            ...providers.filter((one) => one.instanceId !== provider.instanceId),
            provider,
          ];
        }),
      ),
    /** Whether the service that holds typed messages can read the thread's records. */
    canRead: (threadId: ThreadId, can: boolean): Step =>
      act(
        `records ${can ? "readable" : "unreadable"}`,
        Effect.sync(() => void (can ? unreadable.delete(threadId) : unreadable.add(threadId))),
      ),
    /** Whether automatic resumes on the account wait for a typed message now (limitResumeTurn.ts). */
    resumesWait: (instance: string, expected: boolean): Step =>
      act(
        `resumes on ${instance} ${expected ? "wait" : "may go"}`,
        Effect.suspend(() =>
          Context.get(runtime!, ThreadQueueGate.ThreadQueueGate).typedFirst(new Set([instance])),
        ).pipe(Effect.map((waits) => assert.equal(waits, expected))),
      ),
    /** The server's periodic work runs once. */
    tick: act("tick", tick),
    /** Time passes, then the periodic work runs; twice, as an arm and its resume take a tick each. */
    later: (by: Duration.Input): ReadonlyArray<Step> => [
      advance(by),
      act("tick", tick),
      act("tick", tick),
    ],
    /** The services start again with nothing in memory, as after a restart. */
    restart: act("services restart", start),
  };
}
