/**
 * Fork: POST/GET /api/fork/delegate start and list a parent's children for the slot filler through delegate_task
 * (docs/fork/README.md). A requestId is looked up before any refusal, so a retry returns its task. A start on a linked
 * machine can use an ended run (fillerParentRun.ts). A settled delegate reopens through a held wake.
 */
import {
  AuthOrchestrationOperateScope,
  AuthOrchestrationReadScope,
  CommandId,
  EnvironmentId,
  isDelegatedAppThread,
  MessageId,
  NodeId,
  type OrchestrationV2ThreadShell,
  OrchestratorMcpClientRequestId,
  OrchestratorMcpDelegateTaskInput,
  ProviderInstanceId,
  type RunId,
  ThreadId,
} from "@t3tools/contracts";
import { makeProviderFailure } from "@t3tools/provider-core/server/failure";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import { runningAgents } from "@t3tools/shared/agentSlots";
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Schedule from "effect/Schedule";
import * as Schema from "effect/Schema";
import * as SqlClient from "effect/sql/SqlClient";
import { McpSchema } from "effect/ai";
import { HttpClient, HttpRouter, HttpServerRequest, HttpServerResponse } from "effect/http";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { followUpOwnerRun, isActiveRun } from "../orchestration-v2/CommandPolicy.ts";
import { remoteTarget } from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as PeerMcpClient from "../peer/PeerMcpClient.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as ActiveRunShells from "../slots/ActiveRunShells.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { WorkAdmission } from "../workAdmission.ts";
import { admitSend } from "./agentSlotRoutes.ts";
import * as FillerParentRun from "./fillerParentRun.ts";
import * as GuardApprovalsRoutes from "./guardApprovals/guardApprovalsRoutes.ts";
import * as HeldMessages from "./heldMessages.ts";
import { makeProjectTitles } from "./projectTitles.ts";
import * as MachineRoom from "./machineRoom.ts";
import * as PacingExemption from "./pacingExemption.ts";
import * as WorkerWakeSlots from "./workerWakeSlots.ts";

export const FILLER_DELEGATE_PATH = "/api/fork/delegate";
/** One short message to the parent (the filler's idle alarm), sent as the wake is. */
export const FILLER_NOTIFY_PATH = "/api/fork/delegate/notify";
/** GET: each linked machine's status as T3 sees it (as t3_environment_links lists it), so the filler skips one
 * that is offline instead of asking it every pass. */
export const FILLER_LINKS_PATH = "/api/fork/delegate/links";
/** GET: each named linked machine's memory now, read over its link, for placing by memory. */
export const FILLER_MEMORY_PATH = "/api/fork/delegate/memory";
/** POST: `make-room` and `give-back` (issue 2855): hold or release one machine's new work, stop one child of a parent
 * so that it can go on later, and let it go on. */
export const FILLER_ROOM_PATH = "/api/fork/delegate/room";
/** One machine's read; past it that machine answers an error and the filler skips it for that run. */
const MEMORY_READ_TIMEOUT = Duration.seconds(3);
/** At most this many machines in one ask. */
const MEMORY_ENVIRONMENTS_MAX = 32;
/** The longest notify text; a longer one is cut. */
export const NOTIFY_TEXT_MAX = 1500;

/** One namespace per parent thread: the same request id gives the same task after a restart. */
const fillerNamespace = (threadId: string) => `slot_filler:${threadId}`;

/** How often a start asks after its wake, 2 s apart. The first ask is at once, under the run the wake holds; the
 * others are for a wake that had to queue behind another run. */
export const PARENT_RUN_TRIES = 20;
/** The window the wake limits count in: a parent idle again in a later one can be woken again. */
const WAKE_WINDOW_MS = 30 * 60 * 1000;
/** The most wakes one start request sends in a window (an explicit wake costs a parent turn). The second is only sent
 * when the first one's run ended and nothing started. A message (notify) is always sent once. */
export const START_WAKES_MAX = 2;

/**
 * The command id delegate_task gives a request (OrchestratorMcpService's stableCommandId for "delegate-task",
 * RemoteDelegation's for "remote-delegate"); OrchestratorMcpService.slotGate.test.ts pins the local one.
 */
export const delegateCommandId = (
  requestNamespace: string,
  requestId: string,
  operation: "delegate-task" | "remote-delegate",
) =>
  CommandId.make(
    `command:mcp:${encodeURIComponent(requestNamespace)}:${operation}:${encodeURIComponent(requestId)}`,
  );

/** The commands a filler request can have made (local and remote), with the task id each derives. */
export const fillerCommands = (parentThreadId: string, requestId: string) =>
  (["delegate-task", "remote-delegate"] as const).map((operation) => {
    const commandId = delegateCommandId(fillerNamespace(parentThreadId), requestId, operation);
    return { commandId, taskId: IdAllocator.derive.delegatedTaskNode({ commandId }) };
  });
const WAKE_TEXT_MAX = 600;

/** What the route needs of the MCP server: its own `tools/call`. */
export interface FillerMcp {
  readonly callTool: (request: {
    readonly name: string;
    readonly arguments: Record<string, unknown>;
  }) => Effect.Effect<
    McpSchema.CallToolResult,
    McpSchema.McpErrorBase | McpSchema.InternalError | McpSchema.InvalidParams,
    McpSchema.McpServerClient
  >;
}

let server: FillerMcp | undefined;
let environmentId: EnvironmentId | undefined;

/** Installed by the MCP layer for its life (fork/mcpT3ToolRule.ts), beside lens_start's. */
export const installFillerDelegateServer = (mcp: FillerMcp, here: EnvironmentId | undefined) =>
  Effect.acquireRelease(
    Effect.sync(() => {
      server = mcp;
      environmentId = here;
    }),
    () =>
      Effect.sync(() => {
        if (server === mcp) server = undefined;
      }),
  );

const serverClient = McpSchema.McpServerClient.of({
  clientId: 0,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "t3-slot-filler", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "t3-slot-filler", version: "1" },
  },
  getClient: Effect.die("the slot filler's own delegate_task call has no MCP client"),
});

/** The request id: also part of the wake's message and command ids, so a plain id only. */
const RequestId = OrchestratorMcpClientRequestId.check(
  Schema.makeFilter((value) =>
    /^[A-Za-z0-9._:-]{1,128}$/.test(value)
      ? true
      : "requestId: letters, digits and . _ : - only, at most 128",
  ),
);

export const FillerStartInput = Schema.Struct({
  parentThreadId: ThreadId,
  requestId: RequestId,
  /** The message an idle parent gets so it has a run; a default names the task's title. */
  wake: Schema.optional(Schema.String),
  /** Only say what this request id started (`not_found` when nothing yet); never starts or wakes. */
  lookupOnly: Schema.optional(Schema.Boolean),
  /**
   * The issue or pull request number the queue item is for, in the parent's project's repository: the usage pacing
   * gate lets the task through when it carries a `usagePacingExempt.issueLabels` label.
   */
  issue: Schema.optional(Schema.Int.check(Schema.isGreaterThan(0))),
  task: OrchestratorMcpDelegateTaskInput,
});
export type FillerStartInput = typeof FillerStartInput.Type;
const decodeStart = Schema.decodeUnknownOption(Schema.fromJsonString(FillerStartInput));
const encodeDelegate = Schema.encodeSync(OrchestratorMcpDelegateTaskInput);

export const FillerNotifyInput = Schema.Struct({
  parentThreadId: ThreadId,
  /** One message per request id (and wake window): asking again with it never sends a second. */
  requestId: RequestId,
  text: Schema.String,
});
export type FillerNotifyInput = typeof FillerNotifyInput.Type;
const decodeNotify = Schema.decodeUnknownOption(Schema.fromJsonString(FillerNotifyInput));

export interface ResolvedOption {
  readonly id: string;
  readonly value: string | boolean;
}

export interface ResolvedSelection {
  readonly providerInstanceId?: string;
  readonly driverKind?: string;
  readonly model?: string | null;
  readonly options?: ReadonlyArray<ResolvedOption>;
}

export type StartAnswer =
  | ({
      readonly type: "started";
      readonly taskId: string;
      readonly childThreadId: string | null;
    } & ResolvedSelection)
  | { readonly type: "refused"; readonly code: string; readonly message: string };

