/**
 * Fork (supervisor steps 4-5): the tick over the server's records and its own files. The state
 * question: a restart keeps the measured gaps and the told keys (also one stopped mid-delivery), an
 * unreadable source gives no row and is named, the setting off in between starts the count again,
 * and a card for work an agent can handle, also one already up from before a restart, is withdrawn.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import {
  type ForkSupervisorDryRun,
  IssueOperationError,
  IssueTrackerKind,
  ProjectId,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as TestClock from "effect/testing/TestClock";

import { ServerConfig } from "../../config.ts";
import * as IssueService from "../../issue/IssueService.ts";
import * as CommandReceiptStore from "../../orchestration-v2/CommandReceiptStore.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderSessionManager from "../../orchestration-v2/ProviderSessionManager.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../../peer/PeerLinks.ts";
import * as ProcessRunner from "../../processRunner.ts";
import * as PullRequestService from "../../pullRequest/PullRequestService.ts";
import * as SlotGate from "../../slots/SlotGate.ts";
import { ServerSettingsService } from "../../serverSettings.ts";
import { WAIT_STORE_FILE } from "../../waits/WaitStore.ts";
import * as HeadLedger from "../budgets/headLedger.ts";
import * as PromptIndex from "../promptIndex.ts";
import * as DelegatedResultsStore from "../delegatedResults/DelegatedResultsStore.ts";
import { makeNeedsYouStore, NEEDS_YOU_STEPS_FILE } from "../needsYou/needsYouStore.ts";
import { recordStep } from "../needsYou/needsYouSteps.ts";
import { DRY_RUN_FILE, encodeDryRun, readDryRun } from "./dryRun.ts";
import * as Supervisor from "./Supervisor.ts";

const P = ThreadId.make("p");
const C = ThreadId.make("c");
const REPORT = "report_undelivered:thread:c:t@c-r1";
const sha = (char: string) => char.repeat(40);
const PULL = { host: "github.com", repository: "o/r", number: 7 };
const LOOP = `task_looping:pr:o/r#7:${sha("c")}`;

interface Comment {
  readonly author: { readonly login: string };
  readonly body: string;
  readonly createdAt: string;
}

/** What the threads were sent, and which are archived; a test changes it between ticks. */
interface Threads {
  readonly sent: Array<{
    readonly threadId: string;
    readonly messageId: string;
    readonly text: string;
  }>;
  /** Child `c` runs in the linked environment `mac`. */
  linked: boolean;
  /** No agent slot is free, and the places in the slot gate's line. */
  slotsFull: boolean;
  line: ReadonlyArray<string>;
  readonly archived: Set<string>;
  /** The task's result was taken: the judge gives nothing more. */
  delivered: boolean;
  /** Runs after each thread's first, `<thread>-r1`. */
  readonly runs: Map<string, ReadonlyArray<string>>;
  /** The child's report, and the head of PR o/r#7 each forge read gives. */
  report: string;
  readonly heads: Array<string>;
  readonly pages: Array<unknown>;
  /** The parent read the child with `t3_thread_read` after its run ended. */
  readByParent: boolean;
  /** Provider-thread reads performed by `awaitsBackground`, for assertions. */
  readonly providerThreadReads: Array<ThreadId>;
  /** Pending-background candidates returned by the store (`null` simulates a store read error). */
  pendingCandidates: ReadonlySet<ThreadId> | null;
  /** Provider threads returned per child ID by `getThreadRecords(..., ["providerThreads"])`. */
  readonly providerThreads: Map<ThreadId, ReadonlyArray<unknown>>;
  /** Live session IDs (`null` entry in map simulates an unreadable session). */
  readonly liveSessions: Map<string, boolean | null>;
  /** Optional extra tasks beyond the default `t` -> `c`. */
  readonly extraTasks: Array<{
    readonly id: string;
    readonly parent: ThreadId;
    readonly child: ThreadId;
    readonly status: string;
    readonly delivery: string;
  }>;
  /** Override run status per thread (`running` exercises ended-only selection). */
  readonly runStatus: Map<string, string>;
  /** Runs of `runs` that were cancelled while queued: they never started. */
  readonly neverStarted: Set<string>;
}
const threadsState = (): Threads => ({
  sent: [],
  linked: false,
  slotsFull: false,
  line: [],
  archived: new Set(),
  delivered: false,
  runs: new Map(),
  report: "Done.",
  heads: [],
  pages: [],
  readByParent: false,
  providerThreadReads: [],
  pendingCandidates: new Set(),
  providerThreads: new Map(),
  liveSessions: new Map(),
  extraTasks: [],
  runStatus: new Map(),
  neverStarted: new Set(),
});

/**
 * Child `c` ended with a report that its parent `p` never got. With `comments`, `c` also opened
 * PR o/r#7, and those are its comments.
 */
