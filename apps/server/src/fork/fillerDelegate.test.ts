// Fork: the slot filler's route. The start's steps with a fake world (wake once, ask again, never two
// children), and both routes mounted in the real router with a fake session check, thread store and MCP server.
import { describe, expect, it } from "@effect/vitest";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import * as NodeServices from "@effect/platform-node/NodeServices";
import {
  EnvironmentId,
  CommandId,
  EventId,
  MessageId,
  NodeId,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2Run,
  type OrchestrationV2ServerCommand,
  type OrchestratorMcpDelegateTaskInput,
  OrchestratorMcpFailure,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  RunId,
  RuntimeRequestId,
  ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Scope from "effect/Scope";
import { McpSchema, McpServer, Tool, Toolkit } from "effect/ai";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as SqlClient from "effect/sql/SqlClient";
import * as TestClock from "effect/testing/TestClock";
import { HttpClient, HttpClientRequest, HttpRouter, HttpServerRequest } from "effect/http";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as ServerConfig from "../config.ts";
import * as ServerHttp from "../http.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import { isActiveRun } from "../orchestration-v2/CommandPolicy.ts";
import * as DelegatedTaskQuestionReactor from "../orchestration-v2/DelegatedTaskQuestionReactor.ts";
import * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProjectStore from "../orchestration-v2/ProjectStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ProviderRuntimeRecovery from "../orchestration-v2/ProviderRuntimeRecoveryService.ts";
import * as McpToolkitSupport from "../../testkit/McpToolkitSupport.ts";
import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as PeerMcpClient from "../peer/PeerMcpClient.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as McpHttpServer from "../mcp/McpHttpServer.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccess from "../mcp/McpToolAccess.ts";
import { OrchestratorToolkit } from "../mcp/toolkits/orchestrator/tools.ts";
import { ServerActivation } from "../serverActivation.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import { Waits } from "../waits/WaitWorker.ts";
import * as WorkAdmission from "../workAdmission.ts";
import * as FillerDelegate from "./fillerDelegate.ts";
import * as HeldMessages from "./heldMessages.ts";
import * as WorkerWakeSlots from "./workerWakeSlots.ts";

const parentId = ThreadId.make("thread:filler-parent");
const parent = { threadId: parentId, providerInstanceId: ProviderInstanceId.make("claudeAgent") };
const task = { task: "Read the brief.", title: "writer one" } as OrchestratorMcpDelegateTaskInput;
const input = { parentThreadId: parentId, requestId: "item-1:1", task };

/**
 * A fake world: `answers` in order (the last repeats), what it was asked, the wakes sent. `existing` answers the
 * look-ups in order (the last repeats); none by default.
 */
const world = (
  answers: ReadonlyArray<FillerDelegate.StartAnswer>,
  options: {
    readonly parentGone?: boolean;
    readonly wake?: "sent" | "held" | "failed";
    /** The start's wakes in order (the last repeats); one held run by default. */
    readonly startWakes?: ReadonlyArray<FillerDelegate.StartWake>;
    readonly existing?: ReadonlyArray<FillerDelegate.Existing>;
  } = {},
) => {
  const asked: Array<OrchestratorMcpDelegateTaskInput> = [];
  const wakes: Array<string> = [];
  const lookups: Array<string> = [];
  /** What a start did, in order: "wake", "ask", "release <run>". */
  const steps: Array<string> = [];
  const value: FillerDelegate.FillerWorld = {
    existing: (_parent, requestId) =>
      Effect.sync(() => {
        lookups.push(requestId);
        const list = options.existing ?? [{ type: "none" }];
        return list[Math.min(lookups.length - 1, list.length - 1)]!;
      }),
    parent: () => Effect.succeed(options.parentGone === true ? null : parent),
    delegate: (_parent, given) =>
      Effect.sync(() => {
        asked.push(given);
        steps.push("ask");
        return answers[Math.min(asked.length - 1, answers.length - 1)]!;
      }),
    wake: (_parent, requestId, text) =>
      Effect.sync(() => {
        wakes.push(`${requestId}: ${text}`);
        return options.wake ?? "sent";
      }),
    wakeForStart: (_parent, requestId, text) =>
      Effect.sync(() => {
        const list = options.startWakes ?? [{ type: "awake", heldRunId: held }];
        wakes.push(`${requestId}: ${text}`);
        steps.push("wake");
        return list[Math.min(wakes.length - 1, list.length - 1)]!;
      }),
    release: (_parent, runId) => Effect.sync(() => void steps.push(`release ${runId}`)),
    pause: Effect.void,
  };
  return { value, asked, wakes, lookups, steps };
};
const held = RunId.make("run:held");
const started = { type: "started", taskId: "task-1", childThreadId: "thread:child" } as const;
const idle = { type: "refused", code: "parent_not_active", message: "no run" } as const;
const full = { type: "refused", code: "slots_full", message: "10 of 10" } as const;

describe("a slot filler start", () => {
  it.effect("starts at once as the parent, async, under the caller's request id; no wake", () =>
    Effect.gen(function* () {
      const w = world([started]);
      expect(yield* FillerDelegate.runFillerStart(w.value, input)).toEqual(started);
      expect(w.asked).toEqual([{ ...task, mode: "async", clientRequestId: "item-1:1" }]);
      expect(w.wakes).toEqual([]);
    }),
  );

  it.effect("an idle parent's woken run is held until the child is in, then let go", () =>
    Effect.gen(function* () {
      const w = world([idle, started]);
      expect(yield* FillerDelegate.runFillerStart(w.value, input)).toEqual(started);
      expect(w.steps).toEqual(["ask", "wake", "ask", "release run:held"]);
      // Every try is the same request: the server returns one task for it, never two.
      expect(new Set(w.asked.map((a) => a.clientRequestId))).toEqual(new Set(["item-1:1"]));
      // The message goes out before the start, so it does not say the child has started.
      expect(w.wakes).toEqual([
        'item-1:1: [slot filler] About to start "writer one" as your child; its result will follow. Nothing to do now.',
      ]);
    }),
  );

  it.effect("a refusal, a crash or a caller that hangs up still lets the held run go", () =>
    Effect.gen(function* () {
      const refusedThere = world([idle, full]);
      expect(yield* FillerDelegate.runFillerStart(refusedThere.value, input)).toEqual(full);
      expect(refusedThere.steps.at(-1)).toBe("release run:held");
      for (const end of [Effect.die("crash"), Effect.interrupt]) {
        const w = world([idle]);
        const delegate: typeof w.value.delegate = (given, what) =>
          w.asked.length === 0 ? w.value.delegate(given, what) : end;
        const exit = yield* Effect.exit(
          FillerDelegate.runFillerStart({ ...w.value, delegate }, input),
        );
        expect(exit._tag).toBe("Failure");
        expect(w.steps).toEqual(["ask", "wake", "release run:held"]);
      }
    }),
  );

  it.effect("a wake queued behind another run: asked again until its run shows, or refused", () =>
    Effect.gen(function* () {
      const queued = { startWakes: [{ type: "awake", heldRunId: null }] } as const;
      const late = world([idle, idle, idle, started], queued);
      expect(yield* FillerDelegate.runFillerStart(late.value, input)).toEqual(started);
      expect(late.asked).toHaveLength(4);
      const never = world([idle], queued);
      const given = { ...input, wake: "  hello  " };
      expect(yield* FillerDelegate.runFillerStart(never.value, given)).toEqual(idle);
      expect(never.asked).toHaveLength(1 + FillerDelegate.PARENT_RUN_TRIES);
      expect(new Set(never.wakes)).toEqual(new Set(["item-1:1: hello"]));
      // A start that got in behind its refusal ends the tries: no further wake for it.
      const hidden = world([idle], { ...queued, existing: [{ type: "none" }, started] });
      expect(yield* FillerDelegate.runFillerStart(hidden.value, input)).toEqual(started);
      expect(hidden.wakes).toHaveLength(1);
      // Also one that got in during the pause.
      const during = world([idle], queued);
      let paused = false;
      const value: FillerDelegate.FillerWorld = {
        ...during.value,
        pause: Effect.sync(() => void (paused = true)),
        existing: () => Effect.sync(() => (paused ? started : { type: "none" as const })),
      };
      expect(yield* FillerDelegate.runFillerStart(value, input)).toEqual(started);
      expect(during.wakes).toHaveLength(1);
    }),
  );

  it.effect("no slot to wake the parent, or its wakes used up: refused, nothing asked again", () =>
    Effect.gen(function* () {
      const noSlot = world([idle], { startWakes: [{ type: "no_slot" }] });
      const answer = yield* FillerDelegate.runFillerStart(noSlot.value, input);
      expect(answer.type === "refused" && answer.code).toBe("slots_full");
      expect(noSlot.steps).toEqual(["ask", "wake"]);
      const limit = world([idle], { startWakes: [{ type: "limit" }] });
      expect(yield* FillerDelegate.runFillerStart(limit.value, input)).toEqual(idle);
      expect(limit.steps).toEqual(["ask", "wake"]);
    }),
  );

  it.effect("another refusal (slots, usage, policy) is passed on as is, with no wake", () =>
    Effect.gen(function* () {
      const w = world([full]);
      expect(yield* FillerDelegate.runFillerStart(w.value, input)).toEqual(full);
      expect(w.wakes).toEqual([]);
    }),
  );

  it.effect(
    "a retry whose task started: that task, before the parent or any refusal is checked",
    () =>
      Effect.gen(function* () {
        // The lost-answer case: the parent has no run by now, and delegate_task would refuse.
        const w = world([idle], { existing: [started], parentGone: true });
        expect(yield* FillerDelegate.runFillerStart(w.value, input)).toEqual(started);
        expect(w.asked).toEqual([]);
        expect(w.wakes).toEqual([]);
      }),
  );

  it.effect("a request id refused for good at its dispatch: request_rejected, nothing asked", () =>
    Effect.gen(function* () {
      const w = world([started], { existing: [{ type: "rejected" }] });
      const answer = yield* FillerDelegate.runFillerStart(w.value, input);
      expect(answer.type === "refused" && answer.code).toBe("request_rejected");
      expect(w.asked).toEqual([]);
    }),
  );

  it.effect("a refusal after the dispatch does not hide the start it made", () =>
    Effect.gen(function* () {
      const lost = {
        type: "refused",
        code: "orchestration_error",
        message: "no projection",
      } as const;
      const w = world([lost], { existing: [{ type: "none" }, started] });
      expect(yield* FillerDelegate.runFillerStart(w.value, input)).toEqual(started);
      expect(w.lookups).toEqual(["item-1:1", "item-1:1"]);
    }),
  );

  it.effect("a look-up only: the started task or not_found, nothing asked and no wake", () =>
    Effect.gen(function* () {
      const lookup = { ...input, lookupOnly: true };
      const none = world([started], { parentGone: true });
      const answer = yield* FillerDelegate.runFillerStart(none.value, lookup);
      expect(answer.type === "refused" && answer.code).toBe("not_found");
      expect(none.asked).toEqual([]);
      expect(none.wakes).toEqual([]);
      const found = world([idle], { existing: [started] });
      expect(yield* FillerDelegate.runFillerStart(found.value, lookup)).toEqual(started);
      expect(found.asked).toEqual([]);
    }),
  );

  it.effect("a gone parent: nothing asked", () =>
    Effect.gen(function* () {
      const w = world([started], { parentGone: true });
      const answer = yield* FillerDelegate.runFillerStart(w.value, input);
      expect(answer.type === "refused" && answer.code).toBe("parent_missing");
      expect(w.asked).toEqual([]);
    }),
  );
});

describe("a slot filler message to its parent", () => {
  const note = { parentThreadId: parentId, requestId: "idle-alarm:1", text: "  slots idle: x  " };

  it.effect("sent through the wake, under its request id, trimmed and cut to the limit", () =>
    Effect.gen(function* () {
      const w = world([started]);
      expect(yield* FillerDelegate.runFillerNotify(w.value, note)).toEqual({ type: "sent" });
      const long = "y".repeat(FillerDelegate.NOTIFY_TEXT_MAX + 50);
      yield* FillerDelegate.runFillerNotify(w.value, {
        ...note,
        requestId: "idle-alarm:2",
        text: long,
      });
      expect(w.wakes).toEqual([
        "idle-alarm:1: slots idle: x",
        `idle-alarm:2: ${"y".repeat(FillerDelegate.NOTIFY_TEXT_MAX)}`,
      ]);
      expect(w.asked).toEqual([]);
    }),
  );

  it.effect("no slot: held; a failed send, a gone parent or no text: refused", () =>
    Effect.gen(function* () {
      const full = world([started], { wake: "held" });
      expect(yield* FillerDelegate.runFillerNotify(full.value, note)).toEqual({ type: "held" });
      const failed = world([started], { wake: "failed" });
      const f = yield* FillerDelegate.runFillerNotify(failed.value, note);
      expect(f.type === "refused" && f.code).toBe("orchestration_error");
      const gone = world([started], { parentGone: true });
      const b = yield* FillerDelegate.runFillerNotify(gone.value, note);
      expect(b.type === "refused" && b.code).toBe("parent_missing");
      expect(gone.wakes).toEqual([]);
      const empty = world([started]);
      const c = yield* FillerDelegate.runFillerNotify(empty.value, { ...note, text: "   " });
      expect(c.type === "refused" && c.code).toBe("bad_request");
      expect(empty.wakes).toEqual([]);
    }),
  );

  it.effect("a guard approval's wake: sent, held, gone or failed", () =>
    Effect.gen(function* () {
      const send = (w: ReturnType<typeof world>) =>
        FillerDelegate.guardApprovalsNotify(w.value)(parentId, "guard-approval:x", "approved");
      const sent = world([started]);
      expect(yield* send(sent)).toBe("sent");
      expect(sent.wakes).toEqual(["guard-approval:x: approved"]);
      expect(yield* send(world([started], { wake: "held" }))).toBe("held");
      expect(yield* send(world([started], { parentGone: true }))).toBe("gone");
      expect(yield* send(world([started], { wake: "failed" }))).toBe("failed");
    }),
  );
});

describe("the children list", () => {
  it("keeps the parent's own children, live or not, with their machine", () => {
    const base = {
      title: "t",
      childThreadId: null,
      providerInstanceId: "claudeAgent",
      model: "m",
      startedAt: null,
    };
    expect(
      FillerDelegate.childrenOf([
        { ...base, id: "a", origin: "app_owned", status: "running" },
        { ...base, id: "b", origin: "provider_native", status: "running" },
        {
          ...base,
          id: "c",
          origin: "app_owned",
          status: "completed",
          remoteChild: { environmentId: "env-far" },
        },
      ]).map((c) => [c.taskId, c.live, c.environmentId]),
    ).toEqual([
      ["a", true, null],
      ["c", false, "env-far"],
    ]);
  });
});

/** Sessions: "operate" has both scopes, "reader" only read; anything else is no session. */
const layerFakeAuth = Layer.succeed(EnvironmentAuth.EnvironmentAuth, {
  authenticateHttpRequest: (incoming: HttpServerRequest.HttpServerRequest) => {
    const authorization = incoming.headers.authorization;
    if (authorization === "Bearer operate")
      return Effect.succeed({ scopes: ["orchestration:read", "orchestration:operate"] } as never);
    if (authorization === "Bearer reader")
      return Effect.succeed({ scopes: ["orchestration:read"] } as never);
    return Effect.fail(new EnvironmentAuth.ServerAuthMissingCredentialError({}));
  },
} as unknown as EnvironmentAuth.EnvironmentAuth["Service"]);

interface Store {
  /** null: the parent is gone; else its run (archived: its records stay). */
  shell: { activeRunId: string | null; settled?: boolean; archived?: boolean } | null;
  dispatched: Array<OrchestrationV2ServerCommand>;
  calls: Array<Record<string, unknown>>;
  /** The runs the wakes made; a released one takes a very short turn and is over at once. */
  runs?: Array<{ id: string; status: string; startedAt: string | null; userMessageId: string }>;
  /** The parent's runs before any wake; one finished turn by default. */
  earlier?: ReadonlyArray<Record<string, unknown>>;
  /** T3 refuses to release a held run (the parent's account was switched off). */
  releaseRefused?: boolean;
  /** This many dispatches fail before anything is stored. */
  dispatchFails?: number;
  /** The next wake is stored, then its dispatch fails. */
  wakeFailsLate?: boolean;
  /** Runs inside each delegate_task call, before its answer. */
  during?: Effect.Effect<void>;
  /** delegate_task refuses with this code even under a run. */
  refuse?: string;
  /** Tasks delegate_task started, by request id (their ids derived as the server derives them). */
  tasks?: Map<string, string>;
  /** The next this many asks for an agent slot crash. */
  gateCrashes?: number;
  /** Command ids whose receipt is "rejected". */
  rejected?: Set<string>;
  /** The links T3 lists, by status; undefined: the listing fails. */
  links?: ReadonlyArray<{ environmentId: string; label: string; status: string }> | undefined;
  /** t3_environment_read's answer per environment id; a missing one is refused as unreachable. */
  memory?: Record<string, unknown>;
  /** The environment ids t3_environment_read was asked for, in order. */
  memoryAsked?: Array<string>;
  /** What the listed child's record says beside `liveChild`. */
  child?: Record<string, unknown>;
  /** The slot gate (only with `layerGate`) refuses every ask while true. */
  slotsFull?: boolean;
  /** Optional resolved selection returned by delegate_task and stored on the subagent record. */
  resolved?: {
    readonly driver?: string;
    readonly providerInstanceId: string;
    readonly model: string;
    readonly options?: ReadonlyArray<{ readonly id: string; readonly value: string }>;
  };
}

const liveChild = {
  id: "task-live",
  origin: "app_owned",
  title: "w",
  status: "running",
  childThreadId: "thread:c",
  providerInstanceId: "claudeAgent",
  model: "claude-opus-5-5",
  startedAt: DateTime.makeUnsafe("2026-11-30T00:00:00.000Z"),
};

const earlierRun = {
  id: "run:earlier",
  threadId: parentId,
  rootNodeId: "node:earlier",
  status: "completed",
  startedAt: "2026-11-30T00:00:00.000Z",
  userMessageId: "message:earlier",
};
/** The wakes sent, without the releases. */
const wakesOf = (store: Store) => store.dispatched.filter((c) => c.type === "message.dispatch");

const layerStore = (store: Store) =>
  Layer.mergeAll(
    NodeSqliteClient.layer({ filename: ":memory:" }).pipe(Layer.orDie),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      streamDomainEvents: Stream.empty,
      getThreadShell: () =>
        Effect.succeed(
          store.shell === null
            ? null
            : ({
                deletedAt: null,
                archivedAt: store.shell.archived === true ? "2026-11-30T00:00:00.000Z" : null,
                providerInstanceId: "claudeAgent",
                activeRunId: store.shell.activeRunId,
                id: parentId,
                settledOverride: store.shell.settled === true ? "settled" : null,
              } as never),
        ),
      getThreadRecords: () =>
        Effect.succeed({
          thread: { worktreePath: null },
          turnItems: [],
          runs: [...(store.earlier ?? [earlierRun]), ...(store.runs ?? [])],
          subagents: [
            { ...liveChild, ...store.child },
            ...[...(store.tasks ?? new Map<string, string>()).values()].map((id) => ({
              ...liveChild,
              id,
              childThreadId: null,
              ...(store.resolved === undefined
                ? {}
                : {
                    driver: store.resolved.driver ?? "claudeAgent",
                    providerInstanceId: store.resolved.providerInstanceId,
                    model: store.resolved.model,
                    modelSelection: {
                      instanceId: store.resolved.providerInstanceId,
                      model: store.resolved.model,
                      ...(store.resolved.options === undefined
                        ? {}
                        : { options: store.resolved.options }),
                    },
                  }),
            })),
          ],
        } as never),
      dispatch: (command) =>
        Effect.suspend(() => {
          if ((store.dispatchFails ?? 0) > 0) {
            store.dispatchFails = store.dispatchFails! - 1;
            return Effect.fail("store down" as never);
          }
          store.dispatched.push(command);
          const runs = (store.runs ??= []);
          if (command.type === "prepared-run.release" || command.type === "prepared-run.fail") {
            const release = command.type === "prepared-run.release";
            if (release && store.releaseRefused === true) return Effect.fail("disabled" as never);
            store.runs = runs.map((run) =>
              run.id === command.runId ? { ...run, status: release ? "completed" : "failed" } : run,
            );
            store.shell = { activeRunId: null };
            return Effect.succeed({ storedEvents: [] } as never);
          }
          if (command.type !== "message.dispatch") {
            return Effect.succeed({ storedEvents: [] } as never);
          }
          const run = {
            id: `run:woken-${runs.length + 1}`,
            status: command.dispatchMode.type === "defer_start" ? "preparing" : "starting",
            startedAt: null,
            userMessageId: command.messageId,
          };
          runs.push(run);
          store.shell = { activeRunId: run.id };
          if (store.wakeFailsLate === true) return Effect.fail("lost" as never);
          return Effect.succeed({
            storedEvents: [{ event: { type: "run.created", payload: run } }],
          } as never);
        }),
    }),
    Layer.mock(PeerLinks.PeerLinks)({
      list: Effect.suspend(() =>
        store.links === undefined
          ? Effect.fail("links down" as never)
          : Effect.succeed(
              store.links.map((link) => ({
                ...link,
                urls: ["https://secret.invalid"],
                expiresAt: null,
              })) as never,
            ),
      ),
    }),
    Layer.mock(PeerMcpClient.PeerMcpClient)({
      call: (input) =>
        Effect.suspend(() => {
          (store.memoryAsked ??= []).push(input.environmentId);
          const answer = store.memory?.[input.environmentId];
          return answer === undefined
            ? Effect.fail(
                new OrchestratorMcpFailure({ code: "orchestration_error", message: "unreachable" }),
              )
            : Effect.succeed(answer as never);
        }),
    }),
    Layer.mock(ProjectionStore.ProjectionStoreV2)({
      getRecoveryThreadIds: () => Effect.succeed([parentId]),
    }),
    Layer.mock(CommandReceiptStore.CommandReceiptStoreV2)({
      getByCommandId: (commandId: string) =>
        Effect.succeed(
          store.rejected?.has(commandId) === true
            ? Option.some({ status: "rejected" } as never)
            : store.dispatched.some((c) => c.commandId === commandId)
              ? Option.some({ status: "accepted" } as never)
              : Option.none(),
        ),
    }),
  );