// A second, explicit settle keeps the same timestamp. Receipts survive event pruning
// and distinguish the original commands even though both emit thread.settled.
const parentSettlement = Effect.fn("FillerDelegate.parentSettlement")(function* (
  sql: SqlClient.SqlClient,
  shell: OrchestrationV2ThreadShell,
) {
  if (shell.settledOverride !== "settled") return null;
  if (shell.settledAt == null) return "unknown" as const;
  const [last] = yield* sql<{ commandType: string }>`
    SELECT command_type AS "commandType" FROM orchestration_command_receipts
    WHERE aggregate_kind = 'thread' AND aggregate_id = ${shell.id} AND status = 'accepted'
      AND command_type IN ('thread.settle', 'thread.auto-settle', 'thread.unsettle')
    ORDER BY result_sequence DESC, rowid DESC LIMIT 1
  `;
  if (last?.commandType === "thread.settle") return "explicit" as const;
  if (last?.commandType !== "thread.auto-settle") return "unknown" as const;
  return isDelegatedAppThread(shell) ? ("automatic-delegate" as const) : ("automatic" as const);
});

export interface FillerParent {
  readonly settlement?: Effect.Success<ReturnType<typeof parentSettlement>>;
  readonly threadId: ThreadId;
  readonly providerInstanceId: ProviderInstanceId;
}

/** What a start reads and does; the route's is below, tests give their own. */
/** What a request id already has: its task, a refusal that holds for good, or nothing yet; "unread": the read failed. */
export type Existing =
  | Extract<StartAnswer, { readonly type: "started" }>
  | { readonly type: "rejected" }
  | { readonly type: "none" }
  | { readonly type: "unread" };

/**
 * A start's wake. "awake": its run is there or will be; `heldRunId` is that run when this call made it and it is held
 * before its turn (the caller must release it), null when it runs or queues by itself or is another call's to release.
 * "limit": this window's wakes are used up.
 */
export type StartWake =
  | { readonly type: "awake"; readonly heldRunId: RunId | null }
  | { readonly type: "no_slot" }
  | { readonly type: "limit" };

export interface FillerWorld {
  /** The task this request id started, if any, whatever the parent's state now. */
  readonly existing: (parentThreadId: ThreadId, requestId: string) => Effect.Effect<Existing>;
  /** The parent, or null when it is gone, deleted or archived. */
  readonly parent: (threadId: ThreadId) => Effect.Effect<FillerParent | null>;
  readonly delegate: (
    parent: FillerParent,
    task: OrchestratorMcpDelegateTaskInput,
  ) => Effect.Effect<StartAnswer>;
  /**
   * Sends the wake once per request id and window ("sent" also when sent before). "held": no agent slot now; kept
   * on disk and sent once one frees. "failed": not sent, and not on disk either, so the caller must ask again.
   */
  readonly wake: (
    parent: FillerParent,
    requestId: string,
    text: string,
  ) => Effect.Effect<"sent" | "held" | "failed">;
  /** The start's wake that still has a run to come or going, else a new one, up to START_WAKES_MAX in a window. */
  readonly wakeForStart: (
    parent: FillerParent,
    requestId: string,
    text: string,
    silent: boolean,
  ) => Effect.Effect<StartWake>;
  /** Releases the held run after delegation. */
  readonly release: (parent: FillerParent, runId: RunId) => Effect.Effect<void>;
  readonly pause: Effect.Effect<void>;
}

const refused = (code: string, message: string): StartAnswer => ({
  type: "refused",
  code,
  message,
});

const wakeTextFor = (title: string) =>
  `[slot filler] About to start "${title}" as your child; its result will follow. Nothing to do now.`;
const wakeTextOf = (input: FillerStartInput) =>
  (input.wake?.trim() || wakeTextFor(input.task.title ?? input.requestId)).slice(0, WAKE_TEXT_MAX);

type ParentWakes = Pick<FillerWorld, "wakeForStart" | "release" | "pause">;

/**
 * `ask` as the parent, waking it while the answer is that it has no run: see runFillerStart. `settle` looks for what an
 * earlier ask did after all.
 */
const askAsParent = Effect.fn("FillerDelegate.askAsParent")(function* (
  world: ParentWakes,
  parent: FillerParent,
  wake: { readonly requestId: string; readonly text: string; readonly silent: boolean },
  ask: () => Effect.Effect<StartAnswer>,
  settle: (answer: StartAnswer) => Effect.Effect<StartAnswer>,
) {
  // An ended run can accept a child without a message. Reopen through the normal held
  // wake first so the result has a live parent, including for a linked start.
  let answer =
    parent.settlement === "automatic-delegate"
      ? refused("parent_not_active", "the automatically settled delegate needs a wake")
      : yield* ask();
  for (let attempt = 0; attempt < PARENT_RUN_TRIES; attempt += 1) {
    if (answer.type === "started" || answer.code !== "parent_not_active") break;
    if (attempt > 0) {
      yield* world.pause;
      // A start that got in after all is never woken for again.
      const found = yield* settle(answer);
      if (found.type === "started") return found;
    }
    const idle = answer;
    const next = yield* Effect.acquireUseRelease(
      world.wakeForStart(parent, wake.requestId, wake.text, wake.silent),
      (woke) =>
        woke.type === "awake"
          ? Effect.map(ask(), (given) => ({ given, again: true }))
          : Effect.succeed({
              given:
                woke.type === "limit"
                  ? idle
                  : refused(
                      "slots_full",
                      "the parent has no run and no agent slot is free to wake it; nothing started",
                    ),
              again: false,
            }),
      // Also when the caller hangs up: a run left held would block the parent's queue.
      (woke) =>
        woke.type === "awake" && woke.heldRunId !== null
          ? world.release(parent, woke.heldRunId)
          : Effect.void,
    );
    answer = next.given;
    if (!next.again) break;
  }
  return answer;
});

/** Why nothing starts or goes on under this parent, or null: somebody settled it. */
const settledRefusal = (parent: FillerParent) =>
  parent.settlement != null && parent.settlement !== "automatic-delegate"
    ? refused(
        "thread_not_sendable",
        `parent thread ${parent.threadId} is settled (${parent.settlement}); nothing started`,
      )
    : null;

/**
 * One start: as the parent, waking it if it has no run. The woken run is held (no turn yet) while delegate_task is
 * asked, so a short turn cannot end before the child is in; whatever the answer, it is then released. Never two
 * children for one request id: the request's task is looked up first (delegate_task checks the parent's run before
 * its own replay), and again after any refusal, since a refusal that comes after the dispatch can hide a start.
 */
export const runFillerStart = Effect.fn("FillerDelegate.start")(function* (
  world: FillerWorld,
  input: FillerStartInput,
) {
  const before = yield* world.existing(input.parentThreadId, input.requestId);
  if (before.type === "started") return before;
  if (before.type === "rejected") {
    return refused(
      "request_rejected",
      `request ${input.requestId} was refused for good when it was dispatched; nothing started: use a new request id`,
    );
  }
  if (input.lookupOnly === true) {
    // Never not_found for a failed read: the caller drops its claim on that, and the item could start twice.
    if (before.type === "unread") {
      return refused(
        "orchestration_error",
        `the look-up of request ${input.requestId} failed; it may have a task`,
      );
    }
    return refused(
      "not_found",
      `request ${input.requestId} has no task under this parent yet (a remote start may still record)`,
    );
  }
  const settle = (answer: StartAnswer) =>
    answer.type === "started"
      ? Effect.succeed(answer)
      : world
          .existing(input.parentThreadId, input.requestId)
          .pipe(Effect.map((found): StartAnswer => (found.type === "started" ? found : answer)));
  const parent = yield* world.parent(input.parentThreadId);
  if (parent === null) {
    return refused(
      "parent_missing",
      `thread ${input.parentThreadId} is gone, deleted or archived; nothing started`,
    );
  }
  const settled = settledRefusal(parent);
  if (settled !== null) return settled;
  // async only (a wait-mode child would hold this request), under the caller's own request id.
  const task: OrchestratorMcpDelegateTaskInput = {
    ...input.task,
    mode: "async",
    clientRequestId: input.requestId,
  };
  // The item's issue rides to the pacing gate as server-set context, never as task text.
  const { issue } = input;
  const delegate = () =>
    issue === undefined
      ? world.delegate(parent, task)
      : world.delegate(parent, task).pipe(
          Effect.provideService(PacingExemption.CurrentPacingTie, {
            kind: "issue",
            number: issue,
          }),
        );
  const wake = {
    requestId: input.requestId,
    text: wakeTextOf(input),
    silent: !input.wake?.trim(),
  };
  return yield* settle(yield* askAsParent(world, parent, wake, delegate, settle));
});