const world = (
  unread: Set<ThreadId>,
  comments?: ReadonlyArray<Comment>,
  state: Threads = threadsState(),
) =>
  Layer.mergeAll(
    Layer.mock(DelegatedResultsStore.DelegatedResultsStore)({
      supervisedTasks: () =>
        Effect.succeed([
          {
            id: "t",
            parent: P,
            child: state.linked ? null : C,
            ...(state.linked
              ? {
                  remote: { environmentId: "mac", threadId: C, runId: "c-r1" },
                  endedAt: Date.parse("2026-12-22T01:00:00.000Z"),
                }
              : {}),
            status: "completed",
            get delivery() {
              return state.delivered ? "delivered" : "pending";
            },
            result: state.linked,
            prompt: null,
          },
          ...state.extraTasks.map((entry) => ({
            ...entry,
            result: false,
            prompt: null,
          })),
        ]),
      taskReport: () =>
        Effect.succeed({
          prompt: "Fix it.",
          result: null,
          startedAt: "2026-12-22T00:00:00.000Z",
          completedAt: null,
        }),
    }),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      listActiveShellIndex: () => Effect.succeed([]),
      getThreadShell: (threadId) =>
        unread.has(threadId)
          ? Effect.fail("unreadable" as never)
          : Effect.succeed({
              id: threadId,
              projectId: "proj",
              archivedAt: state.archived.has(threadId) ? "2026-12-22T00:00:00.000Z" : null,
              deletedAt: null,
              status: "idle",
              lineage: { relationshipToParent: null, parentThreadId: null },
              modelSelection: { instanceId: "codex" },
            } as never),
      getMessagesById: ((threadId: ThreadId, ids: ReadonlyArray<string>) =>
        Effect.succeed(
          new Map(
            state.sent
              .filter((entry) => entry.threadId === threadId && ids.includes(entry.messageId))
              .map((entry) => [entry.messageId, entry]),
          ),
        )) as never,
      sendToThread: ((input: { threadId: ThreadId; messageId: string; text: string }) =>
        Effect.sync(() => {
          const { threadId, messageId, text } = input;
          state.sent.push({ threadId, messageId, text });
          return {};
        })) as never,
      getThreadRecords: ((threadId: ThreadId, fields: ReadonlyArray<string>) =>
        Effect.sync(() => {
          if (fields.includes("providerThreads") && !fields.includes("providerSessions")) {
            state.providerThreadReads.push(threadId);
          }
          // The parent's tasks whose result is still out.
          if (fields.includes("subagents")) {
            const task = (id: string, child: ThreadId, linked: boolean, delivery: string) => ({
              id,
              origin: "app_owned",
              status: "completed",
              childThreadId: linked ? null : child,
              ...(linked ? { remoteChild: { environmentId: "mac", threadId: child } } : {}),
              completedAt: DateTime.makeUnsafe("2026-12-22T01:00:00.000Z"),
              completionDelivery: { state: delivery },
            });
            return {
              subagents: [
                ...(state.delivered ? [] : [task("t", C, state.linked, "pending")]),
                ...state.extraTasks
                  .filter((entry) => entry.delivery === "pending")
                  .map((entry) => task(entry.id, entry.child, false, entry.delivery)),
              ],
            };
          }
          return fields.includes("messages")
            ? { messages: [{ text: state.report }] }
            : fields.includes("providerThreads")
              ? {
                  providerThreads: state.providerThreads.get(threadId) ?? [],
                  ...(fields.includes("providerSessions")
                    ? {
                        providerSessions: [...state.liveSessions.keys()].map((id) => ({ id })),
                      }
                    : {}),
                }
              : fields.includes("turnItems")
                ? {
                    turnItems:
                      threadId === P && state.readByParent
                        ? [
                            {
                              type: "dynamic_tool",
                              status: "completed",
                              toolName: "mcp__t3-code__t3_thread_read",
                              input: { threadId: C },
                              completedAt: DateTime.makeUnsafe("2026-12-22T02:00:00.000Z"),
                              updatedAt: DateTime.makeUnsafe("2026-12-22T02:00:00.000Z"),
                            },
                          ]
                        : [],
                  }
                : {
                    runs: [`${threadId}-r1`, ...(state.runs.get(threadId) ?? [])].map(
                      (id, idx, all) => ({
                        id,
                        status: state.neverStarted.has(id)
                          ? "cancelled"
                          : idx === all.findLastIndex((other) => !state.neverStarted.has(other))
                            ? (state.runStatus.get(threadId) ?? "completed")
                            : "completed",
                        startedAt: state.neverStarted.has(id)
                          ? null
                          : DateTime.makeUnsafe("2026-12-22T00:30:00.000Z"),
                        completedAt:
                          !state.neverStarted.has(id) && state.runStatus.get(threadId) === "running"
                            ? null
                            : DateTime.makeUnsafe("2026-12-22T01:00:00.000Z"),
                        delegatedTaskId: threadId === C ? "t" : null,
                      }),
                    ),
                  };
        })) as never,
    }),
    Layer.mock(ProjectionStore.ProjectionStoreV2)({
      pendingBackgroundChildren: (ids) =>
        state.pendingCandidates === null
          ? Effect.fail("store-read-failed" as never)
          : Effect.succeed(new Set(ids.filter((id) => state.pendingCandidates!.has(id)))),
      getThreadsWithPullRequests: () =>
        Effect.succeed(
          comments === undefined
            ? []
            : ([
                {
                  id: C,
                  pullRequests: [
                    {
                      ...PULL,
                      source: "created",
                      snapshot: { state: "open", syncedAt: "2026-12-22T00:00:00.000Z" },
                    },
                  ],
                },
              ] as never),
        ),
    }),
    Layer.mock(PullRequestService.PullRequestService)({
      pollsChecks: () => false,
      activity: () =>
        Effect.succeed({ author: { login: "writer" }, comments: [...(comments ?? [])] } as never),
      invalidate: () => Effect.void,
      detail: () =>
        Effect.sync(
          () =>
            ({
              state: "open",
              headSha: state.heads.shift(),
              mergeability: "mergeable",
              checks: [{ name: "ci", status: "pending" }],
            }) as never,
        ),
    }),
    Layer.mock(IssueService.IssueService)({
      resolveUrl: (url) =>
        Effect.succeed({
          projectId: ProjectId.make("proj"),
          tracker: IssueTrackerKind.make("github"),
          host: PULL.host,
          scope: PULL.repository,
          key: new URL(url).pathname.split("/").at(-1)!,
          writable: true,
        }),
      // GitHub's IssueDetailWithStatus returns repository.issue null and NOT_FOUND
      // at ["repository", "issue"] for a PR number. This is what reaches the supervisor.
      detail: () =>
        Effect.fail(
          new IssueOperationError({
            operation: "detail",
            reason: "not-found",
            detail: "GitHub could not find the requested issue.",
          }),
        ),
    }),
    Layer.mock(ProcessRunner.ProcessRunner)({
      run: ({ command, args, stdin }) =>
        Effect.sync(() => {
          assert.strictEqual(command, "gh");
          assert.deepStrictEqual(args, [
            "api",
            "graphql",
            "--hostname",
            "github.com",
            "--input",
            "-",
          ]);
          assert.include(stdin!, "pullRequest(number: $number)");
          assert.isNotEmpty(state.pages);
          return {
            code: 0,
            stdout: JSON.stringify(state.pages.shift()),
          } as ProcessRunner.ProcessRunOutput;
        }),
    }),
    HeadLedger.layerMemory,
    Layer.mock(ProviderSessionManager.ProviderSessionManagerV2)({
      isLive: (sessionId) => {
        const value = state.liveSessions.get(sessionId);
        return value === null
          ? Effect.fail("session-unreadable" as never)
          : Effect.succeed(value === true);
      },
    }),
    Layer.mock(PeerLinks.PeerLinks)({
      list: Effect.succeed([
        { environmentId: "mac", label: "Mac", status: "reachable", lastReachedAt: null },
      ]) as never,
    }),
    Layer.mock(SlotGate.SlotGate)({
      acquire: () =>
        Effect.sync((): SlotGate.SlotAcquire =>
          state.slotsFull
            ? { type: "refuse", message: "full", refusal: { type: "unread", problem: "timeout" } }
            : { type: "allow", token: null },
        ),
      started: () => Effect.void,
      release: () => Effect.void,
      leave: () => Effect.void,
      line: Effect.sync(() => state.line),
    }),
    Layer.mock(CommandReceiptStore.CommandReceiptStoreV2)({
      getByCommandId: () => Effect.succeedNone,
    }),
    ServerSettingsService.layerTest({ waitFor: { enabled: true } }),
    ServerConfig.layerTest(process.cwd(), { prefix: "t3-supervisor-" }),
  );

