// Fork (issue 881): the parent is told once. Upstream's delivery asks `withLimitNote`; the records
// live on disk. Every stop still wakes the parent: only the task's result text changes.
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  NodeId,
  type OrchestrationV2Run,
  type OrchestrationV2Subagent,
  ProviderDriverKind,
  ProviderInstanceId,
  RunId,
  type ServerProvider,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import { TestClock } from "effect/testing";

import * as ServerConfig from "../config.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import { approvalSha } from "./guardApprovals/guardApprovalsStore.ts";
import { makeNeedsYouStore } from "./needsYou/needsYouStore.ts";
import { recordStep } from "./needsYou/needsYouSteps.ts";
import {
  LIMIT_REPORTS_FILE,
  type LimitNoteInput,
  limitAccountKey,
  make,
} from "./limitReportDelivery.ts";

const parent = ThreadId.make("thread:orchestrator");
const main = ProviderInstanceId.make("claude_main");
const mainTwin = ProviderInstanceId.make("claude_main_twin");
const second = ProviderInstanceId.make("claude_second");
const driver = ProviderDriverKind.make("claudeAgent");
const now = DateTime.makeUnsafe("2026-11-29T10:00:05.000Z");
const resetAt = "2026-11-29T15:00:00.000Z";
const message = "Out of usage.";

const providerOf = (instanceId: ProviderInstanceId, email: string): ServerProvider =>
  ({
    instanceId,
    driver,
    enabled: true,
    installed: true,
    version: "1.0.0",
    status: "ready",
    auth: { status: "authenticated", email },
    checkedAt: DateTime.formatIso(now),
    models: [],
    slashCommands: [],
    skills: [],
  }) as unknown as ServerProvider;

/** main and its twin are one login; second is another. */
const providers = [
  providerOf(main, "one@example.com"),
  providerOf(mainTwin, "ONE@example.com"),
  providerOf(second, "two@example.com"),
];

/** What the projection store holds: the children's runs and errors. */
interface World {
  readonly runs: Map<ThreadId, Array<OrchestrationV2Run>>;
  readonly errors: Map<ThreadId, Array<unknown>>;
  reads: number;
}

const makeWorld = (): World => ({ runs: new Map(), errors: new Map(), reads: 0 });

const projectionStoreOf = (world: World) =>
  Layer.mock(ProjectionStore.ProjectionStoreV2)({
    getThreadRecords: ((threadId: ThreadId) =>
      Effect.sync(() => {
        world.reads += 1;
        return {
          runs: world.runs.get(threadId) ?? [],
          turnItems: world.errors.get(threadId) ?? [],
        };
      })) as unknown as ProjectionStore.ProjectionStoreV2["Service"]["getThreadRecords"],
  });

const layerOf = (world: World, options?: { readonly on?: boolean }) =>
  Layer.mergeAll(
    ServerConfig.layerTest(process.cwd(), { prefix: "t3-limit-report-" }),
    ServerSettings.layerTest({ limitReportOnce: options?.on ?? true }),
    projectionStoreOf(world),
    Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed(providers) }),
  ).pipe(Layer.provideMerge(NodeServices.layer));

interface StopOptions {
  readonly instanceId?: ProviderInstanceId;
  readonly failureClass?: string;
  readonly status?: OrchestrationV2Subagent["status"];
  readonly runStatus?: OrchestrationV2Run["status"];
  readonly result?: string;
}