/** One message to the parent, through the wake (queued after its run, once per request id, the slot gate's admission).
 * "held": no slot now, kept and sent when one frees. */
export type NotifyAnswer =
  | { readonly type: "sent" }
  | { readonly type: "held" }
  | Extract<StartAnswer, { readonly type: "refused" }>;

const notifyRefused = (code: string, message: string): NotifyAnswer => ({
  type: "refused",
  code,
  message,
});

export const runFillerNotify = Effect.fn("FillerDelegate.notify")(function* (
  world: FillerWorld,
  input: FillerNotifyInput,
): Effect.fn.Return<NotifyAnswer> {
  const text = input.text.trim().slice(0, NOTIFY_TEXT_MAX);
  if (text === "") return notifyRefused("bad_request", "text is empty; nothing sent");
  const parent = yield* world.parent(input.parentThreadId);
  if (parent === null) {
    return notifyRefused(
      "parent_missing",
      `thread ${input.parentThreadId} is gone, deleted or archived; nothing sent`,
    );
  }
  const sent = yield* world.wake(parent, input.requestId, text);
  return sent === "failed"
    ? notifyRefused("orchestration_error", "the message could not be sent or kept; nothing sent")
    : ({ type: sent } as const);
});

/** Issue 1824: a guard approval's wake through this notify; a gone or archived thread is "gone". */
export const guardApprovalsNotify =
  (world: FillerWorld) => (threadId: string, requestId: string, text: string) =>
    runFillerNotify(world, {
      parentThreadId: ThreadId.make(threadId),
      requestId: OrchestratorMcpClientRequestId.make(requestId),
      text,
    }).pipe(
      Effect.map((answer) =>
        answer.type === "refused"
          ? answer.code === "parent_missing"
            ? ("gone" as const)
            : ("failed" as const)
          : answer.type,
      ),
    );

const FailureJson = Schema.fromJsonString(
  Schema.Struct({ code: Schema.String, message: Schema.optional(Schema.String) }),
);
const decodeFailureText = Schema.decodeUnknownOption(FailureJson);

const parseResolvedOptions = (raw: unknown): ReadonlyArray<ResolvedOption> | undefined => {
  if (!Array.isArray(raw)) return undefined;
  const out: Array<ResolvedOption> = [];
  for (const item of raw) {
    if (typeof item !== "object" || item === null || Array.isArray(item)) return undefined;
    const obj = item as Record<string, unknown>;
    if (
      typeof obj.id !== "string" ||
      (typeof obj.value !== "string" && typeof obj.value !== "boolean")
    ) {
      return undefined;
    }
    out.push({ id: obj.id, value: obj.value });
  }
  return out;
};

const selectionOfSubagent = (task: {
  readonly driver?: string | undefined;
  readonly providerInstanceId?: string | undefined;
  readonly model?: string | null | undefined;
  readonly modelSelection?:
    | {
        readonly instanceId?: string | undefined;
        readonly model?: string | undefined;
        readonly options?:
          | ReadonlyArray<{ readonly id: string; readonly value: string | boolean }>
          | undefined;
      }
    | undefined;
}): ResolvedSelection => {
  const sel = task.modelSelection;
  const providerInstanceId = sel?.instanceId ?? task.providerInstanceId;
  const driverKind =
    typeof task.driver === "string" && task.driver !== "remote" ? task.driver : undefined;
  const model = sel?.model ?? task.model;
  const options = sel !== undefined ? parseResolvedOptions(sel.options ?? []) : undefined;
  return {
    ...(typeof providerInstanceId === "string" ? { providerInstanceId } : {}),
    ...(driverKind === undefined ? {} : { driverKind }),
    ...(typeof model === "string" || model === null ? { model } : {}),
    ...(options === undefined ? {} : { options }),
  };
};

/**
 * One `delegate_task` answer, read from its tool result. A refusal (its "return"-mode failure) carries no
 * structuredContent: the MCP server writes the encoded OrchestratorMcpFailure as the text content, so its code is
 * read from there. Without that, every refusal read as orchestration_error and an idle parent was never woken.
 */
export function startAnswerOf(result: McpSchema.CallToolResult): StartAnswer {
  const content = result.structuredContent as Record<string, unknown> | undefined;
  if (result.isError === true || content === undefined || typeof content.taskId !== "string") {
    const text = result.content
      .flatMap((part) => (part.type === "text" ? [part.text] : []))
      .join(" ");
    if (typeof content?.code === "string") {
      return refused(
        content.code,
        typeof content.message === "string" ? content.message : text || "delegate_task refused",
      );
    }
    const failure = decodeFailureText(text);
    if (Option.isSome(failure)) {
      return refused(failure.value.code, failure.value.message ?? "delegate_task refused");
    }
    return refused("orchestration_error", text || "delegate_task refused");
  }
  const providerInstanceId =
    typeof content.providerInstanceId === "string" ? content.providerInstanceId : undefined;
  const driverKind =
    typeof content.driverKind === "string" && content.driverKind !== "remote"
      ? content.driverKind
      : undefined;
  const model =
    typeof content.model === "string" || content.model === null ? content.model : undefined;
  const options = parseResolvedOptions(content.options);
  return {
    type: "started",
    taskId: content.taskId,
    childThreadId: typeof content.childThreadId === "string" ? content.childThreadId : null,
    ...(providerInstanceId === undefined ? {} : { providerInstanceId }),
    ...(driverKind === undefined ? {} : { driverKind }),
    ...(model === undefined ? {} : { model }),
    ...(options === undefined ? {} : { options }),
  };
}

const SETTLED = new Set(["completed", "failed", "cancelled", "interrupted"]);

export interface FillerChild {
  readonly taskId: string;
  readonly title: string | null;
  readonly status: string;
  readonly live: boolean;
  /** The linked machine it runs on; null: this one. */
  readonly environmentId: string | null;
  readonly childThreadId: string | null;
  readonly providerInstanceId: string;
  readonly model: string | null;
  /** `make-room` stops the newest first. */
  readonly startedAt: string | null;
}

/** The parent's own (app-owned) children, newest state as the store has it. */
export const childrenOf = (
  subagents: ReadonlyArray<{
    readonly id: string;
    readonly origin: string;
    readonly title: string | null;
    readonly status: string;
    readonly childThreadId: string | null;
    readonly providerInstanceId: string;
    readonly model: string | null;
    readonly startedAt: DateTime.Utc | null;
    readonly remoteChild?: { readonly environmentId: string } | undefined;
  }>,
): ReadonlyArray<FillerChild> =>
  subagents
    .filter((task) => task.origin === "app_owned")
    .map((task) => ({
      taskId: task.id,
      title: task.title,
      status: task.status,
      live: !SETTLED.has(task.status),
      environmentId: task.remoteChild?.environmentId ?? null,
      childThreadId: task.childThreadId,
      providerInstanceId: task.providerInstanceId,
      model: task.model,
      startedAt: task.startedAt === null ? null : DateTime.formatIso(task.startedAt),
    }));

const json = (status: number, body: unknown) =>
  HttpServerResponse.jsonUnsafe(body, { status, headers: { "cache-control": "no-store" } });
const notFound = () => HttpServerResponse.text("Not Found", { status: 404 });

type Auth = Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;

/** The caller's session has `scope`: null; else the answer to give. */
const admitCaller = Effect.fn("FillerDelegate.admit")(function* (
  auth: Auth,
  request: HttpServerRequest.HttpServerRequest,
  scope: typeof AuthOrchestrationOperateScope | typeof AuthOrchestrationReadScope,
) {
  if (request.headers.origin !== undefined) return notFound();
  const session = yield* auth.authenticateHttpRequest(request).pipe(Effect.option);
  if (Option.isNone(session)) return HttpServerResponse.text("Unauthorized", { status: 401 });
  if (!session.value.scopes.includes(scope)) {
    return HttpServerResponse.text(`This session lacks ${scope}`, { status: 403 });
  }
  return null;
});