/** A slot gate that refuses while `store.slotsFull`, else gives a slot. */
const layerGate = (store: Store) =>
  Layer.mock(SlotGate.SlotGate)({
    acquire: () =>
      Effect.suspend(() => {
        if (store.gateCrashes !== undefined && store.gateCrashes > 0) {
          store.gateCrashes -= 1;
          return Effect.die("the gate crashed");
        }
        return Effect.succeed(
          store.slotsFull === true
            ? ({
                type: "refuse",
                message: "full",
                refusal: { type: "unread", problem: "timeout" },
              } as never)
            : ({ type: "allow", token: "slot-token" } as never),
        );
      }),
    started: () => Effect.void,
    release: () => Effect.void,
    leave: () => Effect.void,
  });

/**
 * The MCP server's delegate_task, in its real order: refused while the parent has no run (checked before its own
 * replay, even for a request that already started), else one task per request id.
 */
const fakeMcp = (store: Store): FillerDelegate.FillerMcp => ({
  callTool: Effect.fnUntraced(function* (request) {
    yield* store.during ?? Effect.void;
    store.calls.push(request.arguments);
    if (request.name === "t3_thread_send") {
      return { content: [], structuredContent: { taskId: "task-continued" } } as never;
    }
    const code = store.shell?.activeRunId == null ? "parent_not_active" : store.refuse;
    if (code !== undefined) {
      // The MCP server's shape for a "return"-mode failure: no structuredContent, the encoded failure as text.
      return {
        isError: true,
        content: [
          {
            type: "text",
            text: JSON.stringify({
              _tag: "OrchestratorMcpFailure",
              code,
              message: "no run",
            }),
          },
        ],
      } as never;
    }
    const requestId = String(request.arguments.clientRequestId);
    const taskId = FillerDelegate.fillerCommands(parentId, requestId)[0]!.taskId;
    (store.tasks ??= new Map()).set(requestId, taskId);
    return {
      content: [],
      structuredContent: {
        taskId,
        childThreadId: null,
        ...(store.resolved === undefined
          ? {}
          : {
              providerInstanceId: store.resolved.providerInstanceId,
              model: store.resolved.model,
              ...(store.resolved.options === undefined ? {} : { options: store.resolved.options }),
            }),
      },
    } as never;
  }),
});