/** A task of the parent whose child's last run ended (on a usage limit unless told otherwise). */
const stopOf = (world: World, name: string, options: StopOptions = {}) => {
  const childThreadId = ThreadId.make(`thread:child-${name}`);
  const instanceId = options.instanceId ?? main;
  const run = {
    id: RunId.make(`run:child-${name}`),
    threadId: childThreadId,
    ordinal: 1,
    providerInstanceId: instanceId,
    rootNodeId: null,
    status: options.runStatus ?? "failed",
    requestedAt: now,
    startedAt: now,
    completedAt: now,
  } as unknown as OrchestrationV2Run;
  world.runs.set(childThreadId, [run]);
  world.errors.set(childThreadId, [
    {
      id: `turn-item:child-${name}-error`,
      type: "error",
      runId: run.id,
      nodeId: null,
      ordinal: 1,
      status: "failed",
      updatedAt: now,
      failure: {
        class: options.failureClass ?? "usage_limit",
        message,
        code: null,
        retryable: null,
        resetAt,
      },
    },
  ]);
  return {
    id: NodeId.make(`node:task-${name}`),
    threadId: parent,
    runId: RunId.make("run:parent"),
    origin: "app_owned",
    providerInstanceId: instanceId,
    childThreadId,
    title: `Task ${name}`,
    completionWake: "always",
    status: options.status ?? "failed",
    result: options.result ?? message,
  } as unknown as OrchestrationV2Subagent;
};

/** Asks as upstream's delivery does; the result the parent's wake and task_status then show. */
const resultOf = (
  task: OrchestrationV2Subagent,
  parent: { readonly archived?: boolean; readonly cohort?: "open" | "stopped" } = {},
) =>
  Effect.gen(function* () {
    const delivery = yield* make;
    const input = {
      parentProjection: {
        thread: { archivedAt: parent.archived ? now : null, deletedAt: null },
      } as unknown as LimitNoteInput["parentProjection"],
      parentRun: {
        delegatedCompletion:
          parent.cohort === undefined ? undefined : { disposition: parent.cohort },
      } as unknown as LimitNoteInput["parentRun"],
      task,
      updatedTask: task,
      now,
      other: "kept",
    };
    const out = yield* delivery.withLimitNote(input);
    // Upstream's other fields go through untouched; an unchanged result gives the same input.
    assert.equal(out.other, "kept");
    if (out.updatedTask.result === task.result) assert.strictEqual(out, input);
    return out.updatedTask.result;
  });

const recordsOnDisk = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const config = yield* ServerConfig.ServerConfig;
  const file = path.join(config.stateDir, LIMIT_REPORTS_FILE);
  if (!(yield* fs.exists(file))) return undefined;
  return yield* fs.readFileString(file);
});

const recordsFile = Effect.gen(function* () {
  const path = yield* Path.Path;
  return path.join((yield* ServerConfig.ServerConfig).stateDir, LIMIT_REPORTS_FILE);
});

const report =
  `Limit report: account claude_main is out of usage until ${resetAt}. ` +
  "Other tasks of this thread that stop on this account before then say so in one line.";
const referenceTo = (taskId: string) =>
  `Limit report: stopped on account claude_main, out of usage until ${resetAt} ` +
  `(reported with task ${taskId}).`;