const handleStart = Effect.fn("FillerDelegate.handleStart")(function* (
  auth: Auth,
  world: FillerWorld,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const denied = yield* admitCaller(auth, request, AuthOrchestrationOperateScope);
  if (denied !== null) return denied;
  const text = yield* request.text.pipe(Effect.option);
  const input = Option.flatMap(text, decodeStart);
  if (Option.isNone(input)) {
    return json(400, {
      state: "refused",
      code: "bad_request",
      message:
        "body must be { parentThreadId, requestId, wake?, task } (task: delegate_task's input)",
    });
  }
  const answer = yield* runFillerStart(world, input.value).pipe(
    // A failure part-way can come after the dispatch: a start it hid is still the answer.
    Effect.catchCause((cause) =>
      world
        .existing(input.value.parentThreadId, input.value.requestId)
        .pipe(
          Effect.map((found): StartAnswer =>
            found.type === "started"
              ? found
              : refused("orchestration_error", String(cause).slice(0, 300)),
          ),
        ),
    ),
  );
  if (answer.type === "started") {
    return json(200, {
      state: "started",
      taskId: answer.taskId,
      childThreadId: answer.childThreadId,
      ...(answer.providerInstanceId === undefined
        ? {}
        : { providerInstanceId: answer.providerInstanceId }),
      ...(answer.driverKind === undefined ? {} : { driverKind: answer.driverKind }),
      ...(answer.model === undefined ? {} : { model: answer.model }),
      ...(answer.options === undefined ? {} : { options: answer.options }),
    });
  }
  return json(answer.code === "parent_missing" ? 404 : 409, {
    state: "refused",
    code: answer.code,
    message: answer.message,
  });
});

const handleNotify = Effect.fn("FillerDelegate.handleNotify")(function* (
  auth: Auth,
  world: FillerWorld,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const denied = yield* admitCaller(auth, request, AuthOrchestrationOperateScope);
  if (denied !== null) return denied;
  const body = yield* request.text.pipe(Effect.option);
  const input = Option.flatMap(body, decodeNotify);
  if (Option.isNone(input)) {
    return json(400, {
      state: "refused",
      code: "bad_request",
      message: "body must be { parentThreadId, requestId, text }",
    });
  }
  const answer = yield* runFillerNotify(world, input.value);
  // "sent" means T3 has it: a held one is sent when a slot frees (older clients read only `state`).
  if (answer.type === "sent") return json(200, { state: "sent" });
  if (answer.type === "held") return json(200, { state: "sent", held: true });
  return json(
    answer.code === "parent_missing"
      ? 404
      : answer.code === "bad_request"
        ? 400
        : answer.code === "orchestration_error"
          ? 503
          : 409,
    {
      state: "refused",
      code: answer.code,
      message: answer.message,
    },
  );
});

/** Each link's id, name and status only: never its addresses or access. A failed listing is a 503, so the caller
 * keeps what it knew instead of reading every machine as offline. */
const handleLinks = Effect.fn("FillerDelegate.handleLinks")(function* (
  auth: Auth,
  links: Pick<PeerLinks.PeerLinks["Service"], "list">,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const denied = yield* admitCaller(auth, request, AuthOrchestrationReadScope);
  if (denied !== null) return denied;
  const listed = yield* links.list.pipe(Effect.option);
  if (Option.isNone(listed)) return HttpServerResponse.text("links unavailable", { status: 503 });
  return json(200, {
    links: listed.value.map((link) => ({
      environmentId: link.environmentId,
      label: link.label,
      status: link.status,
    })),
  });
});

const decodeThreadId = Schema.decodeUnknownOption(ThreadId);
const isNodeId = Schema.is(NodeId);

// One optional snapshot with the default parent's list. A child can also have a local run,
// while a linked child is visible here only through its parent's delegation record.
const accountAgents = Effect.fn("FillerDelegate.accountAgents")(function* (
  sql: SqlClient.SqlClient,
  shells: ActiveRunShells.ActiveRunShells["Service"],
) {
  const snapshot = yield* shells.read;
  const local = new Map(
    runningAgents([...snapshot.threads, ...snapshot.archivedThreads], null).map(
      (agent) => [agent.threadId, agent.instanceId] as const,
    ),
  );
  const children = yield* sql<{
    readonly child_thread_id: string | null;
    readonly instance: string;
    readonly environment: string | null;
  }>`
    SELECT child_thread_id, COALESCE(provider_instance_id, json_extract(payload_json, '$.providerInstanceId')) AS instance,
           json_extract(payload_json, '$.remoteChild.environmentId') AS environment
    FROM orchestration_v2_projection_subagents
    WHERE origin = 'app_owned' AND status NOT IN ${sql.in([...SETTLED])}
  `;
  const agents = children.map((child) => {
    const thread = child.environment === null ? child.child_thread_id : null;
    const providerInstanceId = (thread && local.get(thread)) || child.instance;
    if (thread) local.delete(thread);
    return { providerInstanceId, environmentId: child.environment };
  });
  for (const providerInstanceId of local.values()) {
    agents.push({ providerInstanceId, environmentId: null });
  }
  return agents;
});

const handleList = Effect.fn("FillerDelegate.handleList")(function* (
  sql: SqlClient.SqlClient,
  auth: Auth,
  shells: ActiveRunShells.ActiveRunShells["Service"],
  threads: Pick<
    ThreadManagement.ThreadManagementService["Service"],
    "getThreadShell" | "getThreadRecords"
  >,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const denied = yield* admitCaller(auth, request, AuthOrchestrationReadScope);
  if (denied !== null) return denied;
  const query = new URL(request.url, "http://local.invalid").searchParams;
  const threadId = decodeThreadId(query.get("parentThreadId"));
  if (Option.isNone(threadId))
    return HttpServerResponse.text("parentThreadId is required", { status: 400 });
  const answer = yield* Effect.gen(function* () {
    const shell = yield* threads.getThreadShell(threadId.value);
    const agents =
      query.get("accountAgents") === "1" ? yield* accountAgents(sql, shells) : undefined;
    if (shell === null) return { agents, gone: "missing", children: [], settlement: null };
    const records = yield* threads.getThreadRecords(threadId.value, ["subagents"]);
    const gone =
      shell.deletedAt !== null ? "deleted" : shell.archivedAt !== null ? "archived" : null;
    return {
      agents,
      children: childrenOf(records.subagents),
      settlement: gone ? null : yield* parentSettlement(sql, shell),
      gone,
    };
  }).pipe(
    Effect.asSome,
    Effect.catchCause(() => Effect.succeedNone),
  );
  // A read that failed is no answer: the filler then starts nothing (it cannot count).
  if (Option.isNone(answer)) return HttpServerResponse.text("Unavailable", { status: 503 });
  // A gone (archived or deleted) parent takes no start, but its children may still run: they are listed, so the
  // filler keeps counting their slots until each ends.
  if (answer.value.gone) {
    return json(404, {
      state: "refused",
      code: "parent_missing",
      children: answer.value.children,
      accountAgents: answer.value.agents,
      parentGone: answer.value.gone,
    });
  }
  return json(200, {
    state: "ok",
    children: answer.value.children,
    accountAgents: answer.value.agents,
    // Older kits use this flag alone to decide whether to hold a start.
    parentSettled:
      answer.value.settlement !== null && answer.value.settlement !== "automatic-delegate",
    parentSettlement: answer.value.settlement,
  });
});

/** The MCP call scope of the parent thread: the filler's calls act as that thread's own. */
const parentScope = (parent: FillerParent) =>
  Effect.map(Clock.currentTimeMillis, (issuedAt): McpInvocationContext.McpInvocationScope => ({
    environmentId: (environmentId ?? "local") as EnvironmentId,
    requestNamespace: fillerNamespace(parent.threadId),
    thread: {
      threadId: parent.threadId,
      providerSessionId: fillerNamespace(parent.threadId),
      providerInstanceId: parent.providerInstanceId,
    },
    client: undefined,
    capabilities: new Set(["orchestration"]),
    issuedAt,
  }));