const serve = (store: Store) => serveWith(layerStore(store), fakeMcp(store));
const serveWith = (layerServices: ReturnType<typeof layerStore>, mcp: FillerDelegate.FillerMcp) =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const config = yield* ServerConfig.ServerConfig;
    const staticDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-filler-" });
    yield* fs.writeFileString(path.join(staticDir, "index.html"), "<!doctype html><p>app");
    yield* FillerDelegate.installFillerDelegateServer(mcp, undefined);
    const layerApp = Layer.merge(
      FillerDelegate.layerRoutes.pipe(
        Layer.provide(HeldMessages.layerOver),
        Layer.provide(layerServices),
      ),
      ServerHttp.layerStaticAndDevRoute,
    );
    const services = yield* Layer.build(
      HttpRouter.serve(layerApp, { disableListenLog: true, disableLogger: true }).pipe(
        Layer.provideMerge(layerFakeAuth),
        Layer.provideMerge(Layer.mock(Waits)({})),
        Layer.provide(
          Layer.mock(ProjectStore.ProjectStoreV2)({ listShells: () => Effect.succeed([]) }),
        ),
        Layer.provideMerge(ServerSettingsService.ServerSettingsService.layerTest()),
        Layer.provideMerge(ManagedPolicy.layerTest()),
        Layer.provideMerge(ServerConfig.layer({ ...config, staticDir })),
        Layer.provideMerge(NodeHttpServer.layerTest),
      ),
    );
    const client = Context.get(services, HttpClient.HttpClient);
    const path0 = FillerDelegate.FILLER_DELEGATE_PATH;
    const memoryPath = FillerDelegate.FILLER_MEMORY_PATH;
    return {
      post: (headers: Record<string, string>, body: unknown) =>
        client
          .execute(
            HttpClientRequest.post(path0, { headers }).pipe(
              HttpClientRequest.bodyText(typeof body === "string" ? body : JSON.stringify(body)),
            ),
          )
          .pipe(Effect.flatMap((r) => Effect.map(r.text, (text) => ({ status: r.status, text })))),
      notify: (headers: Record<string, string>, body: unknown) =>
        client
          .execute(
            HttpClientRequest.post(FillerDelegate.FILLER_NOTIFY_PATH, { headers }).pipe(
              HttpClientRequest.bodyText(typeof body === "string" ? body : JSON.stringify(body)),
            ),
          )
          .pipe(Effect.flatMap((r) => Effect.map(r.text, (text) => ({ status: r.status, text })))),
      links: (headers: Record<string, string>) =>
        client
          .execute(HttpClientRequest.get(FillerDelegate.FILLER_LINKS_PATH, { headers }))
          .pipe(Effect.flatMap((r) => Effect.map(r.text, (text) => ({ status: r.status, text })))),
      memory: (headers: Record<string, string>, query: string) =>
        client
          .execute(HttpClientRequest.get(`${memoryPath}${query}`, { headers }))
          .pipe(Effect.flatMap((r) => Effect.map(r.text, (text) => ({ status: r.status, text })))),
      room: (headers: Record<string, string>, body: unknown) =>
        client
          .execute(
            HttpClientRequest.post(FillerDelegate.FILLER_ROOM_PATH, { headers }).pipe(
              HttpClientRequest.bodyJsonUnsafe(body),
            ),
          )
          .pipe(Effect.flatMap((r) => Effect.map(r.text, (text) => ({ status: r.status, text })))),
      get: (headers: Record<string, string>, query = `?parentThreadId=${parentId}`) =>
        client
          .execute(HttpClientRequest.get(`${path0}${query}`, { headers }))
          .pipe(Effect.flatMap((r) => Effect.map(r.text, (text) => ({ status: r.status, text })))),
    };
  });

