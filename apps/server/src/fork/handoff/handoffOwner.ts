/**
 * Fork: one owner per thread. Upstream's idle compaction skips a thread whose handoff can run and
 * whose mode is `handoff`, or `off` with its context almost full, decided at the send, so a
 * compaction and a handoff never both act on it. Every other command passes through; `IdleCompactionService.ts` stays upstream's.
 */
import {
  handoffWhen,
  type HandoffSettings,
  type ModelSelection,
  type OrchestrationV2ServerCommand,
  type ProjectId,
  holdsThreadRole,
  type ProviderInstanceId,
  resolveHandoffSettings,
  resolveProjectProviderInstanceEnabled,
  type ServerSettings as ServerSettingsValue,
  type ThreadId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as Orchestrator from "../../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ServerSettings from "../../serverSettings.ts";
import { type LineageThread, makeThreadMcpProfiles } from "../claudeMcpProfile.ts";
import { mcpProfileDriverRefusal } from "../mcpProfile.ts";
import { onlyPicked } from "../protectedAccount.ts";
import { fullLineOf, newestTokenUsage } from "./handoffFacts.ts";

/**
 * A thread's handoff settings and mode: its project's override, else the server's; a thread that
 * holds a role (HO6) takes the settings' `roles` mode unless it has its own, and the assistant
 * hands off small by default (contracts handoff.ts). Pure: the service's
 * restart re-arm asks it before it reads a thread.
 */
export const threadHandoffSettings = (
  current: Pick<
    ServerSettingsValue,
    "assistant" | "handoff" | "projectSettingsOverrides" | "threadRoles"
  >,
  projectId: ProjectId,
  threadId: ThreadId,
): ReturnType<typeof resolveHandoffSettings> =>
  resolveHandoffSettings(
    current.handoff,
    Object.hasOwn(current.projectSettingsOverrides, projectId)
      ? current.projectSettingsOverrides[projectId]?.handoff
      : undefined,
    threadId,
    holdsThreadRole(current.threadRoles, { id: threadId, projectId }, current.assistant.enabled),
  );

/** Why a handoff cannot run: its provider instance is turned off for the project, or not there. */
export type HandoffBlocked = {
  readonly instanceId: ProviderInstanceId;
  readonly reason: "instance-off" | "instance-missing";
};

/** A thread's resolved MCP profile, or the resolver's refusal (claudeMcpProfile.ts). */
export type HandoffProfileFor = Effect.Success<typeof makeThreadMcpProfiles>;

/** The handoff setting's model, passed over: its provider cannot run the thread's MCP profile. */
export type HandoffModelSkipped = {
  readonly instanceId: ProviderInstanceId;
  readonly reason: string;
};

/**
 * Why the setting's model would put the thread where every turn is refused (mcpProfileTurnCheck.ts),
 * or null. Not passed over: the thread's own provider, an unregistered instance (blocked anyway) or
 * a profile that cannot be worked out (refused on every provider alike).
 */
const settingModelSkipped = Effect.fn("HandoffOwner.settingModelSkipped")(function* (
  thread: LineageThread & { readonly modelSelection: ModelSelection },
  setting: ModelSelection | undefined,
  profileFor: HandoffProfileFor,
) {
  if (setting === undefined || setting.instanceId === thread.modelSelection.instanceId) return null;
  const adapters = yield* ProviderAdapterRegistry.ProviderAdapterRegistryV2;
  const driverOf = (instanceId: ProviderInstanceId) =>
    adapters.get(instanceId).pipe(
      Effect.map((adapter) => adapter.driver),
      Effect.orElseSucceed(() => null),
    );
  const driver = yield* driverOf(setting.instanceId);
  if (driver === null || driver === (yield* driverOf(thread.modelSelection.instanceId))) {
    return null;
  }
  const resolved = yield* profileFor(thread).pipe(Effect.orElseSucceed(() => null));
  if (resolved === null) return null;
  const reason = mcpProfileDriverRefusal(resolved, driver, setting.instanceId);
  return reason === null
    ? null
    : ({ instanceId: setting.instanceId, reason } as HandoffModelSkipped);
});

/**
 * One source for the wrapper and the service: a thread's handoff settings and mode, and whether the
 * handoff can run (its instance on for the project and registered). A `modelSelection` whose provider
 * cannot run the thread's MCP profile is dropped (`modelSkipped`): the thread's own model is used.
 */
export const threadHandoff = Effect.fn("HandoffOwner.threadHandoff")(function* (
  current: Pick<
    ServerSettingsValue,
    "assistant" | "handoff" | "projectSettingsOverrides" | "providerInstances" | "threadRoles"
  >,
  thread: LineageThread & { readonly modelSelection: ModelSelection },
  profileFor: HandoffProfileFor,
) {
  const resolved = threadHandoffSettings(current, thread.projectId, thread.id);
  if (handoffWhen(resolved.mode) === "never")
    return { ...resolved, blocked: null, modelSkipped: null };
  const modelSkipped = yield* settingModelSkipped(
    thread,
    resolved.settings.modelSelection,
    profileFor,
  );
  const { modelSelection: _skipped, ...withoutModel } = resolved.settings;
  const settings: HandoffSettings = modelSkipped === null ? resolved.settings : withoutModel;
  const instanceId = (settings.modelSelection ?? thread.modelSelection).instanceId;
  return {
    ...resolved,
    settings,
    modelSkipped,
    blocked: yield* handoffInstanceBlocked(current, thread.projectId, instanceId),
  };
});

/**
 * Whether a handoff send to `instanceId` would be blocked: turned off for the project (upstream's
 * rule), or not registered (upstream's lookup, where a send to it fails). `threadHandoff` asks it for
 * the instance the setting names; the retry of a failed handoff run also asks it for the run's own.
 */
export const handoffInstanceBlocked = Effect.fn("HandoffOwner.handoffInstanceBlocked")(function* (
  current: Pick<ServerSettingsValue, "projectSettingsOverrides" | "providerInstances">,
  projectId: ProjectId,
  instanceId: ProviderInstanceId,
) {
  const enabled = yield* Effect.succeed(
    resolveProjectProviderInstanceEnabled(current, projectId, instanceId),
  ).pipe(
    // A protected project's work never moves to another account: it waits for the reset.
    onlyPicked(yield* ServerSettings.ServerSettingsService, { projectId, instanceId }),
  );
  if (!enabled) return { instanceId, reason: "instance-off" } as HandoffBlocked;
  const adapters = yield* ProviderAdapterRegistry.ProviderAdapterRegistryV2;
  // Any lookup failure means the send would fail the same way: count it as missing.
  const registered = yield* adapters.get(instanceId).pipe(
    Effect.as(true),
    Effect.orElseSucceed(() => false),
  );
  return registered ? null : ({ instanceId, reason: "instance-missing" } as HandoffBlocked);
});

const isIdleCompaction = (
  command: OrchestrationV2ServerCommand,
): command is Extract<OrchestrationV2ServerCommand, { readonly type: "message.dispatch" }> =>
  command.type === "message.dispatch" && command.idleCompaction !== undefined;

/**
 * Upstream's orchestrator, except that an idle compaction send to a thread `ownsThread` claims is
 * skipped (it reports nothing stored). Any other command is upstream's own call, unchanged.
 */
export const skipIdleCompactionOfOwnedThreads = (
  orchestrator: Orchestrator.OrchestratorV2["Service"],
  ownsThread: (threadId: ThreadId) => Effect.Effect<boolean>,
): Orchestrator.OrchestratorV2["Service"] => ({
  ...orchestrator,
  dispatch: (command) =>
    isIdleCompaction(command)
      ? ownsThread(command.threadId).pipe(
          Effect.flatMap((owned) =>
            owned
              ? Effect.logInfo("idle compaction skipped: handoff owns this thread", {
                  threadId: command.threadId,
                }).pipe(Effect.as({ sequence: 0, storedEvents: [] }))
              : orchestrator.dispatch(command),
          ),
        )
      : orchestrator.dispatch(command),
});

/**
 * Upstream's orchestrator, with idle compaction skipped on a thread that handoff owns (mode
 * `handoff`, and the handoff can run). Read at each send, so a setting or provider instance changed
 * while compaction waited counts. When the settings or the thread cannot be read, upstream decides
 * (compaction goes ahead), as it does when the handoff cannot run.
 */
export const make = Effect.gen(function* () {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const serverSettings = yield* ServerSettings.ServerSettingsService;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const adapters = yield* ProviderAdapterRegistry.ProviderAdapterRegistryV2;
  const profileFor = yield* makeThreadMcpProfiles;
  const handoffOwns = Effect.fn("HandoffOwner.handoffOwns")(
    function* (threadId: ThreadId) {
      const thread = yield* projections.findThread(threadId);
      if (thread === null) return false;
      const current = yield* serverSettings.getSettings;
      const handoff = yield* threadHandoff(current, thread, profileFor).pipe(
        Effect.provideService(ProviderAdapterRegistry.ProviderAdapterRegistryV2, adapters),
        Effect.provideService(ServerSettings.ServerSettingsService, serverSettings),
      );
      const when = handoffWhen(handoff.mode);
      if (when === "never") return false;
      if (when === "full") {
        // Idle below the full line, an ordinary thread is upstream's to compact.
        const active = thread.activeProviderThreadId;
        if (active === null) return false;
        const { providerTurns } = yield* projections.getThreadRecords(threadId, ["providerTurns"], {
          providerTurnThreadIds: [active],
          latestProviderTurnUsageOnly: true,
        });
        const line = fullLineOf(thread, newestTokenUsage(providerTurns, active));
        if (line === undefined || line.usedTokens < line.at) return false;
      }
      if (handoff.blocked !== null)
        yield* Effect.logWarning("handoff cannot run; idle compaction covers this thread", {
          threadId,
          ...handoff.blocked,
        });
      return handoff.blocked === null;
    },
    (effect, threadId) =>
      effect.pipe(
        Effect.catch((cause) =>
          Effect.logWarning("handoff owner unknown; idle compaction decides", {
            threadId,
            cause,
          }).pipe(Effect.as(false)),
        ),
      ),
  );
  return skipIdleCompactionOfOwnedThreads(orchestrator, handoffOwns);
});

/** `make` for the runtime's workers (`ForkLayers.handoffThreadsSkipIdleCompaction`). */
export const layer = Layer.effect(Orchestrator.OrchestratorV2, make).pipe(
  Layer.provide(ProjectionStore.layer),
  // Upstream's own lookup over the server's instance registry, as server.ts gives /mcp.
  Layer.provide(ProviderAdapterRegistry.layerFromProviderInstanceRegistry),
);