export interface MachineMemory {
  readonly environmentId: string;
  readonly availableMb?: number;
  readonly totalMb?: number;
  /** That machine's memory pressure level (`none`, `elevated`, `severe`), when it reads one. */
  readonly pressure?: string;
  /** Placement facts plus the linked system from platform.os when the facts omit it. */
  readonly labels?: ReadonlyArray<string>;
  readonly sampledAt?: number;
  /** That machine's CPU use now in whole percent, when it says: the filler gives work to a calm machine first. */
  readonly cpuPercent?: number;
  /**
   * That machine's learned memory cost per agent start, by capacity kind (its `agentCostMb`): whole numbers above 0 only. Left out when it gives none (no kit there, an older T3).
   */
  readonly learnedCostMb?: Readonly<Record<string, number>>;
  /**
   * Its capacity gate's tier (its `capacityTier`): a writer goes only where it is `full`, `machine`
   * or `macos`, or `windows` with a fresh memory reading. Also given with `noMemory`.
   */
  readonly capacityTier?: string;
  /** Its `fileCacheMb`; left out by a machine that is no Linux and by an older T3. */
  readonly fileCacheMb?: number;
  /** Free MiB by mount, from the same host sample as availableMb. */
  readonly diskFreeMb?: Readonly<Record<string, number>>;
  readonly error?: string;
  /** How long this read over its link took, in whole ms (a failed or timed-out read too): real-link latency. */
  readonly readMs?: number;
  /** Set with `error` when that machine answered but its read carries no memory (an older T3 there): the filler places
   * it by its count cap, if it keeps one, instead of skipping it. */
  readonly noMemory?: true;
}

const MB = 1024 * 1024;
const record = (value: unknown): Record<string, unknown> | undefined =>
  typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined;
const count = (value: unknown) =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : undefined;

/**
 * One machine's memory from its `t3_environment_read` answer: `hostResources` in bytes, else `machine`'s GB (0.1
 * GB steps, an older build). A refusal is an error: the filler skips that machine. An answer without either is an
 * older T3 there: an error marked `noMemory`, which the filler places by its count cap, if it has one.
 */
export function memoryOf(environmentId: string, result: McpSchema.CallToolResult): MachineMemory {
  const content = record(result.structuredContent);
  if (result.isError === true || content === undefined) {
    const text = result.content
      .flatMap((part) => (part.type === "text" ? [part.text] : []))
      .join(" ");
    return { environmentId, error: (text || "no answer").slice(0, 300) };
  }
  const host = record(content.hostResources);
  const machine = record(content.machine);
  const bytes = count(host?.availableMemoryBytes);
  const gb = count(machine?.memoryAvailableGb);
  const availableMb =
    bytes !== undefined
      ? Math.floor(bytes / MB)
      : gb !== undefined
        ? Math.floor(gb * 1000)
        : undefined;
  const capacityTier =
    typeof content.capacityTier === "string"
      ? { capacityTier: content.capacityTier.slice(0, 40) }
      : {};
  if (availableMb === undefined) {
    return { environmentId, error: "no memory in its answer", noMemory: true, ...capacityTier };
  }
  const totalBytes = count(host?.totalMemoryBytes);
  const totalGb = count(machine?.memoryTotalGb);
  const pressure = record(machine?.pressure)?.memory;
  const facts = record(content.placement)?.labels;
  const labels = Array.isArray(facts)
    ? facts.filter((label): label is string => typeof label === "string")
    : [];
  const os = record(content.platform)?.os;
  if (
    !labels.some((label) => label.startsWith("os:")) &&
    (os === "linux" || os === "darwin" || os === "windows")
  ) {
    labels.push(os === "darwin" ? "os:macos" : `os:${os}`);
  }
  const sampledAt = count(host?.sampledAt);
  const cpuPercent = count(machine?.cpuUsedPercent);
  const fileCacheMb = count(content.fileCacheMb);
  const disks = Array.isArray(host?.disks) ? host.disks : [];
  const diskFreeMb = Object.fromEntries(
    disks.flatMap((entry) => {
      const disk = record(entry);
      const free = count(disk?.freeBytes);
      return typeof disk?.mount === "string" && free !== undefined
        ? [[disk.mount, Math.floor(free / MB)] as const]
        : [];
    }),
  );
  const learned = Object.entries(record(content.agentCostMb) ?? {}).filter(
    (entry): entry is [string, number] =>
      typeof entry[1] === "number" && Number.isInteger(entry[1]) && entry[1] > 0,
  );
  return {
    environmentId,
    availableMb,
    ...(totalBytes !== undefined
      ? { totalMb: Math.floor(totalBytes / MB) }
      : totalGb !== undefined
        ? { totalMb: Math.floor(totalGb * 1000) }
        : {}),
    ...(typeof pressure === "string" ? { pressure } : {}),
    ...(labels.length > 0 || Array.isArray(facts) ? { labels } : {}),
    ...(sampledAt === undefined ? {} : { sampledAt }),
    ...(cpuPercent === undefined ? {} : { cpuPercent }),
    ...(learned.length === 0 ? {} : { learnedCostMb: Object.fromEntries(learned) }),
    ...capacityTier,
    ...(Object.keys(diskFreeMb).length === 0 ? {} : { diskFreeMb }),
    ...(fileCacheMb === undefined ? {} : { fileCacheMb: Math.floor(fileCacheMb) }),
  };
}

const handleMemory = Effect.fn("FillerDelegate.handleMemory")(function* (
  auth: Auth,
  world: Pick<FillerWorld, "parent">,
  readMemory: MemoryReader,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const denied = yield* admitCaller(auth, request, AuthOrchestrationReadScope);
  if (denied !== null) return denied;
  const params = new URL(request.url, "http://local.invalid").searchParams;
  const threadId = decodeThreadId(params.get("parentThreadId"));
  if (Option.isNone(threadId))
    return HttpServerResponse.text("parentThreadId is required", { status: 400 });
  const environments = [...new Set(params.getAll("environmentId"))];
  if (environments.length === 0 || environments.length > MEMORY_ENVIRONMENTS_MAX) {
    const text = `environmentId is required, at most ${MEMORY_ENVIRONMENTS_MAX}`;
    return HttpServerResponse.text(text, { status: 400 });
  }
  const parent = yield* world.parent(threadId.value);
  if (parent === null) return json(404, { state: "refused", code: "parent_missing" });
  const read = timedMemoryRead(readMemory);
  const machines = yield* Effect.forEach(environments, read, { concurrency: "unbounded" });
  return json(200, { machines });
});

const RoomInput = Schema.Union([
  Schema.Struct({
    action: Schema.Literals(["status", "hold", "release"]),
    /** The linked machine; null: this one. */
    environmentId: Schema.NullOr(EnvironmentId),
  }),
  Schema.Struct({ action: Schema.Literal("stop"), parentThreadId: ThreadId, taskId: NodeId }),
  Schema.Struct({ action: Schema.Literal("first-turn"), parentThreadId: ThreadId, taskId: NodeId }),
  Schema.Struct({
    action: Schema.Literal("continue"),
    parentThreadId: ThreadId,
    taskId: NodeId,
    /** One message per request id, so asking again never sends a second. */
    requestId: RequestId,
    message: Schema.String.check(Schema.isNonEmpty(), Schema.isMaxLength(NOTIFY_TEXT_MAX)),
  }),
]);
const decodeRoom = Schema.decodeUnknownOption(Schema.fromJsonString(RoomInput));

/** Asks this machine (null) or a linked one. */
type AskRoom = (
  environmentId: EnvironmentId | null,
  ask: MachineRoom.MachineRoomAsk,
) => Effect.Effect<MachineRoom.MachineRoomAnswer>;

/**
 * One message into the stopped child's thread, as its parent: `t3_thread_send` records it as a new task of the parent
 * (`taskId`), so its result reaches the parent as the first task's would have.
 */
