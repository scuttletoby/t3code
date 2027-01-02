/**
 * Fork: a provider session gets nothing of a thread whose project picked another account, asked at
 * each call, as a login can change while its session is open. With no protected project recorded
 * the layer hands on upstream's registry itself.
 */
import { AcpRegistryOperationError, type ProjectId, type ThreadId } from "@t3tools/contracts";
import type { ProviderInstance } from "@t3tools/provider-core/server/driver";
import { ProviderDriverError } from "@t3tools/provider-core/server/errors";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as SqlClient from "effect/sql/SqlClient";

import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import { withOverrides } from "./mcpProfileTurnCheck.ts";
import { accountRefusal, ProtectedAccountError, recordIn } from "./protectedAccount.ts";
import type { ProtectedRecord } from "./protectedRecord.ts";
import { projectionStoreOn } from "./storeOnSql.ts";

type Runtime = ProviderAdapter.ProviderAdapterSessionRuntime;

/**
 * Every member of a provider session, and whether the call can carry a project's text (or load a
 * conversation with it) into the provider. Complete by its type: a new member does not compile
 * until it is judged here. `false` for a call that only reads, stops or frees something, or that
 * belongs to a turn whose start was checked (an answer to its question).
 */
export const CARRIES_TEXT: Readonly<Record<keyof Runtime, boolean>> = {
  ensureThread: true,
  resumeThread: true,
  injectHistory: true,
  startTurn: true,
  resumeTurn: true,
  steerTurn: true,
  compactThread: true,
  prepareCompaction: true,
  applyPreparedCompaction: true,
  applyThreadTitle: true,
  forkThread: true,
  uploadFeedback: true,
  instanceId: false,
  driver: false,
  providerSessionId: false,
  providerSession: false,
  canResumeAfterRestart: false,
  idleTimeoutMs: false,
  isUsageLoginCurrent: false,
  events: false,
  onTurnItemDelivered: false,
  subscribeEvents: false,
  hasPendingBackgroundWork: false,
  hasPendingBackgroundWorkForThread: false,
  backgroundTasksEndWithProcess: false,
  getModelContextWindow: false,
  canReuseContextUsage: false,
  nativeTurnKept: false,
  normalizeThreadLoadModelSelection: false,
  endRestartLoad: false,
  retryRestartLoad: false,
  compactionRequiresUnpinnedHead: false,
  compactionThreshold: false,
  discardPreparedCompaction: false,
  prefersMessageReferences: false,
  supportsRestartSteerReceipts: false,
  reportsSteerAcceptance: false,
  applyModelSelection: false,
  stopTask: false,
  awaitBackgroundTasks: false,
  holdsTurnForBackgroundWait: false,
  interruptTurn: false,
  stopSubagent: false,
  unloadThread: false,
  isThreadArchived: false,
  respondToRuntimeRequest: false,
  readThreadSnapshot: false,
  mcpApps: false,
  mcpSignIn: false,
  rollbackThread: false,
};

/**
 * Every member of a provider instance, and how it can start the provider for a project: `project`
 * members name the thread's project, `folder` members are called with a folder, and `machine` ones
 * are about the account, whose start was checked (`blockedInstance`). Complete by its type, like the
 * list above.
 */
export const STARTS: Readonly<
  Record<keyof ProviderInstance, "project" | "folder" | "machine" | "nothing">
> = {
  orchestrationAdapter: "project",
  // `TextGeneration.generate` checks the project before it takes this.
  textGeneration: "project",
  snapshotForCwd: "folder",
  acpSessionManagement: "folder",
  snapshot: "machine",
  refreshModels: "machine",
  consumeResetCredit: "machine",
  auth: "machine",
  beforeUpdate: "machine",
  afterUpdate: "machine",
  instanceId: "nothing",
  driverKind: "nothing",
  continuationIdentity: "nothing",
  displayName: "nothing",
  accentColor: "nothing",
  enabled: "nothing",
  listsWorkspaceModels: "nothing",
  // Reads configuration and never starts the provider.
  runtimeModeLimitsForCwd: "nothing",
  workspaceRescans: "nothing",
  invalidateCaches: "nothing",
  investigatesCheckout: "nothing",
  usageLimitKey: "nothing",
};
const TEXT_CALLS = (Object.keys(CARRIES_TEXT) as Array<keyof Runtime>).filter(
  (name) => CARRIES_TEXT[name],
);

/** What such a call names its thread by. */
interface ThreadOfCall {
  readonly appThread?: { readonly projectId: ProjectId };
  readonly targetThreadId?: ThreadId;
  readonly threadId?: ThreadId;
  readonly providerThread?: { readonly appThreadId: ThreadId | null };
}

const NO_THREAD =
  "T3 cannot tell which project this thread belongs to, and a protected project is recorded on this computer. Nothing was sent. Try again.";