const provided = <A, E>(
  effect: Effect.Effect<
    A,
    E,
    ServerConfig.ServerConfig | FileSystem.FileSystem | Path.Path | Scope.Scope
  >,
) =>
  effect.pipe(
    Effect.scoped,
    Effect.provide(
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-filler-config-" }).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  );

const operate = { authorization: "Bearer operate" };

describe("a machine's memory from its t3_environment_read answer", () => {
  const answer = (structuredContent: unknown) =>
    ({ content: [], structuredContent }) as unknown as McpSchema.CallToolResult;
  it("fills a missing system label from the linked platform and keeps the facts authoritative", () => {
    const machine = { memoryAvailableGb: 4 };
    for (const [os, label] of [
      ["linux", "os:linux"],
      ["darwin", "os:macos"],
      ["windows", "os:windows"],
    ]) {
      const reading = FillerDelegate.memoryOf("e", answer({ machine, platform: { os } }));
      expect(reading.labels).toEqual([label]);
    }
    const placement = { labels: ["github-scope:workflow", "os:linux"] };
    expect(
      FillerDelegate.memoryOf("e", answer({ machine, placement, platform: { os: "windows" } }))
        .labels,
    ).toEqual(placement.labels);
    expect(
      FillerDelegate.memoryOf("e", answer({ machine, platform: { os: "unknown" } })).labels,
    ).toBeUndefined();
  });

  it("reads bytes first, else an older build's GB, and marks an answer without either as no memory", () => {
    const bytes = { hostResources: { availableMemoryBytes: 2048 * 1024 * 1024 } };
    expect(FillerDelegate.memoryOf("e", answer(bytes))).toEqual({
      environmentId: "e",
      availableMb: 2048,
    });
    const older = { memoryAvailableGb: 1.5, memoryTotalGb: 4, pressure: { memory: "severe" } };
    expect(FillerDelegate.memoryOf("e", answer({ machine: older }))).toEqual({
      environmentId: "e",
      availableMb: 1500,
      totalMb: 4000,
      pressure: "severe",
    });
    // Its learned agent costs: whole numbers above 0 only; none left: the field is left out.
    const costs = { "agent-writer": 2048, "agent-light": 0, other: 1.5, odd: "384" };
    expect(FillerDelegate.memoryOf("e", answer({ ...bytes, agentCostMb: costs }))).toEqual({
      environmentId: "e",
      availableMb: 2048,
      learnedCostMb: { "agent-writer": 2048 },
    });
    expect(
      FillerDelegate.memoryOf("e", answer({ ...bytes, agentCostMb: { "agent-light": -1 } })),
    ).toEqual({ environmentId: "e", availableMb: 2048 });
    // Its capacity gate's tier, as it says it (the filler sends no writer where it cannot pass).
    expect(FillerDelegate.memoryOf("e", answer({ ...bytes, capacityTier: "none" }))).toEqual({
      environmentId: "e",
      availableMb: 2048,
      capacityTier: "none",
    });
    expect(FillerDelegate.memoryOf("e", answer({ ...bytes, fileCacheMb: 7600 }))).toEqual({
      environmentId: "e",
      availableMb: 2048,
      fileCacheMb: 7600,
    });
    expect(FillerDelegate.memoryOf("e", answer({ placement: { labels: [] } }))).toEqual({
      environmentId: "e",
      error: "no memory in its answer",
      noMemory: true,
    });
    // One that names its tier is no older T3: the filler can tell them apart.
    expect(FillerDelegate.memoryOf("e", answer({ capacityTier: "windows" }))).toEqual({
      environmentId: "e",
      error: "no memory in its answer",
      noMemory: true,
      capacityTier: "windows",
    });
    expect(
      FillerDelegate.memoryOf("e", {
        isError: true,
        content: [{ type: "text", text: "capability_denied" }],
      } as unknown as McpSchema.CallToolResult),
    ).toEqual({ environmentId: "e", error: "capability_denied" });
  });

  it.effect("does not wait for the write that says the link answered", () =>
    Effect.gen(function* () {
      const written: Array<string | null> = [];
      const turn = yield* Deferred.make<void>();
      const links = yield* PeerLinks.PeerLinks.pipe(
        Effect.provide(
          FillerDelegate.layerMemoryLinks.pipe(
            Layer.provide(
              Layer.mock(PeerLinks.PeerLinks)({
                recordOutcome: (_, outcome) =>
                  Deferred.await(turn).pipe(
                    Effect.andThen(Effect.sync(() => void written.push(outcome.error))),
                  ),
              }),
            ),
          ),
        ),
      );
      yield* links.recordOutcome(EnvironmentId.make("e"), { error: null });
      expect(written).toEqual([]);
      yield* Deferred.succeed(turn, undefined);
      yield* Effect.yieldNow;
      yield* Effect.yieldNow;
      expect(written).toEqual([null]);
    }),
  );

  it.effect("carries how long the read over the link took, a failed read too", () =>
    Effect.gen(function* () {
      const slow = (ms: number, machine: FillerDelegate.MachineMemory) =>
        Effect.as(Effect.sleep(Duration.millis(ms)), machine);
      const read = FillerDelegate.timedMemoryRead((environment) =>
        environment === "e"
          ? slow(1250, { environmentId: "e", availableMb: 6000 })
          : slow(3000, { environmentId: environment, error: "no answer in 3 seconds" }),
      );
      const both = yield* Effect.forkChild(
        Effect.all([read("e"), read("far")], { concurrency: "unbounded" }),
      );
      yield* TestClock.adjust(Duration.seconds(3));
      expect(yield* Fiber.join(both)).toEqual([
        { environmentId: "e", availableMb: 6000, readMs: 1250 },
        { environmentId: "far", error: "no answer in 3 seconds", readMs: 3000 },
      ]);
    }),
  );
});

// One source: the answer as the MCP server really writes it. delegate_task's refusals are "return"-mode failures,
// which carry no structuredContent; reading only that made every refusal orchestration_error, so an idle parent
// was never woken and the filler logged a remote parent_not_active as "no clear answer".
describe("a delegate_task answer, as the MCP server writes it", () => {
  const Probe = Tool.make("delegate_task", {
    parameters: Schema.Struct({ code: Schema.String }),
    success: Schema.Struct({ taskId: Schema.String, childThreadId: Schema.Null }),
    failure: OrchestratorMcpFailure,
    failureMode: "return",
  });
  const ProbeToolkit = Toolkit.make(Probe);
  // oxlint-disable-next-line t3code/no-raw-mcp-registration -- a probe of the encoding only, never served on /mcp.
  const layer = McpServer.toolkit(ProbeToolkit).pipe(
    Layer.provide(
      ProbeToolkit.toLayer({
        delegate_task: ({ code }) =>
          code === "none"
            ? Effect.succeed({ taskId: "task:1", childThreadId: null })
            : Effect.fail(
                new OrchestratorMcpFailure({
                  code: code as OrchestratorMcpFailure["code"],
                  message: `refused: ${code}`,
                }),
              ),
      }),
    ),
    Layer.provideMerge(McpServer.McpServer.layer),
  );
  const client = McpSchema.McpServerClient.of({
    clientId: 1,
    clientCapabilities: {},
    clientInfo: { name: "filler-test", version: "1" },
    protocolVersion: "2025-06-18",
    initializePayload: {
      protocolVersion: "2025-06-18",
      capabilities: {},
      clientInfo: { name: "filler-test", version: "1" },
    },
    getClient: Effect.die("unused"),
  });
  const answer = (code: string) =>
    McpServer.McpServer.pipe(
      Effect.flatMap((server) => server.callTool({ name: "delegate_task", arguments: { code } })),
      Effect.map(FillerDelegate.startAnswerOf),
      Effect.provideService(McpSchema.McpServerClient, client),
      Effect.provide(layer),
    );

  it("is the real delegate_task's failure mode", () => {
    expect(OrchestratorToolkit.tools.delegate_task.failureMode).toBe("return");
    expect(OrchestratorToolkit.tools.delegate_task.failureSchema).toBe(OrchestratorMcpFailure);
  });

  it.effect.each(["parent_not_active", "slots_full", "capability_denied"])(
    "a %s refusal keeps its code",
    (code) =>
      Effect.gen(function* () {
        expect(yield* answer(code)).toEqual({
          type: "refused",
          code,
          message: `refused: ${code}`,
        });
      }),
  );

  it.effect("a start gives its task", () =>
    Effect.gen(function* () {
      expect(yield* answer("none")).toEqual({
        type: "started",
        taskId: "task:1",
        childThreadId: null,
      });
    }),
  );

  it("text that is no failure stays orchestration_error, with the text", () => {
    expect(
      FillerDelegate.startAnswerOf(
        new McpSchema.CallToolResult({
          isError: true,
          content: [{ type: "text", text: "the box did not answer" }],
        }),
      ),
    ).toEqual({ type: "refused", code: "orchestration_error", message: "the box did not answer" });
  });

  it("reads the resolved model selection (including lowered effort options) from structuredContent", () => {
    expect(
      FillerDelegate.startAnswerOf(
        new McpSchema.CallToolResult({
          content: [],
          structuredContent: {
            taskId: "task:paced",
            childThreadId: "thread:paced",
            providerInstanceId: "claudeAgent",
            model: "claude-opus-5-5",
            options: [{ id: "effort", value: "medium" }],
          },
        }),
      ),
    ).toEqual({
      type: "started",
      taskId: "task:paced",
      childThreadId: "thread:paced",
      providerInstanceId: "claudeAgent",
      model: "claude-opus-5-5",
      options: [{ id: "effort", value: "medium" }],
    });
  });
});

describe("the slot filler routes in the server's router", () => {
  it.effect("a woken turn that is over at once still gets its child, once, with one wake", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = { shell: { activeRunId: null }, dispatched: [], calls: [] };
        const server = yield* serve(store);
        const first = yield* server.post(operate, input);
        expect(first.status).toBe(200);
        const taskId = FillerDelegate.fillerCommands(parentId, "item-1:1")[0]!.taskId;
        expect(JSON.parse(first.text)).toEqual({
          state: "started",
          taskId,
          childThreadId: null,
          providerInstanceId: "claudeAgent",
          model: "claude-opus-5-5",
        });
        expect(store.dispatched).toHaveLength(2);
        expect(store.dispatched[0]).toMatchObject({
          type: "message.dispatch",
          threadId: parentId,
          dispatchMode: { type: "defer_start" },
        });
        expect(store.dispatched[1]).toMatchObject({
          type: "prepared-run.release",
          runId: "run:woken-1",
        });
        expect(store.dispatched[0]!.commandId).toMatch(
          /^slot-filler:wake:thread:filler-parent:item-1:1:\d+$/,
        );
        expect(
          store.calls.every((c) => c.mode === "async" && c.clientRequestId === "item-1:1"),
        ).toBe(true);
        // A repeat (the caller crashed before its record): the same task, no second wake.
        const calls = store.calls.length;
        const again = yield* server.post(operate, input);
        expect(JSON.parse(again.text).taskId).toBe(taskId);
        expect(store.dispatched).toHaveLength(2);
        expect(store.tasks?.size).toBe(1);
        // Looked up first: delegate_task is not asked again.
        expect(store.calls).toHaveLength(calls);
      }),
    ),
  );

  it.effect("full parent: only a linked start passes the MCP caller check, once per request", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          slotsFull: true,
        };
        const services = Layer.merge(layerStore(store), layerGate(store));
        // Use the real caller check before the remote handler, which accepts an ended run.
        const probe = Toolkit.make(
          Tool.make("delegate_task", {
            parameters: OrchestratorToolkit.tools.delegate_task.parametersSchema,
            success: Schema.Struct({ taskId: Schema.String, childThreadId: Schema.Null }),
            failure: OrchestratorMcpFailure,
            failureMode: "return",
            dependencies: [
              McpInvocationContext.McpInvocationContext,
              ThreadManagement.ThreadManagementService,
            ],
          }).annotate(McpSchema.EnabledWhen, McpInvocationContext.hiddenFromOutsideClients),
        );
        const taskId = FillerDelegate.fillerCommands(parentId, input.requestId)[1]!.taskId;
        let starts = 0;
        const layer = McpHttpServer.toolkitRegistration(
          probe,
          McpToolAccess.toLayer(probe, {
            delegate_task: McpToolAccess.actsAsCaller(() =>
              Effect.sync(() => {
                starts++;
                store.tasks = new Map([[input.requestId, taskId]]);
                return { taskId, childThreadId: null };
              }),
            ),
          }),
        ).pipe(Layer.provideMerge(McpHttpServer.layerInProcessMcpServer), Layer.provide(services));
        const mcp = Context.get(yield* Layer.build(layer), McpServer.McpServer);
        const server = yield* serveWith(services, mcp);
        for (const environmentId of [undefined, "local"]) {
          const local = { ...input, task: { ...task, target: { environmentId } } };
          expect(JSON.parse((yield* server.post(operate, local)).text).code).toBe("slots_full");
        }
        const body = { ...input, task: { ...task, target: { environmentId: "env-far" } } };
        for (let n = 0; n < 2; n++) {
          expect(JSON.parse((yield* server.post(operate, body)).text)).toMatchObject({
            state: "started",
            taskId,
          });
        }
        expect(starts).toBe(1);
        expect(store.dispatched).toEqual([]);
      }),
    ),
  );

  it.effect("a wake whose run ended with no child is followed by one more, never a third", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = { shell: { activeRunId: null }, dispatched: [], calls: [] };
        const server = yield* serve(store);
        // The wake's turn is over and nothing got in: an older build's race, or a restart that ended the held run.
        store.refuse = "slots_full";
        expect(JSON.parse((yield* server.post(operate, input)).text).code).toBe("slots_full");
        delete store.refuse;
        expect((yield* server.post(operate, input)).status).toBe(200);
        expect(wakesOf(store).map((c) => c.commandId.replace(/:\d+(?=$|:again)/, ""))).toEqual([
          "slot-filler:wake:thread:filler-parent:item-1:1",
          "slot-filler:wake:thread:filler-parent:item-1:1:again-1",
        ]);
        expect(store.tasks?.size).toBe(1);
        // Another request that keeps being refused: its two wakes, then no more in this window.
        store.refuse = "slots_full";
        const other = { ...input, requestId: "item-2:1" };
        const codes: Array<string> = [];
        for (let pass = 0; pass < 4; pass += 1) {
          codes.push(JSON.parse((yield* server.post(operate, other)).text).code);
        }
        expect(codes).toEqual([
          "slots_full",
          "slots_full",
          "parent_not_active",
          "parent_not_active",
        ]);
        expect(wakesOf(store)).toHaveLength(2 + FillerDelegate.START_WAKES_MAX);
        // A third request whose wake of the half hour before still queues, and runs from the second ask on: no wake.
        delete store.refuse;
        const window = Number(/:(-?\d+)$/.exec(wakesOf(store)[0]!.commandId)![1]);
        store.runs!.push({
          id: "run:queued",
          status: "queued",
          startedAt: null,
          userMessageId: `message:slot-filler:${parentId}:item-3:1:${window - 1}`,
        });
        const asked = store.calls.length;
        store.shell = {
          get activeRunId() {
            return store.calls.length > asked + 1 ? "run:queued" : null;
          },
        };
        const third = yield* server.post(operate, { ...input, requestId: "item-3:1" });
        expect(third.status).toBe(200);
        expect(wakesOf(store)).toHaveLength(2 + FillerDelegate.START_WAKES_MAX);
      }),
    ),
  );

  it.effect("only the call that made the held run lets it go", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = { shell: { activeRunId: null }, dispatched: [], calls: [] };
        const server = yield* serve(store);
        const inside = yield* Deferred.make<void>();
        const finish = yield* Deferred.make<void>();
        // The first call waits inside delegate_task, under its held run.
        store.during = Effect.suspend(() =>
          store.shell?.activeRunId == null
            ? Effect.void
            : Deferred.succeed(inside, undefined).pipe(Effect.andThen(Deferred.await(finish))),
        );
        const first = yield* Effect.forkChild(server.post(operate, input));
        yield* Deferred.await(inside);
        // The same request again meanwhile: told the parent is idle once, so it looks for a wake, then refused.
        const asked = store.calls.length;
        const run = store.shell;
        store.shell = { activeRunId: null };
        store.during = Effect.sync(() => {
          if (store.calls.length > asked) {
            store.shell = run;
            store.refuse = "slots_full";
          }
        });
        expect(JSON.parse((yield* server.post(operate, input)).text).code).toBe("slots_full");
        expect(store.runs).toMatchObject([{ status: "preparing" }]);
        expect(store.dispatched).toHaveLength(1);
        delete store.refuse;
        yield* Deferred.succeed(finish, undefined);
        expect((yield* Fiber.join(first)).status).toBe(200);
        expect(store.dispatched.map((command) => command.type)).toEqual([
          "message.dispatch",
          "prepared-run.release",
        ]);
      }),
    ),
  );

  it.effect("a held run T3 will not release is ended; a wake whose dispatch fails late too", () =>
    provided(
      Effect.gen(function* () {
        const refused: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          releaseRefused: true,
        };
        expect((yield* (yield* serve(refused)).post(operate, input)).status).toBe(200);
        expect(refused.dispatched.slice(1)).toMatchObject([
          { type: "prepared-run.release", runId: "run:woken-1" },
          { type: "prepared-run.fail", runId: "run:woken-1" },
        ]);
        expect(refused.runs).toMatchObject([{ status: "failed" }]);
        // The run was stored but the call never saw it: still let go.
        const late: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          wakeFailsLate: true,
        };
        const answer = yield* (yield* serve(late)).post(operate, input);
        expect(JSON.parse(answer.text).code).toBe("slots_full");
        expect(late.runs).toMatchObject([{ status: "completed" }]);
      }),
    ),
  );

  it.effect(
    "an explicit wake for a parent that never ran or still waits for its worktree goes without a hold",
    () =>
      provided(
        Effect.gen(function* () {
          const preparing = {
            ...earlierRun,
            id: "run:worktree",
            status: "failed",
            startedAt: null,
            workspacePreparation: { type: "worktree" },
          };
          for (const earlier of [[], [earlierRun, preparing]]) {
            const store: Store = {
              shell: { activeRunId: null },
              dispatched: [],
              calls: [],
              earlier,
            };
            const server = yield* serve(store);
            expect(
              (yield* server.post(operate, { ...input, wake: "Please review the child." })).status,
            ).toBe(200);
            expect(store.dispatched).toMatchObject([
              { type: "message.dispatch", dispatchMode: { type: "queue_after_active" } },
            ]);
          }
        }),
      ),
  );

  // A start left under an old parent after a handover is only looked up, never started there.
  it.effect("a look-up only: 409 not_found before a start, the task after it, never a start", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = { shell: { activeRunId: "run:1" }, dispatched: [], calls: [] };
        const server = yield* serve(store);
        const before = yield* server.post(operate, { ...input, lookupOnly: true });
        expect(before.status).toBe(409);
        expect(JSON.parse(before.text).code).toBe("not_found");
        // A failed read is no "not_found" (the filler drops its claim on that), unless the thread does not exist.
        for (const [shell, code] of [
          [{ archivedAt: null }, "orchestration_error"],
          [null, "not_found"],
        ] as const) {
          const layerUnread = Layer.mock(ThreadManagement.ThreadManagementService)({
            streamDomainEvents: Stream.empty,
            getThreadShell: () => Effect.succeed(shell as never),
            getThreadRecords: () => Effect.fail("down" as never),
          });
          const unread = yield* serveWith(
            Layer.merge(layerStore(store), layerUnread),
            fakeMcp(store),
          );
          const answer = yield* unread.post(operate, { ...input, lookupOnly: true });
          expect([answer.status, JSON.parse(answer.text).code]).toEqual([409, code]);
        }
        expect(store.calls).toEqual([]);
        const first = yield* server.post(operate, input);
        store.shell = { activeRunId: null, settled: true };
        const after = yield* server.post(operate, { ...input, lookupOnly: true });
        expect(after.status).toBe(200);
        expect(JSON.parse(after.text).taskId).toBe(JSON.parse(first.text).taskId);
        expect(store.calls).toHaveLength(1);
        expect(store.dispatched).toEqual([]);
      }),
    ),
  );

  it.effect(
    "returns the resolved selection (including lowered effort) on start and on replay lookup",
    () =>
      provided(
        Effect.gen(function* () {
          const store: Store = {
            shell: { activeRunId: "run:1" },
            dispatched: [],
            calls: [],
            resolved: {
              driver: "claudeAgent",
              providerInstanceId: "claudeAgent",
              model: "claude-opus-5-5",
              options: [{ id: "effort", value: "medium" }],
            },
          };
          const server = yield* serve(store);
          const first = yield* server.post(operate, input);
          expect(first.status).toBe(200);
          const taskId = FillerDelegate.fillerCommands(parentId, "item-1:1")[0]!.taskId;
          const expected = {
            state: "started",
            taskId,
            childThreadId: null,
            providerInstanceId: "claudeAgent",
            driverKind: "claudeAgent",
            model: "claude-opus-5-5",
            options: [{ id: "effort", value: "medium" }],
          };
          expect(JSON.parse(first.text)).toEqual(expected);
          const replay = yield* server.post(operate, { ...input, lookupOnly: true });
          expect(replay.status).toBe(200);
          expect(JSON.parse(replay.text)).toEqual(expected);
          store.shell = { activeRunId: null, archived: true };
          expect(JSON.parse((yield* server.post(operate, input)).text)).toEqual(expected);
          expect(store.calls).toHaveLength(1);
        }),
      ),
  );

  it.effect("a request id whose dispatch was rejected: 409 request_rejected, nothing asked", () =>
    provided(
      Effect.gen(function* () {
        const rejected = FillerDelegate.fillerCommands(parentId, "item-1:1")[0]!.commandId;
        const store: Store = {
          shell: { activeRunId: "run:1" },
          dispatched: [],
          calls: [],
          rejected: new Set([rejected]),
        };
        const server = yield* serve(store);
        const answer = yield* server.post(operate, input);
        expect(answer.status).toBe(409);
        expect(JSON.parse(answer.text).code).toBe("request_rejected");
        expect(store.calls).toEqual([]);
      }),
    ),
  );

  it.effect(
    "refuses a bad body, a gone parent, a read-only session, no session and a browser",
    () =>
      provided(
        Effect.gen(function* () {
          const store: Store = { shell: { activeRunId: "run:1" }, dispatched: [], calls: [] };
          const server = yield* serve(store);
          expect((yield* server.post(operate, "{not json")).status).toBe(400);
          expect((yield* server.post(operate, { ...input, requestId: "bad id/x" })).status).toBe(
            400,
          );
          expect((yield* server.post({ authorization: "Bearer reader" }, input)).status).toBe(403);
          expect((yield* server.post({}, input)).status).toBe(401);
          expect(
            (yield* server.post({ ...operate, origin: "https://example.invalid" }, input)).status,
          ).toBe(404);
          expect(store.calls).toEqual([]);
          store.shell = null;
          const gone = yield* server.post(operate, input);
          expect(gone.status).toBe(404);
          expect(JSON.parse(gone.text).code).toBe("parent_missing");
          expect(store.calls).toEqual([]);
        }),
      ),
  );

  it.effect("lists the parent's children for a read session; a gone parent is 404", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = { shell: { activeRunId: null }, dispatched: [], calls: [] };
        const server = yield* serve(store);
        const listed = yield* server.get({ authorization: "Bearer reader" });
        expect(listed.status).toBe(200);
        expect(JSON.parse(listed.text).children).toEqual([
          {
            taskId: "task-live",
            title: "w",
            status: "running",
            live: true,
            environmentId: null,
            childThreadId: "thread:c",
            providerInstanceId: "claudeAgent",
            model: "claude-opus-5-5",
            startedAt: "2026-11-30T00:00:00.000Z",
          },
        ]);
        expect(JSON.parse(listed.text).parentSettled).toBe(false);
        store.shell = { activeRunId: null, settled: true };
        const settled = yield* server.get({ authorization: "Bearer reader" });
        expect(JSON.parse(settled.text)).toMatchObject({
          parentSettled: true,
          parentSettlement: "unknown",
        });
        expect((yield* server.get({ authorization: "Bearer reader" }, "")).status).toBe(400);
        expect((yield* server.get({})).status).toBe(401);
        store.shell = { activeRunId: null, archived: true };
        const archived = yield* server.get({ authorization: "Bearer reader" });
        expect(archived.status).toBe(404);
        expect(JSON.parse(archived.text)).toMatchObject({
          code: "parent_missing",
          parentGone: "archived",
        });
        expect(JSON.parse(archived.text).children).toEqual(JSON.parse(listed.text).children);
        store.shell = null;
        const gone = yield* server.get({ authorization: "Bearer reader" });
        expect(gone.status).toBe(404);
        expect(JSON.parse(gone.text).children).toEqual([]);
      }),
    ),
  );

  it.effect("lists each link's status for a read session, never its addresses", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          links: [
            { environmentId: "env-pc-a", label: "pc-a WSL", status: "unreachable" },
            { environmentId: "env-mac", label: "Mac", status: "reachable" },
          ],
        };
        const server = yield* serve(store);
        const listed = yield* server.links({ authorization: "Bearer reader" });
        expect(listed.status).toBe(200);
        expect(JSON.parse(listed.text)).toEqual({ links: store.links });
        expect(listed.text).not.toContain("secret.invalid");
        expect((yield* server.links({})).status).toBe(401);
        store.links = undefined;
        expect((yield* server.links({ authorization: "Bearer reader" })).status).toBe(503);
      }),
    ),
  );

  it.effect("reads each linked machine's memory over its link; one that fails is an error", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          memory: {
            "env-mac": {
              machine: {
                pressure: { memory: "none" },
                memoryAvailableGb: 6.2,
                memoryTotalGb: 8,
                cpuUsedPercent: 71,
              },
              hostResources: {
                sampledAt: 1700000000000,
                disks: [
                  { mount: "/", freeBytes: 9 * 1024 * 1024 },
                  { mount: "/work", freeBytes: 1024 * 1024 - 1 },
                  { mount: "/missing", freeBytes: null },
                ],
                availableMemoryBytes: 6000 * 1024 * 1024,
                totalMemoryBytes: 8192 * 1024 * 1024,
              },
              placement: { labels: ["os:macos", "github-scope:workflow"] },
            },
          },
        };
        const server = yield* serve(store);
        const query = `?parentThreadId=${parentId}&environmentId=env-mac&environmentId=env-gone`;
        const reader = { authorization: "Bearer reader" };
        const read = yield* server.memory(reader, query);
        expect(read.status).toBe(200);
        expect(JSON.parse(read.text)).toEqual({
          machines: [
            {
              environmentId: "env-mac",
              availableMb: 6000,
              totalMb: 8192,
              pressure: "none",
              labels: ["os:macos", "github-scope:workflow"],
              sampledAt: 1700000000000,
              cpuPercent: 71,
              diskFreeMb: { "/": 9, "/work": 0 },
              readMs: expect.any(Number),
            },
            { environmentId: "env-gone", error: "unreachable", readMs: expect.any(Number) },
          ],
        });
        // a read starts nothing and needs no run of the parent
        expect(store.calls).toEqual([]);
        expect(store.memoryAsked).toEqual(["env-mac", "env-gone"]);
        expect((yield* server.memory({}, query)).status).toBe(401);
        const none = yield* server.memory(reader, `?parentThreadId=${parentId}`);
        expect(none.status).toBe(400);
        store.shell = null;
        const gone = yield* server.memory(reader, query);
        expect(gone.status).toBe(404);
        expect(JSON.parse(gone.text)).toMatchObject({ code: "parent_missing" });
      }),
    ),
  );

  it.effect("checks the failed child's first turn even when the task has a start time", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          child: { status: "failed" },
          earlier: [{ ...earlierRun, status: "failed", startedAt: null }],
        };
        const server = yield* serve(store);
        const check = { action: "first-turn", parentThreadId: parentId, taskId: liveChild.id };
        expect(JSON.parse((yield* server.room(operate, check)).text)).toEqual({
          state: "unstarted",
        });
        store.child = { status: "running" };
        expect(JSON.parse((yield* server.room(operate, check)).text)).toEqual({ state: "refused" });
      }),
    ),
  );

  it.effect("make-room: a stopped child goes on in its own thread, once its task has ended", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          child: {
            result: null,
            childThreadId: null,
            remoteChild: { environmentId: "env-pc", threadId: "thread:there" },
          },
        };
        const server = yield* serve(store);
        const child = { parentThreadId: parentId, taskId: "task-live" };
        const resume = { action: "continue", ...child, requestId: "room-1", message: "go on" };
        expect((yield* server.room({ authorization: "Bearer reader" }, resume)).status).toBe(403);
        expect(
          (yield* server.room(operate, { action: "stop", ...child, taskId: "x" })).status,
        ).toBe(404);
        // Still ending there: a message now would run with no task here following it.
        const early = yield* server.room(operate, resume);
        expect(early.status).toBe(409);
        expect(JSON.parse(early.text)).toMatchObject({ code: "still_ending" });
        expect(store.calls).toEqual([]);

        store.child = { ...store.child, status: "interrupted", result: "stopped" };
        const again = yield* server.room(operate, { action: "stop", ...child });
        expect(JSON.parse(again.text)).toEqual({ state: "not_running" });
        const continued = yield* server.room(operate, resume);
        expect(JSON.parse(continued.text)).toEqual({
          state: "continued",
          taskId: "task-continued",
        });
        expect(store.calls).toEqual([
          {
            environmentId: "env-pc",
            threadId: "thread:there",
            message: "go on",
            mode: "queue",
            clientRequestId: "room-1",
          },
        ]);
      }),
    ),
  );

  it.effect("a message to the parent: one dispatch per request id; refusals send nothing", () =>
    provided(
      Effect.gen(function* () {
        const store: Store = { shell: { activeRunId: "run:1" }, dispatched: [], calls: [] };
        const server = yield* serve(store);
        const note = { parentThreadId: parentId, requestId: "idle-alarm:1", text: "slots idle: m" };
        const sent = yield* server.notify(operate, note);
        expect(sent.status).toBe(200);
        expect(JSON.parse(sent.text)).toEqual({ state: "sent" });
        expect(store.dispatched).toHaveLength(1);
        expect(store.dispatched[0]).toMatchObject({
          type: "message.dispatch",
          threadId: parentId,
          text: "slots idle: m",
          dispatchMode: { type: "queue_after_active" },
        });
        // Asked again with the same id (a lost answer): still one message.
        expect((yield* server.notify(operate, note)).status).toBe(200);
        expect(store.dispatched).toHaveLength(1);
        expect(store.calls).toEqual([]);
        expect((yield* server.notify(operate, { ...note, text: " " })).status).toBe(400);
        expect((yield* server.notify(operate, "{not json")).status).toBe(400);
        expect((yield* server.notify({ authorization: "Bearer reader" }, note)).status).toBe(403);
        expect((yield* server.notify({}, note)).status).toBe(401);
        store.shell = null;
        const gone = yield* server.notify(operate, { ...note, requestId: "idle-alarm:2" });
        expect(gone.status).toBe(404);
        expect(store.dispatched).toHaveLength(1);
      }),
    ),
  );
});