const continueChild = Effect.fn("FillerDelegate.continueChild")(function* (
  threads: Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadRecords">,
  parent: FillerParent,
  child: { readonly environmentId: EnvironmentId | null; readonly threadId: string },
  input: { readonly requestId: string; readonly message: string },
) {
  const mcp = server;
  if (mcp === undefined) return refused("not_ready", "this server's MCP tools are not ready yet");
  // The run the record would take (followUpOwnerRun): refused there, the message would already be sent.
  const takes = yield* threads.getThreadRecords(parent.threadId, ["runs"]).pipe(
    Effect.flatMap(({ runs }) => {
      const run = followUpOwnerRun(runs);
      if (run === null) return Effect.succeed(false);
      return isActiveRun(run) ? Effect.succeed(true) : FillerParentRun.takesStart(threads, run);
    }),
    Effect.option,
  );
  if (Option.isNone(takes)) return refused("orchestration_error", "the parent could not be read");
  if (!takes.value)
    return refused("parent_not_active", "the parent has no run the child can report to");
  const scope = yield* parentScope(parent);
  return yield* mcp
    .callTool({
      name: "t3_thread_send",
      arguments: {
        ...(child.environmentId === null ? {} : { environmentId: child.environmentId }),
        threadId: child.threadId,
        message: input.message,
        mode: "queue",
        clientRequestId: input.requestId,
      },
    })
    .pipe(
      Effect.map(startAnswerOf),
      // The parent is between turns more often than not: its ended run does, and its queued one is not waited for.
      Effect.provideService(FillerParentRun.FillerStart, parent.threadId),
      Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
      Effect.provideService(McpSchema.McpServerClient, serverClient),
      Effect.catchCause(() =>
        Effect.succeed(refused("orchestration_error", "the message could not be sent")),
      ),
    );
});

const handleRoom = Effect.fn("FillerDelegate.handleRoom")(function* (
  auth: Auth,
  world: Pick<FillerWorld, "parent"> & ParentWakes,
  threads: Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadRecords">,
  ask: AskRoom,
) {
  const request = yield* HttpServerRequest.HttpServerRequest;
  const denied = yield* admitCaller(auth, request, AuthOrchestrationOperateScope);
  if (denied !== null) return denied;
  const decoded = Option.flatMap(yield* request.text.pipe(Effect.option), decodeRoom);
  if (Option.isNone(decoded)) {
    return json(400, {
      state: "refused",
      code: "bad_request",
      message:
        "body must be { action: status | hold | release, environmentId }, { action: stop | first-turn, parentThreadId, taskId } or { action: continue, parentThreadId, taskId, requestId, message }",
    });
  }
  const input = decoded.value;
  if (!("taskId" in input)) {
    return json(200, yield* ask(input.environmentId, { action: input.action }));
  }
  const parent = yield* world.parent(input.parentThreadId);
  if (parent === null) return json(404, { state: "refused", code: "parent_missing" });
  const records = yield* threads
    .getThreadRecords(parent.threadId, ["subagents"], { subagentIds: [input.taskId] })
    .pipe(Effect.option);
  if (Option.isNone(records)) return HttpServerResponse.text("Unavailable", { status: 503 });
  const task = records.value.subagents.find(
    (candidate) => candidate.id === input.taskId && candidate.origin === "app_owned",
  );
  const threadId = task?.remoteChild?.threadId ?? task?.childThreadId;
  if (task === undefined || threadId == null) {
    return json(404, { state: "refused", code: "not_found" });
  }
  const environment = task.remoteChild?.environmentId ?? null;
  if (input.action === "first-turn") {
    return json(
      200,
      task.status === "failed"
        ? yield* ask(environment, { action: "first-turn", threadId })
        : { state: "refused" },
    );
  }
  if (input.action === "stop") {
    return json(
      200,
      task.result === null
        ? yield* ask(environment, { action: "stop", threadId })
        : { state: "not_running" },
    );
  }
  // Before its first task has its result the message would run there with no task here following it.
  if (task.result === null) return json(409, { state: "refused", code: "still_ending" });
  const answer =
    settledRefusal(parent) ??
    (yield* askAsParent(
      world,
      parent,
      // No turn of the parent. Its own id: the notice of the stop may have this request's.
      {
        requestId: `continue:${input.requestId}`,
        text: wakeTextFor("a stopped job"),
        silent: true,
      },
      () => continueChild(threads, parent, { environmentId: environment, threadId }, input),
      Effect.succeed,
    ));
  return answer.type === "started"
    ? json(200, { state: "continued", taskId: answer.taskId })
    : json(409, { state: "refused", code: answer.code, message: answer.message });
});

const ENDED_RUNS: ReadonlySet<string> = new Set([
  "completed",
  "failed",
  "cancelled",
  "interrupted",
  "rolled_back",
]);

const heldRunId = (run: { readonly id: RunId; readonly status: string } | undefined) =>
  run?.status === "preparing" ? run.id : null;

const wakeMessagePrefix = (threadId: ThreadId) => `message:slot-filler:${threadId}:`;

/** A wake's ids: one per request and window, with a suffix for a start's later wakes. */
const wakeIds = (
  parent: FillerParent,
  requestId: string,
  window: number,
  nth: number,
  silent = false,
) => {
  const key = `${requestId}:${window}${nth === 0 ? "" : `:again-${nth}`}`;
  return {
    commandId: CommandId.make(`slot-filler:wake:${parent.threadId}:${key}`),
    messageId: MessageId.make(
      silent
        ? `message:slot-filler-start:${parent.threadId}:${key}`
        : `${wakeMessagePrefix(parent.threadId)}${key}`,
    ),
  };
};

/** One message to the parent through the slot gate; null: no slot, not sent. */
const sendWake = Effect.fn("FillerDelegate.sendWake")(function* (
  threads: Pick<ThreadManagement.ThreadManagementService["Service"], "dispatch">,
  gate: Option.Option<SlotGate.SlotGate["Service"]>,
  parent: FillerParent,
  ids: ReturnType<typeof wakeIds>,
  text: string,
  mode: "queue_after_active" | "defer_start",
) {
  const slot = yield* admitSend(gate, {
    callerThreadId: parent.threadId,
    threadId: parent.threadId,
    instanceId: parent.providerInstanceId,
    keepsHeld: true,
  });
  if (slot.type === "refuse") return null;
  return yield* threads.dispatch({
    type: "message.dispatch",
    ...ids,
    threadId: parent.threadId,
    text,
    attachments: [],
    dispatchMode: { type: mode },
    createdBy: "agent",
    creationSource: "server",
  });
});

type Threads = Pick<
  ThreadManagement.ThreadManagementService["Service"],
  "getThreadShell" | "getThreadRecords" | "dispatch"
>;

/** The held wakes a start of this process still needs: the message id while it is sent, then its run's id. */
type InUse = Set<MessageId | RunId>;

/** Runs `effect`; when it fails (the store is down), keeps trying it beside the caller. */
const keepTrying = <E>(effect: Effect.Effect<void, E>, threadId: ThreadId) =>
  effect.pipe(
    Effect.catchCause((cause) =>
      Effect.logWarning("slot filler: a woken run may still be held", { threadId, cause }).pipe(
        Effect.andThen(
          effect.pipe(
            Effect.sandbox,
            // oxlint-disable-next-line t3code/no-unbounded-retry -- never gives up by design: it runs beside the server until the store answers.
            Effect.retry(Schedule.spaced("10 seconds")),
            Effect.interruptible,
            Effect.forkDetach,
          ),
        ),
        Effect.asVoid,
      ),
    ),
  );

/** Lets a held run take its turn. One T3 refuses to release (the parent's account was switched off) is ended instead,
 * so it never stays held. */
const letGo = (threads: Threads, inUse: InUse, threadId: ThreadId, runId: RunId) =>
  threads
    .dispatch({
      type: "prepared-run.release",
      commandId: CommandId.make(`slot-filler:release:${runId}`),
      threadId,
      runId,
    })
    .pipe(
      Effect.catchCause((cause) =>
        Effect.gen(function* () {
          const { runs } = yield* threads.getThreadRecords(threadId, ["runs"], {
            runIds: [runId],
          });
          if (heldRunId(runs.find((run) => run.id === runId)) === null) return;
          yield* threads.dispatch({
            type: "prepared-run.fail",
            commandId: CommandId.make(`slot-filler:release-failed:${runId}`),
            threadId,
            runId,
            failure: makeProviderFailure({
              cause,
              message: "The slot filler's wake could not start its turn.",
              class: "validation_error",
              retryable: false,
            }),
          });
        }),
      ),
      Effect.andThen(Effect.sync(() => void inUse.delete(runId))),
      (effect) => keepTrying(effect, threadId),
    );

/**
 * Lets go of this thread's held wakes that no start of this process uses: one a restart left (an automatic update keeps
 * every `preparing` run, then only prepares worktrees again), or one whose dispatch failed after it was stored. T3's
 * own held runs have a workspacePreparation and are left alone.
 */