const makeWrap = (
  record: ProtectedRecord,
  projectOf: (threadId: ThreadId) => Effect.Effect<ProjectId | null>,
) => {
  const wrapped = new WeakMap<ProviderInstance, ProviderInstance>();
  const refusalFor = Effect.fnUntraced(function* (instance: ProviderInstance, call: ThreadOfCall) {
    const threadId = call.targetThreadId ?? call.threadId ?? call.providerThread?.appThreadId;
    const projectId =
      call.appThread?.projectId ?? (threadId == null ? null : yield* projectOf(threadId));
    return projectId === null
      ? NO_THREAD
      : yield* accountRefusal(
          record,
          projectId,
          instance.instanceId,
          instance.snapshot.getSnapshot,
        );
  });
  const checkedRuntime = (instance: ProviderInstance, runtime: Runtime): Runtime => {
    const overrides: Partial<Record<keyof Runtime, unknown>> = {};
    for (const name of TEXT_CALLS) {
      const send = runtime[name] as
        | ((input: never) => Effect.Effect<unknown, ProviderAdapter.ProviderAdapterError>)
        | undefined;
      if (send === undefined) continue;
      overrides[name] = (input: ThreadOfCall) =>
        refusalFor(instance, input).pipe(
          Effect.flatMap((reason) =>
            reason === undefined
              ? send.call(runtime, input as never)
              : Effect.fail(
                  new ProviderAdapter.ProviderAdapterProtocolError({
                    driver: instance.driverKind,
                    detail: reason,
                    cause: new ProtectedAccountError({ reason }),
                  }),
                ),
          ),
        );
    }
    return withOverrides(runtime, overrides as Partial<Runtime>);
  };
  const folderRefusal = (instance: ProviderInstance, folder: string) =>
    accountRefusal(record, { folder }, instance.instanceId, instance.snapshot.getSnapshot);
  /** The members that start the provider in a folder no thread names (`STARTS`: folder). */
  const checkedFolderCalls = (instance: ProviderInstance): Partial<ProviderInstance> => {
    const { snapshotForCwd, acpSessionManagement: sessions } = instance;
    const session =
      <Input, A>(call: (input: Input) => Effect.Effect<A, AcpRegistryOperationError>) =>
      (input: Input) =>
        folderRefusal(
          instance,
          typeof input === "string" ? input : (input as { readonly cwd: string }).cwd,
        ).pipe(
          Effect.flatMap((reason) =>
            reason === undefined
              ? call(input)
              : Effect.fail(
                  new AcpRegistryOperationError({ reason: "runner_unavailable", message: reason }),
                ),
          ),
        );
    return {
      ...(snapshotForCwd === undefined
        ? {}
        : {
            snapshotForCwd: (cwd) =>
              folderRefusal(instance, cwd).pipe(
                Effect.flatMap((reason) =>
                  reason === undefined
                    ? snapshotForCwd.call(instance, cwd)
                    : Effect.fail(
                        new ProviderDriverError({
                          driver: instance.driverKind,
                          instanceId: instance.instanceId,
                          detail: reason,
                        }),
                      ),
                ),
              ),
          }),
      ...(sessions === undefined
        ? {}
        : {
            acpSessionManagement: {
              listSessions: session(sessions.listSessions),
              logout: session(sessions.logout),
              deleteSession: session(sessions.deleteSession),
              listProviders: session(sessions.listProviders),
              setProvider: session(sessions.setProvider),
              disableProvider: session(sessions.disableProvider),
            },
          }),
    };
  };
  return (instance: ProviderInstance): ProviderInstance => {
    const known = wrapped.get(instance);
    if (known !== undefined) return known;
    const adapter = instance.orchestrationAdapter;
    const next = withOverrides(instance, {
      ...checkedFolderCalls(instance),
      orchestrationAdapter: withOverrides(adapter, {
        openSession: (input) =>
          refusalFor(instance, input).pipe(
            Effect.flatMap((reason) =>
              reason === undefined
                ? adapter.openSession(input)
                : Effect.fail(
                    new ProviderAdapter.ProviderAdapterOpenSessionError({
                      driver: instance.driverKind,
                      providerSessionId: input.providerSessionId,
                      cause: new ProtectedAccountError({ reason }),
                    }),
                  ),
            ),
            Effect.map((runtime) => checkedRuntime(instance, runtime)),
          ),
      }),
    });
    wrapped.set(instance, next);
    return next;
  };
};

/** Asks for the store and the settings, so a server wired without them is a type error. */
export const layer = Layer.effect(
  ProviderInstanceRegistry.ProviderInstanceRegistry,
  Effect.gen(function* () {
    const registry = yield* ProviderInstanceRegistry.ProviderInstanceRegistry;
    const sql = yield* SqlClient.SqlClient;
    const record = recordIn(yield* ServerSettings.ServerSettingsService);
    if (record.kind === "none") return registry;
    const store = yield* projectionStoreOn(sql);
    const wrap = makeWrap(record, (threadId) =>
      store.findThread(threadId).pipe(
        Effect.map((thread) => thread?.projectId ?? null),
        // A thread that cannot be read is refused like one that is not there.
        Effect.orElseSucceed(() => null),
      ),
    );
    return ProviderInstanceRegistry.ProviderInstanceRegistry.of({
      ...registry,
      getInstance: Effect.fn("ProtectedAccountCheck.getInstance")(function* (instanceId) {
        const instance = yield* registry.getInstance(instanceId);
        return instance === undefined ? undefined : wrap(instance);
      }),
      listInstances: registry.listInstances.pipe(Effect.map((instances) => instances.map(wrap))),
    });
  }),
);