describe("limitReportDelivery withLimitNote", () => {
  it.effect("is off by default: every result stays upstream's, nothing is read or written", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      assert.equal(yield* resultOf(stopOf(world, "a")), message);
      assert.equal(yield* resultOf(stopOf(world, "b")), message);
      assert.isUndefined(yield* recordsOnDisk);
      assert.equal(world.reads, 0);
    }).pipe(Effect.provide(layerOf(world, { on: false })));
  });

  it.effect("reports the first limit stop, then later stops on the account refer to it", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      const first = stopOf(world, "a");
      assert.equal(yield* resultOf(first), `${message}\n\n${report}`);
      const records = JSON.parse((yield* recordsOnDisk)!);
      assert.equal(records.version, 1);
      assert.deepEqual(
        records.records.map((record: Record<string, unknown>) => [
          record.parentThreadId,
          record.accountKey,
          record.reportedTaskId,
          record.quietTaskIds,
          record.quietUntil,
        ]),
        [[parent, "login:claudeAgent:one@example.com", first.id, [], resetAt]],
      );
      const before = yield* recordsOnDisk;

      // A later stop gets one line in place of the account's message; what it wrote stays.
      const later = stopOf(world, "b", {
        result: `${message}\n\nLast assistant message before the run failed:\n\nHalf done.`,
      });
      assert.equal(
        yield* resultOf(later),
        `${referenceTo(first.id)}\n\nLast assistant message before the run failed:\n\nHalf done.`,
      );
      // Another instance of the same login shares its limits; another login is reported apart.
      assert.equal(
        yield* resultOf(stopOf(world, "c", { instanceId: mainTwin })),
        referenceTo(first.id),
      );
      assert.include(yield* resultOf(stopOf(world, "d", { instanceId: second })), "claude_second");
      // A reference writes nothing.
      assert.equal(JSON.parse((yield* recordsOnDisk)!).records.length, 2);
      assert.include(before!, first.id);
    }).pipe(Effect.provide(layerOf(world)));
  });

  it.effect(
    "runs again or stopped half-way: a noted result stays as it is, a lost one is noted the same",
    () => {
      const world = makeWorld();
      return Effect.gen(function* () {
        const first = stopOf(world, "a");
        const reported = yield* resultOf(first);
        const later = stopOf(world, "b");
        const referred = yield* resultOf(later);
        const before = yield* recordsOnDisk;
        // Planned again with the stored result (a held wake, a recovery): unchanged.
        assert.equal(yield* resultOf({ ...first, result: reported }), reported);
        assert.equal(yield* resultOf({ ...later, result: referred }), referred);
        // The server stopped after the record was written, before the result was stored: the
        // task planned again with upstream's result gets the same report, and nothing is written.
        assert.equal(yield* resultOf(first), reported);
        assert.equal(yield* resultOf(later), referred);
        assert.equal(yield* recordsOnDisk, before);
      }).pipe(Effect.provide(layerOf(world)));
    },
  );

  it.effect("leaves a stop that is not a usage limit, or that upstream wakes no parent for", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      yield* resultOf(stopOf(world, "a"));
      for (const options of [
        { failureClass: "provider_error" },
        { status: "completed" as const },
        { runStatus: "completed" as const },
        { status: "cancelled" as const },
      ]) {
        assert.equal(yield* resultOf(stopOf(world, "b", options)), message);
      }
      // Handled already (an older build stored it delivered, say), or no parent to tell.
      const delivered = {
        ...stopOf(world, "d"),
        completionDelivery: { state: "delivered", observedByRunId: null },
      } as unknown as OrchestrationV2Subagent;
      assert.equal(yield* resultOf(delivered), message);
      assert.equal(yield* resultOf(stopOf(world, "e"), { archived: true }), message);
      assert.equal(yield* resultOf(stopOf(world, "f"), { cohort: "stopped" }), message);
      assert.include(yield* resultOf(stopOf(world, "g"), { cohort: "open" }), "(reported with");
      // A message this does not know (another error came last, say) is kept as it is.
      assert.equal(yield* resultOf(stopOf(world, "c", { result: "Other text." })), "Other text.");
    }).pipe(Effect.provide(layerOf(world)));
  });

  it.effect(
    "old or empty state: no file, a broken file, bad entries or an old build's records",
    () => {
      const world = makeWorld();
      return Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const file = yield* recordsFile;
        // A file that is not JSON (cut off by a crash, say) reads as no records and is replaced.
        yield* fs.writeFileString(file, "not json");
        assert.include(yield* resultOf(stopOf(world, "a")), report);
        assert.equal(JSON.parse((yield* recordsOnDisk)!).records.length, 1);

        // An older build's record (tasks it kept quiet listed) still counts: the stop refers to it.
        const old = {
          id: "old",
          parentThreadId: parent,
          accountKey: "login:claudeAgent:one@example.com",
          instanceId: main,
          quietUntil: resetAt,
          resetKnown: true,
          reportedAt: DateTime.formatIso(now),
          reportedTaskId: "node:task-old",
          quietTaskIds: ["node:task-quiet"],
        };
        yield* fs.writeFileString(file, JSON.stringify({ version: 1, records: [old, { id: 1 }] }));
        assert.equal(yield* resultOf(stopOf(world, "b")), referenceTo("node:task-old"));

        // A newer version's file is not used and kept for that version.
        const newer = JSON.stringify({ version: 2, records: [] });
        yield* fs.writeFileString(file, newer);
        assert.equal(yield* resultOf(stopOf(world, "c")), message);
        assert.equal(yield* fs.readFileString(file), newer);
      }).pipe(Effect.provide(layerOf(world)));
    },
  );

  // live: on Windows the write is tried again for a while, which a test clock never ends.
  it.live("a store that cannot be written leaves every result as upstream's", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      // A folder where the file should be: it can be neither read nor written.
      yield* fs.makeDirectory(yield* recordsFile);
      assert.equal(yield* resultOf(stopOf(world, "a")), message);
      assert.equal(yield* resultOf(stopOf(world, "b")), message);
    }).pipe(Effect.provide(layerOf(world)));
  });
});