const letGoLeftHeld = (threads: Threads, inUse: InUse, threadId: ThreadId) =>
  threads.getThreadRecords(threadId, ["runs"]).pipe(
    Effect.flatMap(({ runs }) =>
      Effect.forEach(
        runs.filter(
          (run) =>
            heldRunId(run) !== null &&
            run.workspacePreparation === undefined &&
            (run.userMessageId.startsWith(wakeMessagePrefix(threadId)) ||
              run.userMessageId.startsWith(`message:slot-filler-start:${threadId}:`)) &&
            !inUse.has(run.userMessageId) &&
            !inUse.has(run.id),
        ),
        (run) => letGo(threads, inUse, threadId, run.id),
        { discard: true },
      ),
    ),
    (effect) => keepTrying(effect, threadId),
  );

/** Notify messages: sent through the slot gate, or held until a slot frees (`heldMessages.ts`). */
type Notifies = HeldMessages.HeldMessages["Service"];

/** The route's world: this server's delegate_task, its thread store, the slot gate for the wake. */
const makeWorld = (
  sql: SqlClient.SqlClient,
  threads: Threads,
  receipts: Pick<CommandReceiptStore.CommandReceiptStoreV2["Service"], "getByCommandId">,
  gate: Option.Option<SlotGate.SlotGate["Service"]>,
  inUse: InUse,
  notifies: Notifies,
): FillerWorld => ({
  // A start goes on after a failed read ("unread"): it goes through delegate_task, whose own replay still holds.
  existing: Effect.fn("FillerDelegate.existing")(
    function* (parentThreadId: ThreadId, requestId: string) {
      const commands = fillerCommands(parentThreadId, requestId);
      const { subagents } = yield* threads.getThreadRecords(parentThreadId, ["subagents"], {
        subagentIds: commands.map(({ taskId }) => taskId),
      });
      for (const { taskId } of commands) {
        const found = subagents.find((t) => t.id === taskId && t.origin === "app_owned");
        if (found !== undefined) {
          return {
            type: "started",
            taskId: found.id,
            childThreadId: found.childThreadId,
            ...selectionOfSubagent(found),
          } as const;
        }
      }
      for (const { commandId } of commands) {
        const receipt = yield* receipts.getByCommandId(commandId);
        if (Option.isSome(receipt) && receipt.value.status === "rejected") {
          return { type: "rejected" } as const;
        }
      }
      return { type: "none" } as const;
    },
    // The records read fails for a thread that does not exist too, and that one has no task: its shell tells.
    (effect, parentThreadId) =>
      effect.pipe(
        Effect.catch(() =>
          threads.getThreadShell(parentThreadId).pipe(
            Effect.map((shell): Existing => ({ type: shell === null ? "none" : "unread" })),
            Effect.orElseSucceed((): Existing => ({ type: "unread" })),
          ),
        ),
      ),
  ),
  parent: (threadId) =>
    threads.getThreadShell(threadId).pipe(
      Effect.flatMap((shell) =>
        shell === null || shell.deletedAt !== null || shell.archivedAt !== null
          ? Effect.succeed(null)
          : parentSettlement(sql, shell).pipe(
              Effect.orElseSucceed(() => "unknown" as const),
              Effect.map((settlement) => ({
                threadId,
                providerInstanceId: ProviderInstanceId.make(shell.providerInstanceId),
                settlement,
              })),
            ),
      ),
      Effect.orElseSucceed(() => null),
    ),
  delegate: Effect.fn("FillerDelegate.delegate")(function* (
    parent: FillerParent,
    task: OrchestratorMcpDelegateTaskInput,
  ) {
    const mcp = server;
    if (mcp === undefined) {
      return refused("orchestration_error", "this server's MCP tools are not ready yet");
    }
    const scope = yield* parentScope(parent);
    const answer = yield* mcp
      .callTool({
        name: "delegate_task",
        arguments: encodeDelegate(task) as Record<string, unknown>,
      })
      .pipe(
        Effect.map(startAnswerOf),
        Effect.catch((error) =>
          Effect.succeed(
            refused(
              "orchestration_error",
              `delegate_task failed: ${String((error as { message?: unknown }).message ?? error)}`,
            ),
          ),
        ),
        Effect.provideService(
          FillerParentRun.FillerStart,
          remoteTarget(scope, task.target?.environmentId) === undefined ? true : parent.threadId,
        ),
        Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
        Effect.provideService(McpSchema.McpServerClient, serverClient),
      );
    if (
      answer.type !== "started" ||
      !isNodeId(answer.taskId) ||
      (answer.providerInstanceId !== undefined &&
        answer.driverKind !== undefined &&
        answer.model !== undefined &&
        answer.options !== undefined)
    ) {
      return answer;
    }
    // Fill any resolved selection fields omitted by delegate_task (e.g. driverKind, or remote task options)
    // from the parent's recorded subagent projection; keep delegate_task's own values when both are present.
    return yield* threads
      .getThreadRecords(parent.threadId, ["subagents"], { subagentIds: [answer.taskId] })
      .pipe(
        Effect.map(({ subagents }): StartAnswer => {
          const found = subagents.find((t) => t.id === answer.taskId && t.origin === "app_owned");
          if (found === undefined) return answer;
          return { ...selectionOfSubagent(found), ...answer };
        }),
        Effect.orElseSucceed((): StartAnswer => answer),
      );
  }),
  wake: Effect.fn("FillerDelegate.wake")(
    function* (parent: FillerParent, requestId: string, text: string) {
      const window = Math.floor((yield* Clock.currentTimeMillis) / WAKE_WINDOW_MS);
      const ids = wakeIds(parent, requestId, window, 0);
      // Sent already, under its own command id or a fresh one after T3 rejected those before?
      let nth = 0;
      for (; nth <= WorkerWakeSlots.RESENDS_MAX; nth++) {
        const sent = yield* receipts.getByCommandId(WorkerWakeSlots.resendId(ids.commandId, nth));
        if (Option.isNone(sent)) break;
        if (sent.value.status !== "rejected") return "sent";
      }
      // Every id rejected: it can never send, so its sender is told (one still held is dropped at its next try).
      if (nth > WorkerWakeSlots.RESENDS_MAX) return "failed";
      // The holder asks the slot gate (keeping the run's slot), else keeps it in its file. Asked again: held once.
      const outcome = yield* notifies.send({
        type: "message.dispatch",
        ...ids,
        threadId: parent.threadId,
        text,
        attachments: [],
        dispatchMode: { type: "queue_after_active" },
        createdBy: "agent",
        creationSource: "server",
      });
      if (outcome.type === "sent" || outcome.type === "held") return outcome.type;
      if (outcome.type === "send_failed")
        yield* Effect.logWarning("sending a notify message failed; its sender was told", {
          threadId: parent.threadId,
          commandId: ids.commandId,
          cause: outcome.cause,
        });
      return "failed";
    },
    Effect.orElseSucceed(() => "failed" as const),
  ),
  wakeForStart: Effect.fn("FillerDelegate.wakeForStart")(
    function* (parent: FillerParent, requestId: string, text: string, silent: boolean) {
      const window = Math.floor((yield* Clock.currentTimeMillis) / WAKE_WINDOW_MS);
      const { thread, runs } = yield* threads.getThreadRecords(parent.threadId, ["runs"]);
      // A wake of the window before that still queues or runs is this start's wake: no second one beside it.
      for (let nth = 0; nth < START_WAKES_MAX; nth += 1) {
        const { messageId } = wakeIds(parent, requestId, window - 1, nth, silent);
        const legacy = wakeIds(parent, requestId, window - 1, nth).messageId;
        const run = runs.find(
          (candidate) =>
            candidate.userMessageId === messageId || candidate.userMessageId === legacy,
        );
        if (run !== undefined && !ENDED_RUNS.has(run.status)) {
          return { type: "awake", heldRunId: null } as const;
        }
      }
      for (let nth = 0; nth < START_WAKES_MAX; nth += 1) {
        const ids = wakeIds(parent, requestId, window, nth, silent);
        const sent = yield* receipts.getByCommandId(ids.commandId);
        if (Option.isSome(sent)) {
          // Rejected: that id can never send. Ended (or ended by a restart) with no child: the next wake may go.
          if (sent.value.status === "rejected") continue;
          const run = runs.find((candidate) => candidate.userMessageId === ids.messageId);
          if (run !== undefined && ENDED_RUNS.has(run.status)) continue;
          return { type: "awake", heldRunId: null } as const;
        }
        // The same request, asked twice at once: the other call is sending this wake, and lets its run go.
        if (inUse.has(ids.messageId)) return { type: "awake", heldRunId: null } as const;
        // A deferred start must never bypass worktree preparation. Retry after it finishes.
        const needsWorktree =
          thread.worktreePath === null &&
          runs.some(
            (run) => run.startedAt === null && run.workspacePreparation?.type === "worktree",
          );
        if (silent && needsWorktree) return { type: "limit" } as const;
        const holds = silent || (!needsWorktree && runs.some((run) => run.startedAt !== null));
        inUse.add(ids.messageId);
        const given = yield* sendWake(
          threads,
          gate,
          parent,
          ids,
          text,
          holds ? "defer_start" : "queue_after_active",
        ).pipe(
          // It can fail after the run was stored; the caller then has no run to release.
          Effect.onError(() => {
            inUse.delete(ids.messageId);
            return letGoLeftHeld(threads, inUse, parent.threadId);
          }),
        );
        // Read from the dispatch's own events: no second read that could fail and leave the run held. A replayed
        // dispatch was sent by another call, which lets its run go.
        const run =
          given === null || given.replayed === true
            ? undefined
            : given.storedEvents
                .flatMap(({ event }) =>
                  event.type === "run.created" || event.type === "run.updated"
                    ? [event.payload]
                    : [],
                )
                .findLast((candidate) => candidate.userMessageId === ids.messageId);
        const mine = heldRunId(run);
        if (mine !== null) inUse.add(mine);
        inUse.delete(ids.messageId);
        if (given === null) return { type: "no_slot" } as const;
        return { type: "awake", heldRunId: mine } as const;
      }
      return { type: "limit" } as const;
    },
    Effect.orElseSucceed((): StartWake => ({ type: "no_slot" })),
  ),
  release: (parent, runId) => letGo(threads, inUse, parent.threadId, runId),
  pause: Effect.sleep(Duration.seconds(2)),
});