describe("a message to the parent while every agent slot is taken", () => {
  it.effect("is held on disk, answered sent, and sent once when a slot frees", () =>
    provided(
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const config = yield* ServerConfig.ServerConfig;
        const file = path.join(config.stateDir, HeldMessages.HELD_NOTIFIES_FILE);
        const store: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          slotsFull: true,
        };
        const server = yield* serveWith(
          Layer.merge(layerStore(store), layerGate(store)),
          fakeMcp(store),
        );
        const note = { parentThreadId: parentId, requestId: "alert-1", text: "[kit] m: drift" };
        const first = yield* server.notify(operate, note);
        expect(first.status).toBe(200);
        expect(JSON.parse(first.text)).toEqual({ state: "sent", held: true });
        // Asked again (a client retry): still the one held message, nothing dispatched.
        expect(JSON.parse((yield* server.notify(operate, note)).text)).toEqual({
          state: "sent",
          held: true,
        });
        expect(wakesOf(store)).toEqual([]);
        expect(JSON.parse(yield* fs.readFileString(file)).wakes).toHaveLength(1);

        store.slotsFull = false;
        // Its send fails: still held, as the sender was told, and sent at a later pass.
        store.dispatchFails = 1;
        yield* TestClock.adjust("5 seconds");
        expect(wakesOf(store)).toEqual([]);
        expect(JSON.parse(yield* fs.readFileString(file)).wakes).toHaveLength(1);
        yield* TestClock.adjust("5 seconds");
        expect(wakesOf(store)).toHaveLength(1);
        expect(wakesOf(store)[0]).toMatchObject({
          threadId: parentId,
          text: "[kit] m: drift",
          dispatchMode: { type: "queue_after_active" },
        });
        // Sent: a retry of it now is answered from its receipt, never sent twice.
        expect(JSON.parse((yield* server.notify(operate, note)).text)).toEqual({ state: "sent" });
        yield* TestClock.adjust("5 seconds");
        expect(wakesOf(store)).toHaveLength(1);
      }),
    ),
  );

  const fullStore = (): Store => ({
    shell: { activeRunId: null },
    dispatched: [],
    calls: [],
    slotsFull: true,
  });
  const serveFull = (store: Store) =>
    serveWith(Layer.merge(layerStore(store), layerGate(store)), fakeMcp(store));
  const noteOf = (requestId: string) => ({ parentThreadId: parentId, requestId, text: requestId });

  it.effect.each([
    { name: "written", broken: (file: string) => `${file}.tmp` },
    { name: "read", broken: (file: string) => file },
  ])("a held file that cannot be $name: 503, nothing kept or claimed", ({ broken }) =>
    provided(
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const config = yield* ServerConfig.ServerConfig;
        const file = path.join(config.stateDir, HeldMessages.HELD_NOTIFIES_FILE);
        // A folder in its place fails the write or the read on every system, for root too.
        yield* fs.makeDirectory(broken(file), { recursive: true });
        const store = fullStore();
        yield* Effect.scoped(
          Effect.gen(function* () {
            const server = yield* serveFull(store);
            const answer = yield* server.notify(operate, noteOf("alert-1"));
            expect(answer.status).toBe(503);
            expect(JSON.parse(answer.text)).toMatchObject({
              state: "refused",
              code: "orchestration_error",
            });
          }),
        );
        yield* fs.remove(broken(file), { recursive: true });
        // Asked again, as a 503 tells its sender to: held now, and sent once after a restart.
        yield* Effect.scoped(
          Effect.gen(function* () {
            const server = yield* serveFull(store);
            const answer = yield* server.notify(operate, noteOf("alert-1"));
            expect(JSON.parse(answer.text)).toEqual({ state: "sent", held: true });
          }),
        );
        store.slotsFull = false;
        yield* serveFull(store);
        yield* TestClock.adjust("0 seconds");
        expect(wakesOf(store)).toHaveLength(1);
      }),
    ),
  );

  it.effect("a restart sends what was held once, in order; an archived parent's is dropped", () =>
    provided(
      Effect.gen(function* () {
        const store = fullStore();
        yield* Effect.scoped(
          Effect.gen(function* () {
            const server = yield* serveFull(store);
            for (const id of ["alert-1", "alert-2"])
              expect((yield* server.notify(operate, noteOf(id))).status).toBe(200);
          }),
        );
        const archived: Store = { ...fullStore(), slotsFull: false };
        archived.shell = { activeRunId: null, archived: true };
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const config = yield* ServerConfig.ServerConfig;
        const file = path.join(config.stateDir, HeldMessages.HELD_NOTIFIES_FILE);
        const heldText = yield* fs.readFileString(file);

        store.slotsFull = false;
        yield* Effect.scoped(serveFull(store).pipe(Effect.andThen(TestClock.adjust("0 seconds"))));
        const texts = () => wakesOf(store).map((wake) => (wake as { text: string }).text);
        expect(texts()).toEqual(["alert-1", "alert-2"]);
        yield* Effect.scoped(serveFull(store).pipe(Effect.andThen(TestClock.adjust("0 seconds"))));
        expect(texts()).toEqual(["alert-1", "alert-2"]);

        yield* fs.writeFileString(file, heldText);
        yield* Effect.scoped(
          serveFull(archived).pipe(Effect.andThen(TestClock.adjust("0 seconds"))),
        );
        expect(wakesOf(archived)).toEqual([]);
        expect(JSON.parse(yield* fs.readFileString(file)).wakes).toEqual([]);
      }),
    ),
  );

  it.effect("a crash in one pass over the held: logged, and the next pass still sends it", () =>
    provided(
      Effect.gen(function* () {
        const store = fullStore();
        const server = yield* serveFull(store);
        expect((yield* server.notify(operate, noteOf("alert-1"))).status).toBe(200);
        store.slotsFull = false;
        store.gateCrashes = 1;
        yield* TestClock.adjust("5 seconds");
        expect(store.gateCrashes).toBe(0);
        expect(wakesOf(store)).toEqual([]);
        yield* TestClock.adjust("5 seconds");
        expect(wakesOf(store)).toHaveLength(1);
      }),
    ),
  );

  it.effect("a request id T3 rejected for good: 503, never held for a later drop", () =>
    provided(
      Effect.gen(function* () {
        const store = fullStore();
        const own = CommandId.make(`slot-filler:wake:${parentId}:alert-1:0`);
        store.rejected = new Set(
          Array.from({ length: WorkerWakeSlots.RESENDS_MAX + 1 }, (_, nth) =>
            WorkerWakeSlots.resendId(own, nth),
          ),
        );
        const server = yield* serveFull(store);
        expect((yield* server.notify(operate, noteOf("alert-1"))).status).toBe(503);
      }),
    ),
  );
});