const files = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const { stateDir } = yield* ServerConfig;
  yield* fs.makeDirectory(stateDir, { recursive: true });
  const dryRun = path.join(stateDir, DRY_RUN_FILE);
  return {
    fs,
    dryRun,
    waits: path.join(stateDir, WAIT_STORE_FILE),
    ledger: path.join(stateDir, Supervisor.LEDGER_FILE),
    alerts: path.join(stateDir, Supervisor.ALERTS_FILE),
    heartbeat: path.join(stateDir, Supervisor.HEARTBEAT_FILE),
    steps: path.join(stateDir, NEEDS_YOU_STEPS_FILE),
    reportCheck: path.join(stateDir, Supervisor.REPORT_CHECK_FILE),
    read: readDryRun(dryRun).pipe(Effect.map((run) => run!)),
  };
});
const rows = (run: ForkSupervisorDryRun) =>
  run.rows.map(({ key, ticks, wouldSend }) => ({ key, ticks, wouldSend }));
const ladder = (run: ForkSupervisorDryRun) =>
  run.rows.map(({ key, level, told }) => ({ key, level, told }));

it.layer(NodeServices.layer)("Supervisor", (it) => {
  it.effect("keeps the measured gaps over a restart, also while its file cannot be read", () =>
    Effect.gen(function* () {
      const { fs, dryRun, read } = yield* files;
      const silence = [{ kind: "writer", gaps: 60, largestGap: 44, silentAfter: 66 }];
      const earlier = yield* encodeDryRun({
        dryRun: true,
        tickedAt: 0,
        tick: 900,
        unread: [],
        rows: [],
        silence,
      });
      // Something is at the path but is no readable file: the tick fails, nothing is measured anew.
      yield* fs.makeDirectory(dryRun);
      const supervisor = yield* Supervisor.make();
      assert.strictEqual((yield* Effect.exit(supervisor.tick()))._tag, "Failure");
      yield* fs.remove(dryRun, { recursive: true });
      yield* fs.writeFileString(dryRun, earlier);
      yield* supervisor.tick();
      yield* supervisor.tick();
      assert.deepStrictEqual((yield* read).silence, silence);
      assert.deepStrictEqual(rows(yield* read), [{ key: REPORT, ticks: 2, wouldSend: true }]);
    }).pipe(Effect.provide(world(new Set()))),
  );

  it.effect("leaves an unchanged file alone, but not a missing, changed or earlier one", () =>
    Effect.gen(function* () {
      const { fs, dryRun, ledger, alerts, heartbeat } = yield* files;
      const inodes = Effect.forEach([ledger, alerts, dryRun, heartbeat], (file) =>
        fs.stat(file).pipe(Effect.map((info) => Option.getOrThrow(info.ino))),
      );
      const supervisor = yield* Supervisor.make();
      yield* supervisor.tick();
      const first = yield* inodes;
      const texts = yield* Effect.forEach([ledger, alerts], (file) => fs.readFileString(file));
      yield* TestClock.adjust("1 minute");
      yield* supervisor.tick();
      const second = yield* inodes;
      assert.deepStrictEqual(second.slice(0, 2), first.slice(0, 2));
      // The two files whose time says the supervisor lives are written at every tick.
      assert.notStrictEqual(second[2], first[2]);
      assert.notStrictEqual(second[3], first[3]);
      assert.include(yield* fs.readFileString(heartbeat), "1970-01-01T00:01:00.000Z");

      // The log archive's alarm reaches the owner from the server, without a collector.
      const queue = `${(yield* ServerConfig).logsDir}/.archive-v1`;
      yield* fs.makeDirectory(queue, { recursive: true });
      yield* fs.writeFileString(`${queue}/trace.uncollected`, "");
      yield* supervisor.tick();
      assert.include(yield* fs.readFileString(alerts), "log_archive:trace:uncollected:");
      yield* fs.remove(queue, { recursive: true });

      yield* fs.remove(alerts);
      yield* fs.writeFileString(ledger, "");
      yield* supervisor.tick();
      assert.deepStrictEqual(
        yield* Effect.forEach([ledger, alerts], (file) => fs.readFileString(file)),
        texts,
      );
      const third = yield* inodes;
      yield* (yield* Supervisor.make()).tick();
      assert.notStrictEqual((yield* inodes)[1], third[1]);
    }).pipe(Effect.provide(world(new Set(), undefined, { ...threadsState(), delivered: true }))),
  );

  it.effect("names what it cannot read, and gives no row from it", () => {
    const unread = new Set<ThreadId>();
    return Effect.gen(function* () {
      const { fs, waits, read } = yield* files;
      const settings = yield* ServerSettingsService;
      const supervisor = yield* Supervisor.make();
      yield* supervisor.tick();
      assert.deepStrictEqual(rows(yield* read), [{ key: REPORT, ticks: 1, wouldSend: false }]);

      // A newer version's wait file stays unread for as long as it is there.
      yield* fs.writeFileString(waits, `{"version":99}`);
      yield* supervisor.tick();
      assert.deepStrictEqual((yield* read).unread, ["waits"]);
      assert.deepStrictEqual(rows(yield* read), []);
      yield* fs.remove(waits);

      unread.add(C);
      yield* supervisor.tick();
      assert.deepStrictEqual((yield* read).unread, ["1 of 2 threads"]);
      assert.deepStrictEqual(rows(yield* read), []);
      unread.clear();

      yield* supervisor.tick();
      yield* settings.updateSettings({ waitFor: { enabled: false } });
      yield* supervisor.tick();
      yield* settings.updateSettings({ waitFor: { enabled: true } });
      yield* supervisor.tick();
      assert.deepStrictEqual(rows(yield* read), [{ key: REPORT, ticks: 1, wouldSend: false }]);
    }).pipe(Effect.provide(world(unread)));
  });

  it.effect(
    "lists a looping PR until its author comments to go on, then keeps that in the ledger",
    () => {
      const comments: Comment[] = [];
      return Effect.gen(function* () {
        const { read } = yield* files;
        const ledger = yield* HeadLedger.HeadLedger;
        for (const char of ["a", "b", "c"]) {
          yield* ledger.record(PULL, { head: sha(char), result: "red", failures: ["CI / test"] });
        }
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        assert.deepStrictEqual(rows(yield* read), [
          { key: REPORT, ticks: 1, wouldSend: false },
          { key: LOOP, ticks: 1, wouldSend: false },
        ]);
        comments.push({
          author: { login: "writer" },
          body: `loop: go on after ${sha("c")}`,
          createdAt: "2026-12-22T01:00:00.000Z",
        });
        yield* supervisor.tick();
        assert.deepStrictEqual(rows(yield* read), [{ key: REPORT, ticks: 2, wouldSend: true }]);
        assert.strictEqual(yield* ledger.continuedAfter(PULL), sha("c"));
      }).pipe(Effect.provide(world(new Set(), comments)));
    },
  );

  it.effect(
    "checks PR comment author and time, and only calls a comment missing after a complete read",
    () => {
      const state = threadsState();
      const pull = "https://github.com/o/r/pull/7#issuecomment-";
      const alias = "https://github.com/o/r/issues/7#issuecomment-";
      const unread = "https://github.com/o/r/pull/8#issuecomment-44";
      state.report = [pull + "41", alias + "42", pull + "43", unread].join("\n");
      const page = (nodes: ReadonlyArray<unknown>, more = false) => ({
        data: {
          viewer: { login: "writer" },
          repository: {
            pullRequest: {
              comments: {
                nodes,
                totalCount: 2,
                pageInfo: { hasPreviousPage: more, startCursor: more ? "older" : null },
              },
            },
          },
        },
      });
      const old = "2026-12-21T23:00:00Z";
      const first = { url: pull + "41", author: { login: "other" }, createdAt: old };
      const second = { url: pull + "42", author: { login: "writer" }, createdAt: old };
      state.pages.push(page([first], true), page([second]), {
        data: { repository: { pullRequest: null } },
        errors: [{ type: "NOT_FOUND" }],
      });
      return Effect.gen(function* () {
        const { fs, read, reportCheck } = yield* files;
        yield* fs.writeFileString(reportCheck, JSON.stringify({ version: 1, since: 0 }));
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        const mismatch = Effect.map(
          read,
          (run) => run.rows.find((row) => row.kind === "report_mismatch")?.evidence,
        );
        const evidence = yield* mismatch;
        assert.include(evidence!, `comment ${pull}41 was posted by other`);
        assert.include(evidence!, `comment ${alias}42 was posted at ${old}`);
        assert.include(evidence!, `comment ${pull}43 does not exist`);
        assert.notInclude(evidence!, unread);
        assert.isEmpty(state.pages);
        yield* supervisor.tick();
        assert.strictEqual(yield* mismatch, evidence);
        // The restart reads again. A short page and a partial answer prove no absence.
        state.pages.push(page([]), { ...page([first, second]), errors: [{ type: "FORBIDDEN" }] });
        yield* (yield* Supervisor.make()).tick();
        assert.isUndefined(yield* mismatch);
        assert.isEmpty(state.pages);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect(
    "a report naming a PR head the forge does not show: one held row, one read per run, none for a run before the check",
    () => {
      const state = threadsState();
      state.report = `Done.\nPR https://github.com/o/r/pull/7, head ${sha("a")}, checks and reviews pending`;
      state.heads.push(sha("b"), sha("a"));
      return Effect.gen(function* () {
        const { fs, read, reportCheck } = yield* files;
        const mismatch = Effect.map(read, (run) =>
          run.rows.find((row) => row.kind === "report_mismatch"),
        );
        // The run ended at 01:00: before a check that started at 02:00 it is never judged.
        const since = (at: string) => JSON.stringify({ version: 1, since: Date.parse(at) });
        yield* fs.writeFileString(reportCheck, since("2026-12-22T02:00:00.000Z"));
        yield* (yield* Supervisor.make()).tick();
        assert.isUndefined(yield* mismatch);
        assert.deepStrictEqual(state.heads, [sha("b"), sha("a")]);

        yield* fs.writeFileString(reportCheck, since("2026-12-22T00:00:00.000Z"));
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        yield* supervisor.tick();
        const row = yield* mismatch;
        assert.deepStrictEqual(
          row && { key: row.key, wouldSend: row.wouldSend, notify: row.notify },
          {
            key: "report_mismatch:thread:c:c-r1",
            wouldSend: false,
            notify: P,
          },
        );
        assert.include(row!.evidence, `PR o/r#7 head is ${sha("b")}`);
        assert.deepStrictEqual(state.heads, [sha("a")]);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect(
    "tells the parent once: a restart, also one stopped mid-delivery, sends nothing again",
    () => {
      const state = threadsState();
      return Effect.gen(function* () {
        const { fs, read, ledger } = yield* files;
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        assert.deepStrictEqual(state.sent, []);
        yield* supervisor.tick();
        assert.deepStrictEqual(
          state.sent.map((entry) => entry.threadId),
          [P],
        );
        // A message the delegated result reminder reads as told for task t: it does not tell p again.
        assert.isTrue(state.sent[0]!.messageId.startsWith(`delegated-reminder:${P}:`));
        assert.deepStrictEqual(ladder(yield* read), [{ key: REPORT, level: 1, told: [P] }]);
        yield* supervisor.tick();
        // Stopped after the send, before the ledger said so: the restart finds the message in p.
        const text = yield* fs.readFileString(ledger);
        yield* fs.writeFileString(ledger, text.replace(`"state":"sent"`, `"state":"sending"`));
        const restarted = yield* Supervisor.make();
        yield* restarted.tick();
        yield* restarted.tick();
        assert.strictEqual(state.sent.length, 1);
        assert.include(yield* fs.readFileString(ledger), `"state":"sent"`);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect(
    "work an agent can handle is no card: none for a gone parent, and one already up is withdrawn after a restart",
    () => {
      const state = threadsState();
      state.archived.add(P);
      return Effect.gen(function* () {
        const { fs, steps, alerts, ledger } = yield* files;
        // A card from before: listed for the owner, its step open on "Waiting on you".
        const store = yield* makeNeedsYouStore;
        yield* store.update((records) => {
          const recorded = recordStep(records, {
            threadId: C,
            step: "Supervisor: Run c-r1 completed with a stored final message.",
            why: "report_undelivered thread:c; told p, and it is still so.",
            ask: null,
            now: 0,
            newId: "step_old",
          });
          return { records: recorded.type === "recorded" ? recorded.records : null, answer: 0 };
        });
        const entry = {
          key: REPORT,
          kind: "report_undelivered",
          subject: "thread:c",
          evidence: "Run c-r1 completed with a stored final message.",
          threads: [C, P],
          task: "t",
          level: 3,
          state: "listed",
          told: [P],
          step: "step_old",
          at: 0,
        };
        yield* fs.writeFileString(ledger, JSON.stringify({ version: 1, entries: [entry] }));
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        yield* supervisor.tick();
        yield* supervisor.tick();
        assert.deepStrictEqual(state.sent, []);
        assert.deepStrictEqual(
          JSON.parse(yield* fs.readFileString(steps)).steps.map(
            (step: { id: string; state: string }) => [step.id, step.state],
          ),
          [["step_old", "withdrawn"]],
        );
        assert.deepStrictEqual(JSON.parse(yield* fs.readFileString(alerts)).alerts, []);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  const children = [
    { where: "a child here", linked: false },
    { where: "a linked child", linked: true },
  ];

  it.effect.each(children)(
    "$where: a result in line for an agent slot is on its way, not lost",
    ({ linked }) => {
      const state = threadsState();
      state.linked = linked;
      state.slotsFull = true;
      state.line = ["continuation:result:p:cmd-1"];
      return Effect.gen(function* () {
        const { read, ledger, fs } = yield* files;
        const supervisor = yield* Supervisor.make();
        for (let i = 0; i < 3; i += 1) yield* supervisor.tick();
        const waits = (yield* read).rows.map(({ key, wouldSend, held }) => ({
          key,
          wouldSend,
          held,
        }));
        assert.deepStrictEqual(waits, [
          { key: REPORT, wouldSend: false, held: "p gets its results once an agent slot is free" },
        ]);
        assert.deepStrictEqual(JSON.parse(yield* fs.readFileString(ledger)).entries, []);
        // Another thread's result in line says nothing about this one: it left the line undelivered.
        state.line = ["continuation:result:p2:cmd-1"];
        state.slotsFull = false;
        yield* supervisor.tick();
        assert.strictEqual(state.sent.length, 1);
        // Lost: told once, also after a restart.
        yield* supervisor.tick();
        const again = yield* Supervisor.make();
        yield* again.tick();
        yield* again.tick();
        assert.strictEqual(state.sent.length, 1);
        assert.strictEqual(state.sent[0]!.text.includes("environmentId mac"), linked);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect.each(children)(
    "$where: an alarm that waited for a slot never goes into the turn that reads the result",
    ({ linked }) => {
      const state = threadsState();
      state.linked = linked;
      state.slotsFull = true;
      return Effect.gen(function* () {
        const { read, ledger, fs } = yield* files;
        const supervisor = yield* Supervisor.make();
        const states = Effect.map(fs.readFileString(ledger), (text) =>
          JSON.parse(text).entries.map((entry: { state: string }) => entry.state),
        );
        yield* supervisor.tick();
        yield* supervisor.tick();
        assert.deepStrictEqual(yield* states, ["sending"]);
        // The result's own message starts the parent's turn. A running thread needs no slot.
        state.slotsFull = false;
        state.runs.set(P, ["p-r2"]);
        state.runStatus.set(P, "running");
        yield* supervisor.tick();
        assert.deepStrictEqual(state.sent, []);
        state.delivered = true;
        state.runStatus.delete(P);
        yield* supervisor.tick();
        assert.deepStrictEqual(rows(yield* read), []);
        assert.deepStrictEqual(state.sent, []);
        // That turn dropped it unread: nobody was told before, so now it is, once.
        state.delivered = false;
        for (let i = 0; i < 3; i += 1) yield* supervisor.tick();
        assert.strictEqual(state.sent.length, 1);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect.each(children)(
    "$where: an alarm in the queue is over once its result was taken",
    ({ linked }) => {
      const state = threadsState();
      state.linked = linked;
      return Effect.gen(function* () {
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        yield* supervisor.tick();
        const id = state.sent[0]!.messageId;
        assert.isFalse(yield* supervisor.queuedOver(P, id));
        assert.isFalse(yield* supervisor.queuedOver(P, "someone-else"));
        // The parent read the child, and no tick has seen it yet; also right after a restart.
        state.readByParent = true;
        assert.isTrue(yield* supervisor.queuedOver(P, id));
        assert.isTrue(yield* (yield* Supervisor.make()).queuedOver(P, id));
        state.readByParent = false;
        assert.isFalse(yield* supervisor.queuedOver(P, id));
        state.delivered = true;
        assert.isTrue(yield* supervisor.queuedOver(P, id));
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect(
    "alarms due for one thread at once are one message, found again after a restart",
    () => {
      const state = threadsState();
      const other = ThreadId.make("c2");
      state.extraTasks.push({
        id: "t2",
        parent: P,
        child: other,
        status: "completed",
        delivery: "pending",
      });
      return Effect.gen(function* () {
        const { fs, ledger } = yield* files;
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        yield* supervisor.tick();
        assert.strictEqual(state.sent.length, 1);
        const [{ messageId, text }] = state.sent as [(typeof state.sent)[number]];
        assert.include(text, "thread:c)");
        assert.include(text, "thread:c2)");
        // Stopped between the send and the ledger's next write: the same message, not two more.
        const stored = JSON.parse(yield* fs.readFileString(ledger));
        for (const entry of stored.entries) {
          entry.state = "sending";
          delete entry.seenRun;
        }
        yield* fs.writeFileString(ledger, JSON.stringify(stored));
        const again = yield* Supervisor.make();
        yield* again.tick();
        yield* again.tick();
        assert.strictEqual(state.sent.length, 1);
        // One of the two was taken: the message still tells the other.
        state.extraTasks.length = 0;
        assert.isFalse(yield* again.queuedOver(P, messageId));
        state.delivered = true;
        assert.isTrue(yield* again.queuedOver(P, messageId));
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect(
    "a parent that read the child's result with t3_thread_read holds its receipt: the alarm goes",
    () => {
      const state = threadsState();
      return Effect.gen(function* () {
        const { read } = yield* files;
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        yield* supervisor.tick();
        assert.deepStrictEqual(ladder(yield* read), [{ key: REPORT, level: 1, told: [P] }]);
        state.readByParent = true;
        state.runs.set(P, ["p-r2"]);
        yield* supervisor.tick();
        assert.deepStrictEqual(ladder(yield* read), []);
        assert.strictEqual(state.sent.length, 1);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect(
    "a parent whose turn ended with the report still owed: the thread a person reads",
    () => {
      const state = threadsState();
      const reading = Layer.succeed(PromptIndex.PromptIndexService, {
        localPage: Effect.die("not read"),
        reader: {
          here: "here" as never,
          read: Effect.die("not read"),
          readingOf: () =>
            Effect.succeed({
              type: "thread",
              environmentId: "here" as never,
              threadId: ThreadId.make("top"),
              via: "chain",
              broken: null,
            }),
        },
        forPeer: () => Effect.succeed(null),
      });
      return Effect.gen(function* () {
        const { read } = yield* files;
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        yield* supervisor.tick();
        state.runs.set(P, ["p-r2"]);
        yield* supervisor.tick();
        assert.deepStrictEqual(
          state.sent.map((entry) => entry.threadId),
          [P, "top"],
        );
        assert.deepStrictEqual(ladder(yield* read), [{ key: REPORT, level: 2, told: [P, "top"] }]);
      }).pipe(Effect.provide(Layer.merge(world(new Set(), undefined, state), reading)));
    },
  );

  it.effect(
    "suppresses target_failed while a watched PR is on hold, also across a restart, and reports when the hold lifts, another check fails, or labels are unreadable",
    () => {
      const state = threadsState();
      state.delivered = true;
      let prDetail: {
        readonly labels?: ReadonlyArray<{ readonly name: string }>;
        readonly checks: ReadonlyArray<{ readonly name: string; readonly status: string }>;
      } | null = {
        labels: [{ name: "hold" }],
        checks: [
          { name: "hold-check", status: "failure" },
          { name: "ci", status: "cancelled" },
        ],
      };
      const reading = Layer.succeed(PromptIndex.PromptIndexService, {
        localPage: Effect.die("not read"),
        reader: {
          here: "here" as never,
          read: Effect.die("not read"),
          readingOf: () =>
            Effect.succeed({
              type: "thread",
              environmentId: "here" as never,
              threadId: ThreadId.make("top"),
              via: "chain",
              broken: null,
            }),
        },
        forPeer: () => Effect.succeed(null),
      });
      const holdWorld = Layer.mergeAll(
        world(new Set(), undefined, state),
        reading,
        Layer.mock(ProjectionStore.ProjectionStoreV2)({
          pendingBackgroundChildren: () => Effect.succeed(new Set()),
          getThreadsWithPullRequests: () =>
            Effect.succeed([
              {
                id: P,
                pullRequests: [
                  {
                    ...PULL,
                    source: "agent",
                    snapshot: { state: "open", syncedAt: "2026-12-22T00:00:00.000Z" },
                    watch: {
                      headSha: sha("a"),
                      failedChecks: ["hold-check", "ci"],
                      passedChecks: [],
                      passed: false,
                      conflicting: false,
                      checksPending: false,
                    },
                  },
                ],
              },
            ] as never),
        }),
        Layer.mock(PullRequestService.PullRequestService)({
          pollsChecks: () => false,
          activity: () => Effect.succeed({ author: { login: "writer" }, comments: [] } as never),
          invalidate: () => Effect.void,
          detail: () =>
            prDetail === null
              ? Effect.fail("unreadable" as never)
              : Effect.succeed({
                  state: "open",
                  headSha: sha("a"),
                  mergeability: "mergeable",
                  ...prDetail,
                } as never),
        }),
        ServerSettingsService.layerTest({
          waitFor: { enabled: true },
          projectSettingsOverrides: {
            [ProjectId.make("proj")]: {
              pullRequestHold: { check: "hold-check", labels: ["hold"] },
            },
          },
        }),
      );
      return Effect.gen(function* () {
        const { read, ledger } = yield* files;
        const supervisor = yield* Supervisor.make();
        // Hold label + only hold check red (cancelled check ignored): silent.
        yield* supervisor.tick();
        yield* supervisor.tick();
        assert.deepStrictEqual(rows(yield* read), []);
        assert.deepStrictEqual(state.sent, []);

        // Across a T3 restart: still silent.
        const restarted = yield* Supervisor.make();
        yield* restarted.tick();
        yield* restarted.tick();
        assert.deepStrictEqual(rows(yield* read), []);
        assert.deepStrictEqual(state.sent, []);

        // Hold label removed while the red check is still there: reported at the next fresh look.
        prDetail = {
          labels: [],
          checks: [{ name: "hold-check", status: "failure" }],
        };
        yield* TestClock.adjust("2 minutes");
        yield* restarted.tick();
        yield* restarted.tick();
        assert.deepStrictEqual(
          state.sent.map((entry) => entry.threadId),
          [P],
        );
        assert.deepStrictEqual(
          (yield* read).rows.map((row) => row.kind),
          ["target_failed"],
        );

        // Hold goes back on after the alert was sent: cleared so it does not climb to level 2.
        prDetail = {
          labels: [{ name: "hold" }],
          checks: [
            { name: "hold-check", status: "failure" },
            { name: "ci", status: "cancelled" },
          ],
        };
        state.runs.set(P, ["p-r2"]);
        yield* TestClock.adjust("2 minutes");
        yield* restarted.tick();
        assert.deepStrictEqual(rows(yield* read), []);
        assert.deepStrictEqual(
          state.sent.map((entry) => entry.threadId),
          [P],
        );
        assert.include(
          yield* (yield* FileSystem.FileSystem).readFileString(ledger),
          `"state":"cleared"`,
        );

        // A real red check beside the hold check is reported.
        prDetail = {
          labels: [{ name: "hold" }],
          checks: [
            { name: "hold-check", status: "failure" },
            { name: "test", status: "failure" },
          ],
        };
        yield* TestClock.adjust("2 minutes");
        yield* restarted.tick();
        assert.deepStrictEqual(
          rows(yield* read).map((row) => row.key),
          [`target_failed:watch:${P}:o/r#7:o/r#7@${sha("a")}:red:hold-check#1,test#1`],
        );

        // Forge read fails (labels unreadable): reported as unconfirmed.
        prDetail = null;
        yield* TestClock.adjust("2 minutes");
        yield* restarted.tick();
        const unreadable = (yield* read).rows.find((row) => row.kind === "target_failed");
        assert.isDefined(unreadable);
        assert.include(unreadable!.evidence, "Not confirmed:");
      }).pipe(Effect.provide(holdWorld));
    },
  );

  it.effect(
    "reads the session of the run that works when a newer queued run was cancelled (#3170)",
    () => {
      const state = threadsState();
      state.runs.set(C, ["c-r2", "c-r3"]);
      state.neverStarted.add("c-r3");
      state.runStatus.set(C, "running");
      // Switched provider: the old session is gone, the run works on the new one.
      state.providerThreads.set(C, [
        { appThreadId: C, providerSessionId: "sess-old" },
        { appThreadId: C, providerSessionId: "sess-new" },
      ]);
      state.liveSessions.set("sess-old", false);
      state.liveSessions.set("sess-new", true);
      return Effect.gen(function* () {
        const { read } = yield* files;
        const supervisor = yield* Supervisor.make();
        const dead = read.pipe(
          Effect.map((run) =>
            run.rows.filter((row) => row.kind === "child_dead").map((row) => row.evidence),
          ),
        );
        yield* supervisor.tick();
        assert.deepStrictEqual(yield* dead, []);

        state.liveSessions.set("sess-new", false);
        yield* supervisor.tick();
        assert.deepStrictEqual(yield* dead, ["Run c-r2 is open but has no provider session."]);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect(
    "skips provider-thread reads for non-candidate children, handles late waits, reused children, and falls back on candidate read error",
    () => {
      const state = threadsState();
      // Reused child C appears in two tasks; only ended children are checked and deduplicated.
      state.extraTasks.push({
        id: "t-reuse",
        parent: P,
        child: C,
        status: "completed",
        delivery: "pending",
      });
      return Effect.gen(function* () {
        const { read } = yield* files;
        const supervisor = yield* Supervisor.make();

        // Tick 1: C is not a candidate -> 0 providerThreads reads, report is owed.
        yield* supervisor.tick();
        assert.deepStrictEqual(state.providerThreadReads, []);
        assert.deepStrictEqual(rows(yield* read), [{ key: REPORT, ticks: 1, wouldSend: false }]);

        // Tick 2: late wait arrives on C with live session -> C becomes candidate, 1 read (deduped), alarm suppressed.
        state.pendingCandidates = new Set([C]);
        state.liveSessions.set("sess-live", true);
        state.providerThreads.set(C, [
          {
            appThreadId: C,
            providerSessionId: "sess-live",
            pendingBackgroundTasks: [{ kind: "command", taskId: "late", awaited: true }],
          },
        ]);
        yield* supervisor.tick();
        assert.deepStrictEqual(state.providerThreadReads, [C]);
        assert.deepStrictEqual(rows(yield* read), []);

        // Tick 3: session dies -> candidate read runs, dead session no longer suppresses report.
        state.providerThreadReads.length = 0;
        state.liveSessions.set("sess-live", false);
        yield* supervisor.tick();
        assert.deepStrictEqual(state.providerThreadReads, [C]);
        assert.deepStrictEqual(rows(yield* read), [{ key: REPORT, ticks: 1, wouldSend: false }]);

        // Tick 4: store candidate read fails -> falls back to full check (unreadable session -> waiting).
        state.providerThreadReads.length = 0;
        state.pendingCandidates = null;
        state.liveSessions.set("sess-live", null);
        yield* supervisor.tick();
        assert.deepStrictEqual(state.providerThreadReads, [C]);
        assert.deepStrictEqual(rows(yield* read), []);

        // Tick 5: reused child starts running again -> ended-only filter excludes it from background check.
        state.providerThreadReads.length = 0;
        state.runStatus.set(C, "running");
        yield* supervisor.tick();
        assert.deepStrictEqual(state.providerThreadReads, []);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );
});