type MemoryReader = (environment: string) => Effect.Effect<MachineMemory>;

/** A reader whose answer carries how long it took (`readMs`), so the filler can measure its links. */
export const timedMemoryRead =
  (read: MemoryReader): MemoryReader =>
  (environment) =>
    read(environment).pipe(
      Effect.timed,
      Effect.map(([took, machine]) => ({
        ...machine,
        readMs: Math.round(Duration.toMillis(took)),
      })),
    );

/**
 * A linked machine's memory: its `t3_environment_read`, asked over the link as read-only. Not through this server's own
 * tool, which loads the whole parent thread again for each machine (about 1 s each on a busy server, issue 3004).
 */
const readMemory = (peers: PeerMcpClient.PeerMcpClient["Service"]): MemoryReader =>
  Effect.fn("readMemory")(function* (environment: string) {
    return yield* peers
      .call({
        environmentId: EnvironmentId.make(environment),
        tool: "t3_environment_read",
        arguments: {},
        limits: McpInvocationContext.clientModeCeiling(undefined),
        success: Schema.Unknown,
      })
      .pipe(
        Effect.map((answer) => memoryOf(environment, { content: [], structuredContent: answer })),
        Effect.catch((failure) =>
          Effect.succeed<MachineMemory>({
            environmentId: environment,
            error: (failure.message || "no answer").slice(0, 300),
          }),
        ),
        Effect.timeoutOption(MEMORY_READ_TIMEOUT),
        Effect.map(
          Option.getOrElse((): MachineMemory => ({
            environmentId: environment,
            error: `no answer in ${Duration.format(MEMORY_READ_TIMEOUT)}`,
          })),
        ),
        Effect.catchCause(() =>
          Effect.succeed<MachineMemory>({ environmentId: environment, error: "the read failed" }),
        ),
      );
  });

/**
 * The links as the memory reads use them: what a call says about its link is written beside the answer, not before it.
 * The write waits its turn at the database (0.6 s, up to 1.2 s on a busy server), which cost a machine that had already
 * answered its 3 s (issue 3004).
 */
export const layerMemoryLinks = Layer.effect(
  PeerLinks.PeerLinks,
  Effect.map(PeerLinks.PeerLinks, (links) => ({
    ...links,
    recordOutcome: (environment, outcome) =>
      links.recordOutcome(environment, outcome).pipe(Effect.forkDetach, Effect.asVoid),
  })),
);

/** The routes, given the receipt store, the gate and the held messages (tests give fakes). */
export const layerRoutes = Layer.unwrap(
  Effect.gen(function* () {
    const auth = yield* EnvironmentAuth.EnvironmentAuth;
    const threads = yield* ThreadManagement.ThreadManagementService;
    const receipts = yield* CommandReceiptStore.CommandReceiptStoreV2;
    const shells = yield* ActiveRunShells.ActiveRunShells;
    const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
    const links = yield* PeerLinks.PeerLinks;
    const peers = yield* PeerMcpClient.PeerMcpClient;
    const projections = yield* ProjectionStore.ProjectionStoreV2;
    const inUse: InUse = new Set();
    const notifies = yield* HeldMessages.HeldMessages;
    const sql = yield* SqlClient.SqlClient;
    const world = makeWorld(sql, threads, receipts, gate, inUse, notifies);
    const admission = yield* WorkAdmission;
    const heldFromBoot = admission.heldFromBoot;
    const roomHere = MachineRoom.makeMachineRoom({ gate: admission, projections, threads });
    const roomThere = MachineRoom.askLinked(links, yield* HttpClient.HttpClient);
    const askRoom: AskRoom = (environment, ask) =>
      environment === null || environment === environmentId
        ? roomHere(ask)
        : roomThere(environment, ask);
    // Issue 1824: a person's tap on a refused guard command wakes its thread through this notify.
    const guardApprovals = yield* GuardApprovalsRoutes.makeLayer({
      projectTitles: yield* makeProjectTitles,
      auth,
      threads,
      settings: yield* ServerSettingsService,
      textMax: NOTIFY_TEXT_MAX,
      sweep: !heldFromBoot,
      notify: guardApprovalsNotify(world),
    });
    // Once the server is active: after T3's recovery and its start of the work an update held, and never in an update's
    // trial that can still roll back. `serve --hold-work` starts nothing.
    if (!heldFromBoot) {
      yield* forkParked(
        projections.getRecoveryThreadIds("runtime").pipe(
          Effect.tapError((cause) =>
            Effect.logWarning("slot filler: could not look for held wakes", { cause }),
          ),
          // oxlint-disable-next-line t3code/no-unbounded-retry -- never gives up by design: it runs beside the server until the store answers.
          Effect.retry(Schedule.spaced("10 seconds")),
          Effect.flatMap((threadIds) =>
            Effect.forEach(threadIds, (threadId) => letGoLeftHeld(threads, inUse, threadId), {
              discard: true,
            }),
          ),
        ),
      );
    }
    return Layer.mergeAll(
      HttpRouter.add("POST", FILLER_DELEGATE_PATH, handleStart(auth, world)),
      HttpRouter.add("GET", FILLER_DELEGATE_PATH, handleList(sql, auth, shells, threads)),
      HttpRouter.add("POST", FILLER_NOTIFY_PATH, handleNotify(auth, world)),
      HttpRouter.add("GET", FILLER_LINKS_PATH, handleLinks(auth, links)),
      HttpRouter.add("GET", FILLER_MEMORY_PATH, handleMemory(auth, world, readMemory(peers))),
      HttpRouter.add("POST", FILLER_ROOM_PATH, handleRoom(auth, world, threads, askRoom)),
      guardApprovals,
    );
  }),
).pipe(Layer.provide(ActiveRunShells.layer));

/** The routes in the server's routes (fork/forkLayers.ts). */
export const layer = layerRoutes.pipe(
  Layer.provide(
    // The server's one gate and receipt store: layers memoize by reference.
    Layer.mergeAll(
      SlotGate.layer,
      CommandReceiptStore.layerFromApplicationReceipts,
      ProjectionStore.layer,
      PeerMcpClient.layer.pipe(Layer.provide(layerMemoryLinks)),
    ),
  ),
);
