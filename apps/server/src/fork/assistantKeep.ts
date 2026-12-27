/**
 * Fork (assistant): T3 keeps the assistant's thread while `assistant.enabled` is on: the keeper's
 * steps over small ports (run by assistantKeeper.ts), and the rules the settings save check and
 * dispatch read. No orchestration imports, so the settings file can use it. Docs: assistant.md.
 */
import { type ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { DEFAULT_MODEL_BY_PROVIDER } from "@t3tools/contracts/model";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { type OrchestrationV2ServerCommand } from "@t3tools/contracts/orchestrationV2";
import { ProviderDriverKind } from "@t3tools/contracts/providerInstance";
import { threadRoleProblem, type ThreadRoleSubject } from "@t3tools/contracts/rpc";
import { isProviderAvailable, type ServerProvider } from "@t3tools/contracts/server";
import {
  assistantHomeIsElsewhere,
  MCP_PROFILE_ASSISTANT,
  type ServerSettings,
  type ServerSettingsPatch,
} from "@t3tools/contracts/settings";
import { createModelSelection } from "@t3tools/shared/model";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

const CLAUDE = ProviderDriverKind.make("claudeAgent");
const CODEX = ProviderDriverKind.make("codex");

/** The thread's title; it cannot be renamed while the assistant is on. */
export const ASSISTANT_THREAD_TITLE = "Assistant";

/** How many fixed ids the keeper tries before it gives up (each deleted one uses up an id). */
const ASSISTANT_THREAD_IDS = 50;

/** The keeper's thread ids in order: `t3-assistant`, then `t3-assistant-2`, and so on. */
const assistantThreadId = (index: number): ThreadId =>
  ThreadId.make(index === 1 ? "t3-assistant" : `t3-assistant-${index}`);

/**
 * Set by the keeper around its own pointer save: the only save that may move
 * `threadRoles.assistant` while the assistant is on.
 */
export const AssistantKeeperSave = Context.Reference<boolean>("t3/fork/assistantKeeperSave", {
  defaultValue: () => false,
});

/**
 * Set by the keeper around its archive of a retired assistant (its home is elsewhere): the only
 * archive of the pointed thread the backstop lets through while the assistant is on.
 */
export const AssistantKeeperRetire = Context.Reference<boolean>("t3/fork/assistantKeeperRetire", {
  defaultValue: () => false,
});

/**
 * Why a save must be refused, or `undefined`: while `next` has the assistant on, a save that moves
 * or clears `threadRoles.assistant` is the keeper's alone. A save that keeps the pointer, or one
 * that switches the assistant off, passes; the pointer and its thread then stay as they are.
 * A keeper save is refused if the assistant was switched off before the save ran.
 */
export const assistantPointerSaveProblem = Effect.fn("AssistantKeep.pointerSaveProblem")(function* (
  current: Pick<ServerSettings, "threadRoles" | "assistant">,
  next: Pick<ServerSettings, "threadRoles" | "assistant">,
) {
  if (yield* AssistantKeeperSave) {
    if (!current.assistant.enabled || !next.assistant.enabled) {
      return "assistant was switched off before the keeper saved its pointer.";
    }
    return undefined;
  }
  if (!next.assistant.enabled) return undefined;
  if (next.threadRoles.assistant === current.threadRoles.assistant) return undefined;
  return "threadRoles.assistant is kept by T3 while the assistant is on (assistant.enabled): it makes the assistant's thread itself and it cannot be moved or removed. Switch the assistant off to change it.";
});

/** What each refused command does, for its text. */
const KEPT_COMMANDS: Partial<Record<OrchestrationV2ServerCommand["type"], string>> = {
  "thread.archive": "archived",
  "thread.delete": "deleted",
  "thread.settle": "settled",
  "thread.auto-settle": "settled",
};

/**
 * Why `command` must be refused, or `undefined`: while the assistant is on, its thread is not
 * archived, deleted, settled or renamed, by the person, an agent or another client.
 */
export function assistantCommandProblem(
  command: OrchestrationV2ServerCommand,
  settings: Pick<ServerSettings, "threadRoles" | "assistant">,
): string | undefined {
  const assistant = settings.threadRoles.assistant;
  if (!settings.assistant.enabled || assistant === null) return undefined;
  if (!("threadId" in command) || command.threadId !== assistant) return undefined;
  const what =
    KEPT_COMMANDS[command.type] ??
    (command.type === "thread.metadata.update" &&
    (command.title !== undefined || command.regenerateTitle === true)
      ? "renamed"
      : undefined);
  if (what === undefined) return undefined;
  return `Thread ${assistant} is the assistant, which T3 keeps while the assistant is on: it cannot be ${what}. Switch the assistant off in Settings first.`;
}

/**
 * The assistant's model: a Claude instance that is on and available (the default one first), else a
 * Codex instance (both drivers apply the `assistant` profile's `servers: []`), with that driver's
 * default model when it offers it. Null when neither is usable.
 */
export function assistantModelSelection(
  providers: ReadonlyArray<ServerProvider>,
  defaultInstanceId: string = CLAUDE,
): ModelSelection | null {
  // A pending Claude probe already lists bundled models, even before the CLI is installed.
  const usableFor = (driver: ServerProvider["driver"]) =>
    providers.filter(
      (provider) =>
        provider.driver === driver &&
        provider.enabled &&
        provider.installed &&
        isProviderAvailable(provider) &&
        provider.models.length > 0 &&
        provider.auth.status !== "unauthenticated" &&
        (provider.status === "ready" ||
          (provider.status === "warning" && provider.auth.status === "authenticated")),
    );
  const claude = usableFor(CLAUDE);
  const codex = usableFor(CODEX);
  const pick =
    claude.find((provider) => provider.instanceId === defaultInstanceId) ?? claude[0] ?? codex[0];
  if (pick === undefined) return null;
  const wanted = DEFAULT_MODEL_BY_PROVIDER[pick.driver];
  const model =
    pick.models.find((entry) => entry.slug === wanted) ??
    pick.models.find((entry) => entry.isDefault === true) ??
    pick.models[0];
  return model === undefined ? null : createModelSelection(pick.instanceId, model.slug);
}

/** A keeper step that failed; the next run tries again. */
export class AssistantKeeperError extends Schema.TaggedError<AssistantKeeperError>()(
  "AssistantKeeperError",
  { step: Schema.String, detail: Schema.String },
) {}

/**
 * A thread as the keeper reads it: `null` when no row exists for that id. A deleted tombstone is
 * returned with `deletedAt != null`, so the keeper skips its reserved id without writing a pick.
 */
export type KeeperThread =
  | (ThreadRoleSubject & {
      readonly settledOverride?: "settled" | "active" | null;
      readonly settledAt?: unknown;
    })
  | null;

/** What the keeper reads and does; assistantKeeper.ts passes the server's own. */
export interface AssistantKeeperPorts {
  readonly settings: Effect.Effect<
    Pick<ServerSettings, "assistant" | "threadRoles" | "mcpThreadProfiles" | "defaultRuntimeMode">,
    AssistantKeeperError
  >;
  /** This server's environment id, to tell whether `assistant.home` names it. */
  readonly environmentId: string;
  /** One settings save; `keeper` marks the pointer save ({@link AssistantKeeperSave}). */
  readonly save: (
    patch: ServerSettingsPatch,
    keeper: boolean,
  ) => Effect.Effect<void, AssistantKeeperError>;
  readonly thread: (threadId: ThreadId) => Effect.Effect<KeeperThread, AssistantKeeperError>;
  readonly scratchProject: Effect.Effect<ProjectId, AssistantKeeperError>;
  readonly modelSelection: Effect.Effect<ModelSelection | null, AssistantKeeperError>;
  /** `used`: the id is taken (a deleted thread keeps its id, or another run just made it). */
  readonly create: (
    threadId: ThreadId,
    projectId: ProjectId,
    modelSelection: ModelSelection,
    runtimeMode: ServerSettings["defaultRuntimeMode"],
  ) => Effect.Effect<"made" | "used", AssistantKeeperError>;
  readonly unarchive: (threadId: ThreadId) => Effect.Effect<void, AssistantKeeperError>;
  /** Archives a retired assistant ({@link AssistantKeeperRetire}). */
  readonly archive: (threadId: ThreadId) => Effect.Effect<void, AssistantKeeperError>;
  readonly unsettle: (threadId: ThreadId) => Effect.Effect<void, AssistantKeeperError>;
}

/** What one run did, for the log and the tests. */
export type AssistantKeeperOutcome =
  | { readonly _tag: "Off" }
  /** `assistant.home` names another environment and this server keeps no assistant. */
  | { readonly _tag: "Elsewhere" }
  /** Its home is elsewhere: the thread it kept is archived (not deleted) and its pointer cleared. */
  | { readonly _tag: "Retired"; readonly threadId: ThreadId }
  | { readonly _tag: "Kept"; readonly threadId: ThreadId }
  | { readonly _tag: "Unarchived"; readonly threadId: ThreadId }
  | { readonly _tag: "Unsettled"; readonly threadId: ThreadId }
  | { readonly _tag: "Adopted"; readonly threadId: ThreadId }
  | { readonly _tag: "Made"; readonly threadId: ThreadId }
  /** No usable Claude or Codex instance. The next run tries again. */
  | { readonly _tag: "NoModel" }
  /** Every fixed id is used by a thread that cannot be the assistant. */
  | { readonly _tag: "NoId" };

/** A thread that can hold the role once it is unarchived and unsettled. */
const usable = (thread: KeeperThread): thread is NonNullable<KeeperThread> => {
  const problem = threadRoleProblem(thread, null);
  return problem === null || problem === "archived";
};

const isSettled = (thread: NonNullable<KeeperThread>): boolean =>
  thread.settledOverride === "settled" || thread.settledAt != null;

/**
 * The assistant lives on another environment (fork issue 1598): nothing is made or adopted here,
 * and a thread this server kept is archived, then its pointer cleared, in that order, so a stop
 * between the two is finished by the next run. Its messages and pick stay; naming this server the
 * home again adopts and unarchives the same thread.
 */
const retire = Effect.fn("AssistantKeep.retire")(function* (
  ports: AssistantKeeperPorts,
  pointer: ThreadId | null,
) {
  if (pointer === null) return { _tag: "Elsewhere" } as AssistantKeeperOutcome;
  const thread = yield* ports.thread(pointer);
  if (thread !== null && thread.deletedAt == null && thread.archivedAt == null) {
    yield* ports.archive(pointer);
  }
  yield* ports.save({ threadRoles: { assistant: null } }, true);
  return { _tag: "Retired", threadId: pointer } as AssistantKeeperOutcome;
});

/**
 * One keeper run: keeps, unarchives/unsettles, adopts (a thread it made before) or makes the
 * assistant's thread, pick first. Runs one at a time; the fixed ids keep one thread across restarts
 * and processes too (a create on a used id is refused).
 */
export const ensureAssistant = Effect.fn("AssistantKeep.ensure")(function* (
  ports: AssistantKeeperPorts,
) {
  const current = yield* ports.settings;
  if (!current.assistant.enabled) return { _tag: "Off" } as AssistantKeeperOutcome;
  if (assistantHomeIsElsewhere(current.assistant, ports.environmentId)) {
    return yield* retire(ports, current.threadRoles.assistant);
  }
  const picked = new Set<ThreadId>();
  /** The thread's pick `assistant`, saved once. */
  const pick = Effect.fn("AssistantKeep.pick")(function* (threadId: ThreadId) {
    if (current.mcpThreadProfiles[threadId] === MCP_PROFILE_ASSISTANT || picked.has(threadId)) {
      return;
    }
    yield* ports.save({ mcpThreadProfiles: { [threadId]: MCP_PROFILE_ASSISTANT } }, false);
    picked.add(threadId);
  });
  const keep = Effect.fn("AssistantKeep.keep")(function* (
    threadId: ThreadId,
    thread: NonNullable<KeeperThread>,
    adopted: boolean,
  ) {
    // The pick first, as for a new thread: the thread never runs wider than `assistant`.
    yield* pick(threadId);
    const archived = thread.archivedAt != null;
    const settled = isSettled(thread);
    if (archived) yield* ports.unarchive(threadId);
    if (settled) yield* ports.unsettle(threadId);
    if (adopted) yield* ports.save({ threadRoles: { assistant: threadId } }, true);
    const tag = archived ? "Unarchived" : settled ? "Unsettled" : adopted ? "Adopted" : "Kept";
    return { _tag: tag, threadId } as AssistantKeeperOutcome;
  });

  const pointer = current.threadRoles.assistant;
  if (pointer !== null) {
    const thread = yield* ports.thread(pointer);
    if (usable(thread)) return yield* keep(pointer, thread, false);
  }
  // Find an adoptable fixed-id thread first (no provider required) and collect only free ids so
  // tombstoned/unusable ids are skipped before writing any temporary pick.
  const freeIds: Array<ThreadId> = [];
  for (let index = 1; index <= ASSISTANT_THREAD_IDS; index++) {
    const threadId = assistantThreadId(index);
    const thread = yield* ports.thread(threadId);
    if (thread !== null) {
      if (usable(thread)) return yield* keep(threadId, thread, true);
      continue;
    }
    freeIds.push(threadId);
  }
  if (freeIds.length === 0) return { _tag: "NoId" } as AssistantKeeperOutcome;

  const modelSelection = yield* ports.modelSelection;
  if (modelSelection === null) return { _tag: "NoModel" } as AssistantKeeperOutcome;

  for (const threadId of freeIds) {
    // The safe order: the pick, the thread, then the role. A stop after any step leaves at most
    // an "Assistant" thread on the narrow profile, which the next run adopts.
    const hadPick = Object.hasOwn(current.mcpThreadProfiles, threadId);
    yield* pick(threadId);
    const created = yield* ports.create(
      threadId,
      yield* ports.scratchProject,
      modelSelection,
      current.defaultRuntimeMode,
    );
    if (created === "used") {
      // Made meanwhile by another process on the same database: that one. Else deleted: the next.
      const again = yield* ports.thread(threadId);
      if (again !== null && usable(again)) return yield* keep(threadId, again, true);
      if (!hadPick && picked.has(threadId)) {
        yield* ports.save({ mcpThreadProfiles: { [threadId]: null } }, false);
        picked.delete(threadId);
      }
      continue;
    }
    yield* ports.save({ threadRoles: { assistant: threadId } }, true);
    return { _tag: "Made", threadId } as AssistantKeeperOutcome;
  }
  return { _tag: "NoId" } as AssistantKeeperOutcome;
});
