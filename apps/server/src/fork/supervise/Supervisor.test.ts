/**
 * Fork (supervisor steps 4-5): the tick over the server's records and its own files. The state
 * question: a restart keeps the measured gaps and the told keys (also one stopped mid-delivery), an
 * unreadable source gives no row and is named, the setting off in between starts the count again,
 * and a thread to tell that is gone sends the event up to the owner.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { type ForkSupervisorDryRun, ThreadId } from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import { ServerConfig } from "../../config.ts";
import * as IssueService from "../../issue/IssueService.ts";
import * as CommandReceiptStore from "../../orchestration-v2/CommandReceiptStore.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderSessionManager from "../../orchestration-v2/ProviderSessionManager.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../../peer/PeerLinks.ts";
import * as PullRequestService from "../../pullRequest/PullRequestService.ts";
import { ServerSettingsService } from "../../serverSettings.ts";
import { WAIT_STORE_FILE } from "../../waits/WaitStore.ts";
import * as HeadLedger from "../budgets/headLedger.ts";
import * as PromptIndex from "../promptIndex.ts";
import * as DelegatedResultsStore from "../delegatedResults/DelegatedResultsStore.ts";
import { NEEDS_YOU_STEPS_FILE } from "../needsYou/needsYouStore.ts";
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
  readonly sent: Array<{ readonly threadId: string; readonly messageId: string }>;
  readonly archived: Set<string>;
  /** The task's result was taken: the judge gives nothing more. */
  delivered: boolean;
  /** Runs after each thread's first, `<thread>-r1`. */
  readonly runs: Map<string, ReadonlyArray<string>>;
  /** The child's report, and the head of PR o/r#7 each forge read gives. */
  report: string;
  readonly heads: Array<string>;
}
const threadsState = (): Threads => ({
  sent: [],
  archived: new Set(),
  delivered: false,
  runs: new Map(),
  report: "Done.",
  heads: [],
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
            child: C,
            status: "completed",
            get delivery() {
              return state.delivered ? "delivered" : "pending";
            },
            result: false,
            prompt: null,
          },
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
      sendToThread: ((input: { threadId: ThreadId; messageId: string }) =>
        Effect.sync(() => {
          state.sent.push({ threadId: input.threadId, messageId: input.messageId });
          return {};
        })) as never,
      getThreadRecords: ((threadId: ThreadId, fields: ReadonlyArray<string>) =>
        Effect.succeed(
          fields.includes("messages")
            ? { messages: [{ text: state.report }] }
            : {
                runs: [`${threadId}-r1`, ...(state.runs.get(threadId) ?? [])].map((id) => ({
                  id,
                  status: "completed",
                  completedAt: DateTime.makeUnsafe("2026-12-22T01:00:00.000Z"),
                  delegatedTaskId: threadId === C ? "t" : null,
                })),
              },
        )) as never,
    }),
    Layer.mock(ProjectionStore.ProjectionStoreV2)({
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
      summary: () =>
        Effect.sync(() => ({ headSha: state.heads.shift(), checksState: "pending" }) as never),
    }),
    Layer.mock(IssueService.IssueService)({}),
    HeadLedger.layerMemory,
    Layer.mock(ProviderSessionManager.ProviderSessionManagerV2)({}),
    Layer.mock(PeerLinks.PeerLinks)({}),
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
    "a report naming a PR head the forge does not show: one held row, from one read per run",
    () => {
      const state = threadsState();
      state.report = `Done.\nPR https://github.com/o/r/pull/7, head ${sha("a")}, checks and reviews pending`;
      state.heads.push(sha("b"), sha("a"));
      return Effect.gen(function* () {
        const { read } = yield* files;
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        yield* supervisor.tick();
        const mismatch = (yield* read).rows.find((row) => row.kind === "report_mismatch");
        assert.deepStrictEqual(
          mismatch && { key: mismatch.key, wouldSend: mismatch.wouldSend, notify: mismatch.notify },
          { key: "report_mismatch:thread:c:c-r1", wouldSend: false, notify: P },
        );
        assert.include(mismatch!.evidence, `PR o/r#7 head is ${sha("b")}`);
        assert.deepStrictEqual(state.heads, [sha("a")]);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect("checks no report of a run that ended before reports were checked", () => {
    const state = threadsState();
    state.report = `PR https://github.com/o/r/pull/7, head ${sha("a")}, checks and reviews pending`;
    state.heads.push(sha("b"));
    return Effect.gen(function* () {
      const { fs, read, reportCheck } = yield* files;
      const since = Date.parse("2026-12-22T02:00:00.000Z");
      yield* fs.writeFileString(reportCheck, JSON.stringify({ version: 1, since }));
      const supervisor = yield* Supervisor.make();
      yield* supervisor.tick();
      assert.deepStrictEqual(rows(yield* read), [{ key: REPORT, ticks: 1, wouldSend: false }]);
      assert.deepStrictEqual(state.heads, [sha("b")]);
    }).pipe(Effect.provide(world(new Set(), undefined, state)));
  });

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
    "a parent that is gone: the event goes up to the owner, and leaves once handled",
    () => {
      const state = threadsState();
      state.archived.add(P);
      return Effect.gen(function* () {
        const { fs, read, steps, alerts } = yield* files;
        const supervisor = yield* Supervisor.make();
        yield* supervisor.tick();
        yield* supervisor.tick();
        yield* supervisor.tick();
        assert.deepStrictEqual(state.sent, []);
        assert.deepStrictEqual(ladder(yield* read), [{ key: REPORT, level: 3, told: [P] }]);
        const open = JSON.parse(yield* fs.readFileString(steps)).steps;
        assert.deepStrictEqual(
          open.map((step: { threadId: string; state: string }) => [step.threadId, step.state]),
          [[C, "open"]],
        );
        assert.deepStrictEqual(
          JSON.parse(yield* fs.readFileString(alerts)).alerts.map(
            (alert: { key: string }) => alert.key,
          ),
          [REPORT],
        );
        state.delivered = true;
        yield* supervisor.tick();
        assert.deepStrictEqual(
          JSON.parse(yield* fs.readFileString(steps)).steps.map(
            (step: { state: string }) => step.state,
          ),
          ["withdrawn"],
        );
        assert.deepStrictEqual(JSON.parse(yield* fs.readFileString(alerts)).alerts, []);
      }).pipe(Effect.provide(world(new Set(), undefined, state)));
    },
  );

  it.effect(
    "a parent whose turn ended with the report still owed: the thread a person reads",
    () => {
      const state = threadsState();
      const reading = Layer.succeed(PromptIndex.PromptIndexService, {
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
});