describe("the cards a finished helper left open", () => {
  it.effect("its result names each and what becomes of it, once, also with the setting off", () => {
    const world = makeWorld();
    return Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const { stateDir } = yield* ServerConfig.ServerConfig;
      const quiet = stopOf(world, "quiet", { status: "completed", result: "Done." });
      assert.equal(yield* resultOf(quiet), "Done.");

      const task = stopOf(world, "cards", { status: "completed", result: "Done." });
      const childThreadId = task.childThreadId!;
      const nowMs = DateTime.toEpochMillis(now);
      yield* TestClock.setTime(nowMs);
      const command = "a refused command";
      const requests = path.join(stateDir, "guard-approvals", "requests");
      yield* fs.makeDirectory(requests, { recursive: true, mode: 0o700 });
      yield* fs.chmod(path.dirname(requests), 0o700);
      for (const [id, createdAt] of [
        ["aaaaaaaaaaaaaaaa", nowMs - 5000],
        ["bbbbbbbbbbbbbbbb", nowMs - 1000],
      ] as const) {
        yield* fs.writeFileString(
          path.join(requests, `${id}.json`),
          JSON.stringify({
            version: 1,
            id,
            guard: "actions-disable-guard",
            threadId: childThreadId,
            command,
            commandSha256: approvalSha(command, []),
            cwd: "/work",
            reason: "refused",
            createdAt,
          }),
          { mode: 0o600 },
        );
      }
      yield* (yield* makeNeedsYouStore).update((records) => {
        const step = {
          threadId: childThreadId,
          step: "Sign in",
          why: "",
          ask: { blocks: "more", until: "the login is renewed" } as const,
          now: nowMs,
          newId: "step_1",
        };
        const result = recordStep(records, step);
        return { records: result.type === "recorded" ? result.records : null, answer: null };
      });
      world.errors.set(
        childThreadId,
        ["reasoning", "command_execution"].map((type, ordinal) => ({
          type,
          ordinal,
          startedAt: DateTime.makeUnsafe(nowMs - 3000 + ordinal),
        })),
      );
      const result = (yield* resultOf(task)) ?? "";
      assert.match(result, /^Done\.\n\n\[open cards\]/);
      // An older guard kit filed both by itself: the one the task went on without was never a card.
      assert.notMatch(result, /a{16}/);
      assert.match(result, /request b{16} \(actions-disable-guard\): shown to the owner/);
      assert.match(
        result,
        /step step_1 "Sign in": shown to the owner until "the login is renewed"/,
      );
      // The command itself may hold anything: it never enters the result.
      assert.notInclude(result, command);
      assert.equal(yield* resultOf({ ...task, result }), result);
      // A task still open, or a parent that is gone, gets no note.
      assert.equal(yield* resultOf({ ...task, status: "running" }), "Done.");
      assert.equal(yield* resultOf(task, { archived: true }), "Done.");
    }).pipe(Effect.provide(layerOf(world, { on: false })));
  });
});

describe("limitAccountKey", () => {
  it("keys a login once across its instances, and an unknown login by its instance", () => {
    assert.equal(limitAccountKey(providers, main), limitAccountKey(providers, mainTwin));
    assert.notEqual(limitAccountKey(providers, main), limitAccountKey(providers, second));
    assert.equal(limitAccountKey(providers, ProviderInstanceId.make("codex")), "instance:codex");
  });
});