// The held wake leans on T3's own deferred start: this pins it on the real orchestrator (no provider, no worker).
describe("a slot filler start on the real orchestrator", () => {
  const instanceId = ProviderInstanceId.make("codex");
  const modelSelection = { instanceId, model: "gpt-5.4" };
  const adapter = {
    instanceId,
    driver: ProviderDriverKind.make("codex"),
    getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
    planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
    openSession: () => Effect.die("no provider process needed"),
  } as ProviderAdapter.ProviderAdapter["Service"];
  type Projections = ProjectionStore.ProjectionStoreV2["Service"];
  const layerRealWith = (wrapProjectionStore?: (store: Projections) => Projections) =>
    Layer.mergeAll(
      SqlitePersistence.layerMemory,
      CommandReceiptStore.layer.pipe(Layer.provide(SqlitePersistence.layerMemory)),
      ProjectionStore.layer.pipe(
        Layer.provide(Layer.merge(SqlitePersistence.layerMemory, NodeCrypto.layer)),
      ),
      ProviderReplayHarness.layerWithRegistry(
        { name: "filler-held-wake" },
        ProviderAdapterRegistry.layerFromAdapters([adapter]),
        {
          databaseLayer: SqlitePersistence.layerMemory,
          runEffectWorker: false,
          ...(wrapProjectionStore === undefined ? {} : { wrapProjectionStore }),
        },
      ),
    );
  const layerReal = layerRealWith();

  const creation = { createdBy: "user", creationSource: "web" } as const;
  const runsOf = (threadId: ThreadId) =>
    Orchestrator.OrchestratorV2.pipe(
      Effect.flatMap((orchestrator) => orchestrator.getThreadRecords(threadId, ["runs"])),
      Effect.map((records) => records.runs),
    );
  /** A thread whose first turn is over; `during` runs while it goes. */
  const idleThread = Effect.fn("test.idleThread")(function* <R = never>(
    threadId: ThreadId,
    during?: (
      run: OrchestrationV2Run,
    ) => Effect.Effect<unknown, Orchestrator.OrchestratorV2Error, R>,
    delegated = false,
  ) {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const sink = yield* EventSink.EventSinkV2;
    yield* orchestrator.dispatch({
      type: "thread.create",
      ...creation,
      commandId: CommandId.make(`command:create:${threadId}`),
      threadId,
      projectId: ProjectId.make("project:filler"),
      title: "Parent",
      ...(delegated
        ? {
            linkOrigin: {
              sessionId: "session:link",
              label: "link",
              access: "full-access" as const,
            },
            delegatedFrom: {
              environmentId: EnvironmentId.make("env:link"),
              threadId: ThreadId.make("thread:lead"),
              title: "Lead",
            },
          }
        : {}),
      modelSelection,
      runtimeMode: "full-access",
      interactionMode: "default",
      branch: null,
      worktreePath: null,
    });
    yield* orchestrator.dispatch({
      type: "message.dispatch",
      ...creation,
      commandId: CommandId.make(`command:first:${threadId}`),
      threadId,
      messageId: MessageId.make(`message:first:${threadId}`),
      text: "hello",
      attachments: [],
      dispatchMode: { type: "start_immediately" },
    });
    const now = yield* DateTime.now;
    const first = (yield* runsOf(threadId))[0]!;
    if (during !== undefined) yield* during(first);
    yield* sink.write({
      commandId: CommandId.make(`command:first-ends:${threadId}`),
      events: [
        {
          id: EventId.make(`event:first-ends:${threadId}`),
          type: "run.updated",
          threadId,
          runId: first.id,
          providerInstanceId: instanceId,
          occurredAt: now,
          payload: { ...first, status: "completed", startedAt: now, completedAt: now },
        },
      ],
    });
  });
  /** The filler's routes on the real orchestrator; `sent`: the commands they dispatch. */
  const serveReal = Effect.fn("test.serveReal")(function* (
    sent: Array<OrchestrationV2ServerCommand>,
    mcp: FillerDelegate.FillerMcp,
    gate: Layer.Layer<never> = Layer.empty,
  ) {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    return yield* serveWith(
      Layer.mergeAll(
        gate,
        Layer.succeed(SqlClient.SqlClient, yield* SqlClient.SqlClient),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          readShellSnapshot: orchestrator.readShellSnapshot,
          streamDomainEvents: Stream.empty,
          getThreadShell: orchestrator.getThreadShell,
          getThreadRecords: orchestrator.getThreadRecords,
          dispatch: (command) => {
            sent.push(command);
            return orchestrator.dispatch(command);
          },
        }),
        Layer.mock(PeerLinks.PeerLinks)({}),
        Layer.mock(PeerMcpClient.PeerMcpClient)({}),
        Layer.succeed(ProjectionStore.ProjectionStoreV2, yield* ProjectionStore.ProjectionStoreV2),
        Layer.succeed(
          CommandReceiptStore.CommandReceiptStoreV2,
          yield* CommandReceiptStore.CommandReceiptStoreV2,
        ),
      ),
      mcp,
    );
  });

  const recordTask = Effect.fn("test.recordTask")(function* (
    id: NodeId,
    threadId = parentId,
    origin: "app_owned" | "provider_native" = "app_owned",
    linked?: EnvironmentId,
  ) {
    const store = yield* ProjectionStore.ProjectionStoreV2;
    const now = yield* DateTime.now;
    const driver = ProviderDriverKind.make("codex");
    yield* store.apply({
      id: EventId.make(`event:${id}`),
      type: "subagent.updated",
      threadId,
      nodeId: id,
      driver,
      providerInstanceId: instanceId,
      occurredAt: now,
      payload: {
        id,
        threadId,
        runId: null,
        parentNodeId: NodeId.make("node:parent"),
        origin,
        createdBy: "agent",
        driver,
        providerInstanceId: instanceId,
        providerThreadId: null,
        childThreadId: null,
        nativeTaskRef: null,
        prompt: "Read the brief.",
        title: null,
        model: modelSelection.model,
        status: linked ? "running" : "cancelled",
        ...(linked
          ? {
              remoteChild: {
                environmentId: linked,
                threadId: ThreadId.make("thread:linked"),
                label: "linked",
              },
            }
          : {}),
        result: null,
        startedAt: null,
        completedAt: linked ? null : now,
        updatedAt: now,
      },
    });
  });

  /** The server's own tools over the real orchestrator; `sentThere`: what a linked machine was sent. */
  const layerRealTools = (sentThere: Array<unknown>) =>
    McpHttpServer.layerOrchestratorToolkit.pipe(
      Layer.provideMerge(McpHttpServer.layerInProcessMcpServer),
      Layer.provide(
        Layer.mock(PeerForwarding.PeerForwarding)({
          call: (_scope, _tool, _environment, params) =>
            Effect.sync(() => {
              sentThere.push(params);
              return {
                threadId: "thread:stopped",
                messageId: "message:continue",
                runId: "run:there",
                status: "running",
                delivery: "started",
              } as never;
            }),
        }),
      ),
      Layer.provideMerge(
        McpToolkitSupport.makeMcpTestBaseLayer({
          name: "filler-continue",
          adapterRegistry: ProviderAdapterRegistry.layerFromAdapters([adapter]),
        }),
      ),
    );
  /** A child of the parent's run `run`, here or on a linked machine, that make-room stopped. */
  const { commandId: stoppedCommandId, taskId: stoppedTaskId } = FillerDelegate.fillerCommands(
    parentId,
    "item-1:1",
  )[0]!;
  const stoppedChild = Effect.fn("test.stoppedChild")(function* (
    run: OrchestrationV2Run,
    linked: boolean,
  ) {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const sink = yield* EventSink.EventSinkV2;
    const taskId = stoppedTaskId;
    const asked = {
      commandId: stoppedCommandId,
      parentThreadId: parentId,
      parentRunId: run.id,
      parentNodeId: run.rootNodeId!,
      task: "Read the brief.",
      modelSelection,
      completionWake: "always",
    } as const;
    if (linked) {
      yield* orchestrator.dispatch({
        ...asked,
        type: "delegated_task.remote.request",
        driver: ProviderDriverKind.make("codex"),
        remoteChild: {
          environmentId: EnvironmentId.make("env:pc"),
          threadId: ThreadId.make("thread:stopped"),
          label: "PC",
          runId: RunId.make("run:stopped"),
        },
      });
      yield* orchestrator.dispatch({
        type: "delegated_task.remote.complete",
        commandId: CommandId.make("command:make-room-stops"),
        parentThreadId: parentId,
        taskId,
        status: "interrupted",
        result: "stopped",
      });
      return;
    }
    yield* orchestrator.dispatch({
      ...asked,
      type: "delegated_task.request",
      createdBy: "agent",
      creationSource: "mcp",
      runtimeMode: "full-access",
      interactionMode: "default",
    });
    const { subagents, turnItems } = yield* orchestrator.getThreadRecords(parentId, [
      "subagents",
      "turnItems",
    ]);
    const child = subagents.find((candidate) => candidate.id === taskId)!;
    const item = turnItems.find((one) => one.type === "subagent" && one.subagentId === taskId)!;
    const childRun = (yield* runsOf(child.childThreadId!))[0]!;
    const now = yield* DateTime.now;
    const ended = { status: "interrupted", completedAt: now } as const;
    const at = { driver: child.driver, providerInstanceId: instanceId, occurredAt: now };
    yield* sink.write({
      commandId: CommandId.make("command:make-room-stops"),
      events: [
        {
          ...at,
          id: EventId.make("event:child-run-stops"),
          type: "run.updated",
          threadId: childRun.threadId,
          runId: childRun.id,
          payload: { ...childRun, ...ended, startedAt: now },
        },
        {
          ...at,
          id: EventId.make("event:child-stops"),
          type: "subagent.updated",
          threadId: parentId,
          nodeId: taskId,
          payload: { ...child, ...ended, result: "stopped" },
        },
        {
          ...at,
          id: EventId.make("event:child-item-stops"),
          type: "turn-item.updated",
          threadId: parentId,
          payload: { ...item, ...ended, updatedAt: now } as never,
        },
      ],
    });
  }, Effect.orDie);
  const continueStopped = {
    action: "continue",
    parentThreadId: parentId,
    taskId: stoppedTaskId,
    requestId: `room-${"0123456789abcdef".repeat(2)}`,
    message: "go on",
  };

  it.effect.each([
    { where: "here", linked: false, next: "idle" },
    { where: "on a linked machine", linked: true, next: "idle" },
    { where: "on a linked machine", linked: true, next: "queued" },
  ])(
    "make-room: a child $where goes on while its parent is $next, as one task, with no turn of it",
    ({ linked, next }) => {
      const sentThere: Array<unknown> = [];
      return provided(
        Effect.gen(function* () {
          const orchestrator = yield* Orchestrator.OrchestratorV2;
          yield* idleThread(parentId, (run) => stoppedChild(run, linked));
          if (next === "queued") {
            const [ended] = yield* runsOf(parentId);
            const id = RunId.make("run:next");
            yield* (yield* EventSink.EventSinkV2).write({
              commandId: CommandId.make("command:next"),
              events: [
                {
                  id: EventId.make("event:next"),
                  type: "run.created",
                  threadId: parentId,
                  runId: id,
                  providerInstanceId: instanceId,
                  occurredAt: yield* DateTime.now,
                  payload: {
                    ...ended!,
                    id,
                    ordinal: ended!.ordinal + 1,
                    status: "queued",
                    startedAt: null,
                    completedAt: null,
                  },
                },
              ],
            });
          }
          const shell = yield* orchestrator.getThreadShell(parentId);
          expect([shell?.activeRunId, shell?.status]).toEqual([
            null,
            next === "idle" ? "completed" : "queued",
          ]);
          const sent: Array<OrchestrationV2ServerCommand> = [];
          const server = yield* serveReal(sent, yield* McpServer.McpServer);
          // The id an older filler sent: T3's own task ids pass no request id check.
          const raw = { ...continueStopped, requestId: `room-${stoppedTaskId}` };
          expect((yield* server.room(operate, raw)).status).toBe(400);
          const first = yield* server.room(operate, continueStopped);
          expect(JSON.parse(first.text)).toMatchObject({ state: "continued" });
          const again = yield* server.room(operate, continueStopped);
          expect(JSON.parse(again.text)).toEqual(JSON.parse(first.text));
          const { subagents } = yield* orchestrator.getThreadRecords(parentId, ["subagents"]);
          expect(subagents.map((task) => task.id)).toEqual([
            stoppedTaskId,
            JSON.parse(first.text).taskId,
          ]);
          expect(sentThere).toHaveLength(linked ? 2 : 0);
          if (!linked) expect(yield* runsOf(subagents[0]!.childThreadId!)).toHaveLength(2);
          // The parent got no message and no run.
          expect(sent).toEqual([]);
          expect(yield* runsOf(parentId)).toHaveLength(next === "idle" ? 1 : 2);
        }).pipe(Effect.provide(layerRealTools(sentThere))),
      );
    },
  );

  it.effect(
    "make-room: under a stopped parent a child goes on, under a settled one it does not",
    () => {
      const sentThere: Array<unknown> = [];
      return provided(
        Effect.gen(function* () {
          const orchestrator = yield* Orchestrator.OrchestratorV2;
          const sink = yield* EventSink.EventSinkV2;
          yield* idleThread(parentId, (run) => stoppedChild(run, true));
          // A person stopped that run: the linked record takes nothing more under it.
          const [stopped] = yield* runsOf(parentId);
          const now = yield* DateTime.now;
          yield* sink.write({
            commandId: CommandId.make("command:person-stops"),
            events: [
              {
                id: EventId.make("event:person-stops"),
                type: "run.updated",
                threadId: parentId,
                runId: stopped!.id,
                providerInstanceId: instanceId,
                occurredAt: now,
                payload: { ...stopped!, status: "interrupted" },
              },
            ],
          });
          const sent: Array<OrchestrationV2ServerCommand> = [];
          const server = yield* serveReal(sent, yield* McpServer.McpServer);
          yield* orchestrator.dispatch({
            type: "thread.settle",
            threadId: parentId,
            commandId: CommandId.make("command:settle"),
          });
          const settled = yield* server.room(operate, continueStopped);
          expect(JSON.parse(settled.text).code).toBe("thread_not_sendable");
          expect([sent, sentThere]).toEqual([[], []]);
          yield* orchestrator.dispatch({
            type: "thread.unsettle",
            reason: "user",
            threadId: parentId,
            commandId: CommandId.make("command:unsettle"),
          });
          const continued = yield* server.room(operate, continueStopped);
          expect(JSON.parse(continued.text)).toMatchObject({ state: "continued" });
          // Woken for its run only: released with no turn.
          expect(sent.map((command) => command.type)).toEqual([
            "message.dispatch",
            "prepared-run.release",
          ]);
          expect((yield* runsOf(parentId)).map((run) => run.status)).toEqual([
            "interrupted",
            "completed",
          ]);
          expect(sentThere).toHaveLength(1);
        }).pipe(Effect.provide(layerRealTools(sentThere))),
      );
    },
  );

  it.effect("counts local runs and linked children of other parents only on request", () =>
    provided(
      Effect.gen(function* () {
        yield* idleThread(parentId);
        const other = ThreadId.make("thread:other");
        yield* recordTask(
          NodeId.make("node:linked"),
          other,
          "app_owned",
          EnvironmentId.make("env:other"),
        );
        yield* recordTask(NodeId.make("node:ended"), other);
        const server = yield* serveReal([], fakeMcp({ shell: null, dispatched: [], calls: [] }));
        expect(JSON.parse((yield* server.get(operate)).text)).not.toHaveProperty("accountAgents");
        const read = server
          .get(operate, `?parentThreadId=${parentId}&accountAgents=1`)
          .pipe(Effect.orDie);
        const remote = { providerInstanceId: instanceId, environmentId: "env:other" };
        yield* idleThread(other, () =>
          Effect.gen(function* () {
            const answer = JSON.parse((yield* read).text);
            expect(answer.children).toEqual([]);
            expect(answer.accountAgents).toEqual([
              remote,
              { providerInstanceId: instanceId, environmentId: null },
            ]);
          }),
        );
        expect(JSON.parse((yield* read).text).accountAgents).toEqual([remote]);
      }).pipe(Effect.provide(Layer.merge(layerReal, SqlitePersistence.layerMemory))),
    ),
  );

  it.effect("replays a cancelled remote start without a receipt despite a damaged sibling", () =>
    provided(
      Effect.gen(function* () {
        yield* idleThread(parentId);
        const sql = yield* SqlClient.SqlClient;
        const [local, remote] = FillerDelegate.fillerCommands(parentId, input.requestId);
        yield* recordTask(remote!.taskId);
        const broken = NodeId.make("node:broken");
        yield* recordTask(broken);
        const sent: Array<OrchestrationV2ServerCommand> = [];
        const store: Store = { shell: { activeRunId: "run:live" }, dispatched: [], calls: [] };
        const server = yield* serveReal(sent, fakeMcp(store));
        const listed = yield* server.get(operate);
        expect(JSON.parse(listed.text).children).toContainEqual(
          expect.objectContaining({ taskId: remote!.taskId, live: false }),
        );
        yield* sql`UPDATE orchestration_v2_projection_subagents SET payload_json = '{}' WHERE subagent_id = ${broken}`;
        expect((yield* server.get(operate)).status).toBe(503);
        const starts = yield* Effect.all(
          [server.post(operate, input), server.post(operate, input)],
          { concurrency: 2 },
        );
        for (const response of starts)
          expect(JSON.parse(response.text).taskId).toBe(remote!.taskId);
        expect(store.calls).toEqual([]);
        expect(sent).toEqual([]);
        yield* sql`UPDATE orchestration_v2_projection_subagents SET subagent_id = ${local!.taskId} WHERE subagent_id = ${broken}`;
        const failed = yield* server.post(operate, { ...input, lookupOnly: true });
        expect(JSON.parse(failed.text).code).toBe("orchestration_error");
      }).pipe(Effect.provide(Layer.merge(layerReal, SqlitePersistence.layerMemory))),
    ),
  );

  it.effect("fills missing selection fields from just the task returned by the delegate", () =>
    provided(
      Effect.gen(function* () {
        yield* idleThread(parentId);
        const sql = yield* SqlClient.SqlClient;
        const projections = yield* ProjectionStore.ProjectionStoreV2;
        const [local, remote] = FillerDelegate.fillerCommands(parentId, input.requestId);
        const taskId = local!.taskId;
        const server = yield* serveReal([], {
          callTool: () =>
            Effect.gen(function* () {
              yield* recordTask(taskId);
              yield* recordTask(remote!.taskId);
              yield* sql`UPDATE orchestration_v2_projection_subagents SET payload_json = '{}' WHERE subagent_id = ${remote!.taskId}`;
              return new McpSchema.CallToolResult({
                content: [],
                structuredContent: { taskId, model: "from-tool" },
              });
            }).pipe(
              Effect.provideService(ProjectionStore.ProjectionStoreV2, projections),
              Effect.orDie,
            ),
        });
        const response = yield* server.post(operate, input);
        expect(JSON.parse(response.text)).toMatchObject({
          state: "started",
          taskId,
          model: "from-tool",
          driverKind: "codex",
        });
      }).pipe(Effect.provide(Layer.merge(layerReal, SqlitePersistence.layerMemory))),
    ),
  );

  it.effect("only app-owned tasks under this parent count, with local first", () =>
    provided(
      Effect.gen(function* () {
        yield* idleThread(parentId);
        const other = ThreadId.make("thread:other");
        yield* idleThread(other);
        const [local, remote] = FillerDelegate.fillerCommands(parentId, input.requestId);
        yield* recordTask(local!.taskId, other);
        yield* recordTask(remote!.taskId, parentId, "provider_native");
        const server = yield* serveReal([], { callTool: () => Effect.die("unexpected start") });
        const lookup = () =>
          server
            .post(operate, { ...input, lookupOnly: true })
            .pipe(Effect.map((answer) => JSON.parse(answer.text)));
        expect((yield* lookup()).code).toBe("not_found");
        yield* recordTask(remote!.taskId);
        expect((yield* lookup()).taskId).toBe(remote!.taskId);
        yield* recordTask(local!.taskId);
        expect((yield* lookup()).taskId).toBe(local!.taskId);
      }).pipe(Effect.provide(layerReal)),
    ),
  );

  const autoSettleLead = Effect.fn("test.autoSettleLead")(function* () {
    yield* idleThread(parentId, undefined, true);
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    yield* orchestrator.dispatch({
      type: "thread.auto-settle",
      threadId: parentId,
      commandId: CommandId.make(`server:auto-settle:${parentId}:first`),
      snapshotAt: yield* DateTime.now,
    });
  });

  it.effect(
    "an explicit settle after an automatic one blocks even a start using an earlier list",
    () =>
      provided(
        Effect.gen(function* () {
          yield* autoSettleLead();
          const orchestrator = yield* Orchestrator.OrchestratorV2;
          const server = yield* serveReal([], { callTool: () => Effect.die("unexpected start") });
          expect(JSON.parse((yield* server.get(operate)).text).parentSettled).toBe(false);
          yield* orchestrator.dispatch({
            type: "thread.settle",
            threadId: parentId,
            commandId: CommandId.make("command:handover"),
          });
          expect(JSON.parse((yield* server.get(operate)).text)).toMatchObject({
            parentSettled: true,
            parentSettlement: "explicit",
          });
          expect(JSON.parse((yield* server.post(operate, input)).text).code).toBe(
            "thread_not_sendable",
          );
          expect(yield* runsOf(parentId)).toHaveLength(1);
        }).pipe(Effect.provide(layerReal)),
      ),
  );

  it.effect("reopens an auto-settled lead without a parent turn", () =>
    provided(
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const outbox = yield* EffectOutbox.EffectOutboxV2;
        yield* autoSettleLead();
        const runs = runsOf(parentId);
        const sent: Array<OrchestrationV2ServerCommand> = [];
        const turnStarts = (runId: RunId) =>
          outbox
            .listByCommandId(CommandId.make(`slot-filler:release:${runId}`))
            .pipe(
              Effect.map((effects) =>
                effects.filter((effect) => effect.request.type === "provider-turn.start"),
              ),
            );
        const seen: Array<string> = [];
        const mcp: FillerDelegate.FillerMcp = {
          callTool: () =>
            Effect.gen(function* () {
              const { runs: now } = yield* orchestrator.getThreadRecords(parentId, ["runs"]);
              const active = now.findLast(isActiveRun);
              seen.push(active?.status ?? "idle");
              if (active === undefined) {
                return {
                  isError: true,
                  content: [{ type: "text", text: JSON.stringify({ code: "parent_not_active" }) }],
                } as never;
              }
              expect(yield* turnStarts(active.id)).toEqual([]);
              const { commandId, taskId } = FillerDelegate.fillerCommands(parentId, "item-1:1")[0]!;
              yield* orchestrator.dispatch({
                type: "delegated_task.request",
                createdBy: "agent",
                creationSource: "mcp",
                commandId,
                parentThreadId: parentId,
                parentRunId: active.id,
                parentNodeId: active.rootNodeId!,
                task: "Read the brief.",
                modelSelection,
                runtimeMode: "full-access",
                interactionMode: "default",
                completionWake: "always",
              });
              return { content: [], structuredContent: { taskId } } as never;
            }).pipe(Effect.orDie),
        };
        const server = yield* serveReal(sent, mcp);
        expect((yield* server.post(operate, input)).status).toBe(200);
        expect((yield* orchestrator.getThreadShell(parentId))?.settledOverride).toBeNull();
        expect((yield* server.post(operate, input)).status).toBe(200);
        expect(seen).toEqual(["preparing"]);
        expect(sent.map((command) => command.type)).toEqual([
          "message.dispatch",
          "prepared-run.release",
        ]);
        const woken = (yield* runs).at(-1)!;
        expect(woken.status).toBe("completed");
        expect(yield* turnStarts(woken.id)).toHaveLength(0);
        const { subagents } = yield* orchestrator.getThreadRecords(parentId, ["subagents"]);
        expect(subagents.map((child) => child.runId)).toEqual([woken.id]);
      }).pipe(Effect.provide(layerReal)),
    ),
  );

  // An automatic update keeps every `preparing` run over its restart, and only prepares worktrees again.
  it.effect(
    "a wake still held at an update's restart is let go once the next server is active",
    () =>
      provided(
        Effect.gen(function* () {
          const orchestrator = yield* Orchestrator.OrchestratorV2;
          const worktreeThread = ThreadId.make("thread:worktree");
          yield* idleThread(parentId);
          yield* idleThread(worktreeThread);
          // As the filler sent it when the old server stopped: its ids are the stored format.
          yield* orchestrator.dispatch({
            type: "message.dispatch",
            createdBy: "agent",
            creationSource: "server",
            commandId: CommandId.make(`slot-filler:wake:${parentId}:item-1:1:7`),
            threadId: parentId,
            messageId: MessageId.make(`message:slot-filler:${parentId}:item-1:1:7`),
            text: "About to start",
            attachments: [],
            dispatchMode: { type: "defer_start" },
          });
          // T3's own held run, waiting for its worktree.
          yield* orchestrator.dispatch({
            type: "message.dispatch",
            ...creation,
            commandId: CommandId.make("command:worktree"),
            threadId: worktreeThread,
            messageId: MessageId.make("message:worktree"),
            text: "in a worktree",
            attachments: [],
            dispatchMode: {
              type: "defer_start",
              workspaceStrategy: { type: "worktree", baseRef: "main", startFromOrigin: false },
            },
          });
          const last = (threadId: ThreadId) => Effect.map(runsOf(threadId), (runs) => runs.at(-1)!);
          const woken = yield* last(parentId);
          const worktree = yield* last(worktreeThread);

          // The next server: T3's real recovery and held work, with the update's marker.
          const marker = yield* WorkAdmission.memoryUpdateHoldStore;
          yield* marker.write({
            heldAt: DateTime.formatIso(yield* DateTime.now),
            targetVersion: "next",
          });
          const gate = yield* WorkAdmission.makeWorkAdmissionGate({ marker });
          const resumed: Array<RunId> = [];
          // ThreadLaunchService.prepareRun returns at once for a run without a workspacePreparation.
          yield* gate.setPreparationResumer(({ runId }) =>
            Effect.sync(() => void resumed.push(runId)),
          );
          const recovery = yield* ProviderRuntimeRecovery.make.pipe(
            Effect.provide(
              Layer.mergeAll(
                ServerSettingsService.ServerSettingsService.layerTest(),
                IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
              ),
            ),
            Effect.provideService(WorkAdmission.WorkAdmission, gate),
          );
          const active = yield* Deferred.make<void>();
          const sent: Array<OrchestrationV2ServerCommand> = [];
          const start = serveReal(sent, { callTool: () => Effect.die("nothing is asked") }).pipe(
            Effect.provideService(WorkAdmission.WorkAdmission, gate),
            Effect.provideService(ServerActivation, Deferred.await(active)),
          );
          yield* start;
          yield* recovery.reconcile("startup");
          yield* gate.startHeldWork;
          expect(new Set(resumed)).toEqual(new Set([woken.id, worktree.id]));
          expect((yield* last(parentId)).status).toBe("preparing");
          expect(sent).toEqual([]);

          yield* Deferred.succeed(active, undefined);
          const settled = Effect.forEach(Array.from({ length: 200 }), () => Effect.yieldNow, {
            discard: true,
          });
          yield* settled;
          expect((yield* last(parentId)).status).toBe("starting");
          expect(sent).toMatchObject([{ type: "prepared-run.release", runId: woken.id }]);
          expect((yield* last(worktreeThread)).status).toBe("preparing");
          // Started again with nothing held: nothing is sent.
          yield* start;
          yield* settled;
          expect(sent).toHaveLength(1);
        }).pipe(Effect.provide(layerReal)),
      ),
  );

  /** The real orchestrator whose next `failNext` reads made only to plan a message fail: T3 then stores a "rejected" receipt. */
  const failingReads = () => {
    const reads = { failNext: 0 };
    const layerFailing = layerRealWith((store) => ({
      ...store,
      getNextTurnItemOrdinal: (threadId) =>
        Effect.suspend(() => {
          if (reads.failNext === 0) return store.getNextTurnItemOrdinal(threadId);
          reads.failNext -= 1;
          return Effect.fail(
            new ProjectionStore.ProjectionStoreReadError({ threadId, cause: "database is locked" }),
          );
        }),
    }));
    return { reads, layerFailing };
  };

  it.effect("a held alert whose send meets one failed read is delivered exactly once", () => {
    const { reads, layerFailing } = failingReads();
    return provided(
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const receipts = yield* CommandReceiptStore.CommandReceiptStoreV2;
        yield* idleThread(parentId);
        const slots: Store = {
          shell: { activeRunId: null },
          dispatched: [],
          calls: [],
          slotsFull: true,
        };
        const sent: Array<OrchestrationV2ServerCommand> = [];
        const server = yield* serveReal(
          sent,
          { callTool: () => Effect.die("nothing is asked") },
          layerGate(slots),
        );
        const note = { parentThreadId: parentId, requestId: "alert-1", text: "[kit] m: drift" };
        const ask = server
          .notify(operate, note)
          .pipe(Effect.map((answer) => JSON.parse(answer.text)));
        const delivered = orchestrator
          .getThreadRecords(parentId, ["messages"])
          .pipe(
            Effect.map(({ messages }) => messages.filter((message) => message.text === note.text)),
          );
        expect(yield* ask).toEqual({ state: "sent", held: true });

        slots.slotsFull = false;
        reads.failNext = 1;
        yield* TestClock.adjust("5 seconds");
        expect(reads.failNext).toBe(0);
        expect(sent).toHaveLength(1);
        const receipt = yield* receipts.getByCommandId(sent[0]!.commandId);
        expect(Option.getOrThrow(receipt).status).toBe("rejected");
        expect(yield* delivered).toEqual([]);
        const askedMeanwhile = yield* ask;

        yield* TestClock.adjust("5 seconds");
        expect(yield* delivered).toHaveLength(1);
        expect(askedMeanwhile).toEqual({ state: "sent", held: true });
        // Later passes, and the same request again, send no second one.
        yield* TestClock.adjust("1 minute");
        expect(yield* ask).toEqual({ state: "sent" });
        expect(yield* delivered).toHaveLength(1);
      }).pipe(Effect.provide(layerFailing)),
    );
  });

  it.effect(
    "a direct alert that meets one failed read: 503, then sent once when asked again",
    () => {
      const { reads, layerFailing } = failingReads();
      return provided(
        Effect.gen(function* () {
          const orchestrator = yield* Orchestrator.OrchestratorV2;
          yield* idleThread(parentId);
          const server = yield* serveReal([], { callTool: () => Effect.die("nothing is asked") });
          const note = { parentThreadId: parentId, requestId: "alert-1", text: "[kit] m: drift" };
          const status = server.notify(operate, note).pipe(Effect.map((answer) => answer.status));
          const delivered = orchestrator
            .getThreadRecords(parentId, ["messages"])
            .pipe(
              Effect.map(({ messages }) =>
                messages.filter((message) => message.text === note.text),
              ),
            );
          reads.failNext = 1;
          expect(yield* status).toBe(503);
          expect(reads.failNext).toBe(0);
          expect(yield* delivered).toEqual([]);
          expect(yield* status).toBe(200);
          expect(yield* status).toBe(200);
          expect(yield* delivered).toHaveLength(1);
        }).pipe(Effect.provide(layerFailing)),
      );
    },
  );

  it.effect(
    "a held task question whose send meets one failed read, then a restart, is delivered exactly once",
    () => {
      const { reads, layerFailing } = failingReads();
      return provided(
        Effect.gen(function* () {
          const orchestrator = yield* Orchestrator.OrchestratorV2;
          const projections = yield* ProjectionStore.ProjectionStoreV2;
          const receipts = yield* CommandReceiptStore.CommandReceiptStoreV2;
          const sink = yield* EventSink.EventSinkV2;
          const config = yield* ServerConfig.ServerConfig;
          // The parent delegates a task in its first turn and is idle when the child asks.
          yield* idleThread(parentId, (run) =>
            orchestrator.dispatch({
              type: "delegated_task.request",
              commandId: CommandId.make("command:delegate"),
              parentThreadId: parentId,
              parentRunId: run.id,
              parentNodeId: run.rootNodeId!,
              task: "Research the sources",
              completionWake: "always",
              modelSelection,
              runtimeMode: "full-access",
              interactionMode: "default",
              createdBy: "agent",
              creationSource: "mcp",
            }),
          );
          const { subagents } = yield* orchestrator.getThreadRecords(parentId, ["subagents"]);
          const childId = subagents[0]!.childThreadId!;
          const childRun = (yield* runsOf(childId))[0]!;
          const now = yield* DateTime.now;
          const question = {
            id: EventId.make("event:question"),
            type: "runtime-request.updated",
            threadId: childId,
            runId: childRun.id,
            occurredAt: now,
            payload: {
              id: RuntimeRequestId.make("request:question"),
              nodeId: childRun.rootNodeId!,
              providerTurnId: null,
              nativeRequestRef: null,
              kind: "user_input",
              status: "pending",
              responseCapability: { type: "message" },
              createdAt: now,
              resolvedAt: null,
            },
          } satisfies OrchestrationV2DomainEvent;
          yield* sink.write({ events: [question] });

          const slots: Store = {
            shell: { activeRunId: null },
            dispatched: [],
            calls: [],
            slotsFull: true,
          };
          /** A server's workers over the same database and state folder, until its scope closes. */
          const start = Effect.fn("test.startWorkers")(function* () {
            const scope = yield* Scope.make();
            const services = yield* Layer.buildWithMemoMap(
              DelegatedTaskQuestionReactor.layer.pipe(
                Layer.provide(WorkerWakeSlots.layerOver),
                Layer.provide(
                  Layer.mergeAll(
                    layerGate(slots),
                    Layer.succeed(Orchestrator.OrchestratorV2, orchestrator),
                    Layer.succeed(ProjectionStore.ProjectionStoreV2, projections),
                    Layer.succeed(ServerConfig.ServerConfig, config),
                    ServerSettingsService.ServerSettingsService.layerTest(),
                  ),
                ),
                Layer.provide(NodeServices.layer),
              ),
              yield* Layer.makeMemoMap,
              scope,
            );
            const reactor = Context.get(
              services,
              DelegatedTaskQuestionReactor.DelegatedTaskQuestionReactor,
            );
            return { ask: reactor.handle(question), stop: Scope.close(scope, Exit.void) };
          });
          const key = `delegated-task-question:${parentId}:${question.payload.id}`;
          const delivered = orchestrator
            .getThreadRecords(parentId, ["messages"])
            .pipe(
              Effect.map(({ messages }) =>
                messages.filter((message) => message.notification !== undefined),
              ),
            );

          const first = yield* start();
          yield* first.ask;
          expect(yield* delivered).toEqual([]);
          slots.slotsFull = false;
          reads.failNext = 1;
          yield* TestClock.adjust("5 seconds");
          expect(reads.failNext).toBe(0);
          const receipt = yield* receipts.getByCommandId(CommandId.make(`server:${key}`));
          expect(Option.getOrThrow(receipt).status).toBe("rejected");
          expect(yield* delivered).toEqual([]);

          // Stopped before the next try: the next server sends it, under the message id T3 finds it by.
          yield* first.stop;
          const second = yield* start();
          yield* TestClock.adjust("5 seconds");
          expect((yield* delivered).map((message) => message.id)).toEqual([`message:${key}`]);
          // Later passes, the same question again and one more start send no second one.
          yield* TestClock.adjust("1 minute");
          yield* second.ask;
          yield* second.stop;
          const third = yield* start();
          yield* third.ask;
          yield* TestClock.adjust("1 minute");
          yield* third.stop;
          expect(yield* delivered).toHaveLength(1);
          expect((yield* runsOf(parentId)).length).toBe(2);
        }).pipe(Effect.provide(layerFailing)),
      );
    },
  );
});
