/**
 * Fork (issue 808): the prompt index (promptIndex.ts) over mocked records: every open prompt shows
 * once in the thread a person reads for it, is derived again on each read (an answer given where it
 * was asked drops its card, nothing is kept), and a linked machine's card stays, marked offline,
 * while that machine does not answer; a restart forgets it.
 */
import { describe, expect, it } from "@effect/vitest";
import {
  EnvironmentId,
  NodeId,
  ProjectId,
  RunId,
  RuntimeRequestId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts";
import * as NodeFileSystem from "@effect/platform-node/NodeFileSystem";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as TestClock from "effect/testing/TestClock";
import { HttpClient, HttpClientRequest, HttpRouter, type HttpServerRequest } from "effect/http";

import * as SqlClient from "effect/sql/SqlClient";
import * as Statement from "effect/sql/Statement";

import * as EnvironmentAuth from "../auth/EnvironmentAuth.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";

import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import type { ProjectionRecordFilter } from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as LaneStore from "./lanes/LaneStore.ts";
import type { StepRecord } from "./needsYou/needsYouSteps.ts";
import * as LocalTaskPrompts from "./localTaskPrompts.ts";
import * as PromptIndex from "./promptIndex.ts";
import * as ThreadStarters from "./threadStarters.ts";

const HERE = EnvironmentId.make("environment-here");
const BOX = EnvironmentId.make("environment-box");
const PROJECT = ProjectId.make("project:app");
const ORCHESTRATOR = ThreadId.make("thread:orchestrator");
const LAUNCHED = ThreadId.make("thread:launched");
const SUBAGENT = ThreadId.make("thread:launched-subagent");
const BOX_THREAD = ThreadId.make("thread:box-launched");
const RUN = RunId.make("run:open");
/** A run that asked for a link card and then ended its turn, as the tool says to. */
const ENDED_RUN = RunId.make("run:ended");
const NODE = NodeId.make("node:open");
/** The link session the linked machine asks over; it started the delegated thread here. */
const BOX_SESSION = "session:box-link";

interface World {
  unreadable?: ThreadId;
  parentStatus?: "cancelled" | "interrupted";
  /** Open prompts per thread here: the records a read finds. */
  questions: Record<string, ReadonlyArray<string>>;
  secrets: Record<string, ReadonlyArray<string>>;
  /** Pending link cards per thread here, each asked in a run that has ended since. */
  links: Record<string, ReadonlyArray<string>>;
  /** What the linked machine answers; `null`: it does not answer. */
  box: ReadonlyArray<PromptIndex.PeerPrompt> | null;
  boxAsks: number;
  boxPartial?: boolean;
  /** Whether this machine is linked to the box now, and when that pairing was made. */
  boxLinked: boolean;
  boxLinkedAt: number;
  /** The links cannot be read now. */
  namesFail: boolean;
  /** The project's lanes: lane thread and the thread that started it. */
  lanes: Record<string, { threadId: ThreadId; startedBy: ThreadId }>;
  /** How often the threads with open prompts were listed: once per index resolve. */
  listed: number;
  /** The needs-you steps recorded here, in every state. */
  steps: Array<StepRecord>;
}

const step = (id: string, threadId: ThreadId): StepRecord => ({
  id,
  threadId,
  step: "Allow the disk access prompt",
  why: "the backup reads the photos folder",
  createdAt: 1_000,
  state: "open",
  settledAt: null,
});

const SHELLS: Record<string, object> = {
  [ORCHESTRATOR]: { lineage: { parentThreadId: null } },
  [LAUNCHED]: { lineage: { parentThreadId: null } },
  [SUBAGENT]: { lineage: { parentThreadId: LAUNCHED } },
};

const records = (world: World, threadId: ThreadId) => ({
  thread: { id: threadId, title: `Title of ${threadId}`, archivedAt: null, deletedAt: null },
  runs: [
    { id: RUN, status: "running" },
    { id: ENDED_RUN, status: "completed" },
  ],
  nodes: [{ id: NODE, runId: RUN }],
  runtimeRequests: (world.questions[threadId] ?? []).map((id) => ({
    id: RuntimeRequestId.make(id),
    nodeId: NODE,
    kind: "user_input",
    status: "pending",
    responseCapability: { type: "live" },
    createdAt: DateTime.makeUnsafe(1_000),
  })),
  turnItems: [
    ...(world.secrets[threadId] ?? []).map((id) => ({
      id: TurnItemId.make(id),
      type: "secret_request",
      runId: RUN,
      secretStatus: "pending",
      label: "Deploy token",
      reason: "to ship",
    })),
    ...(world.links[threadId] ?? []).map((id) => ({
      id: TurnItemId.make(id),
      type: "link_request",
      runId: ENDED_RUN,
      linkStatus: "pending",
      label: null,
      hint: "pc-a",
      url: null,
      reason: "to link pc-a again",
    })),
  ],
});

const layers = (world: World) =>
  Layer.mergeAll(
    NodeSqliteClient.layer({ filename: ":memory:" }),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      ensureLegacyTranscript: () => Effect.void,
      getThreadShell: (threadId) =>
        threadId === world.unreadable
          ? Effect.die("failed shell read")
          : Effect.succeed(
              SHELLS[threadId] === undefined
                ? null
                : ({
                    id: threadId,
                    status: threadId === ORCHESTRATOR ? world.parentStatus : "running",
                    projectId: PROJECT,
                    title: `Title of ${threadId}`,
                    deletedAt: null,
                    archivedAt: null,
                    ...SHELLS[threadId],
                  } as never),
            ),
      getThreadRecords: ((threadId: ThreadId) =>
        Effect.succeed(records(world, threadId) as never)) as never,
    }),
    Layer.mock(ServerSettingsService)({
      getSettings: Effect.succeed({
        threadRoles: { assistant: null, orchestrators: { [PROJECT]: ORCHESTRATOR } },
      } as never),
    }),
    Layer.succeed(ServerEnvironment.ServerEnvironment, {
      getEnvironmentId: Effect.succeed(HERE),
      getDescriptor: Effect.die("not read"),
    }),
    Layer.succeed(ThreadStarters.ThreadStarters, {
      record: () => Effect.void,
      startedBy: (threadId) =>
        Effect.succeed(
          threadId === LAUNCHED ? { environmentId: null, threadId: ORCHESTRATOR } : null,
        ),
      prune: () => Effect.succeed(0),
    }),
    Layer.mock(PeerLinks.PeerLinks)({
      names: Effect.suspend(() =>
        world.namesFail
          ? Effect.fail(new Error("unreadable") as never)
          : Effect.succeed(world.boxLinked ? [{ environmentId: BOX, label: "build box" }] : []),
      ),
      get: () =>
        Effect.sync(() =>
          world.boxLinked
            ? Option.some({ linkedAt: DateTime.makeUnsafe(world.boxLinkedAt) } as never)
            : Option.none(),
        ),
    }),
    Layer.mock(LaneStore.LaneStore)({
      board: () => Effect.sync(() => ({ lanes: world.lanes }) as never),
    }),
  );

const reader = (world: World) =>
  Effect.gen(function* () {
    const context = yield* Layer.build(layers(world));
    return yield* PromptIndex.makeReader({
      candidates: Effect.sync(() => {
        world.listed += 1;
        return [
          ...new Set([
            ...Object.keys(world.questions),
            ...Object.keys(world.secrets),
            ...Object.keys(world.links),
          ]),
        ].map((id) => ThreadId.make(id));
      }),
      steps: Effect.sync(() => world.steps),
      projectTitles: (ids) =>
        Effect.succeed(new Map([...ids].map((id) => [id, "Photo Library"] as const))),
      readPeer: () =>
        Effect.sync(() => {
          world.boxAsks += 1;
          return world.box === null
            ? ({ type: "unreachable" } as const)
            : ({
                type: "known",
                prompts: world.box,
                unavailable: world.boxPartial === true,
              } as const);
        }),
    }).pipe(Effect.provide(context));
  });

/** The cards the orchestrator shows (no task cards), as [machine, thread, prompt, status]. */
const orchestratorCards = (index: ReadonlyArray<PromptIndex.IndexEntry>) =>
  PromptIndex.cardsFor(index, HERE, ORCHESTRATOR, [], []).map((entry) => [
    entry.machine?.environmentId ?? null,
    entry.childThreadId,
    entry.promptId,
    entry.status,
  ]);

const makeWorld = (): World => ({
  questions: {
    [LAUNCHED]: ["request:launched-question"],
    // The orchestrator's own question shows in its own view, not as a card.
    [ORCHESTRATOR]: ["request:own-question"],
  },
  secrets: { [SUBAGENT]: ["item:subagent-secret"] },
  links: {},
  box: [],
  boxAsks: 0,
  boxLinked: true,
  boxLinkedAt: 1_000,
  namesFail: false,
  lanes: {},
  listed: 0,
  steps: [],
});

describe("the prompt index", () => {
  it.effect("the multi-machine inbox gets local rows without waiting for linked machines", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.box = null;
      const { localPage } = yield* reader(world);
      expect((yield* localPage).entries.map(({ entry }) => entry.promptId)).toContain(
        "request:launched-question",
      );
      yield* localPage;
      expect(world.boxAsks).toBe(0);
      expect(world.listed).toBe(1);
      world.questions = {};
      yield* TestClock.adjust("3 seconds");
      expect((yield* localPage).entries.map(({ entry }) => entry.promptId)).not.toContain(
        "request:launched-question",
      );
    }),
  );

  it.effect("a row names its project and since when it waits; an older machine's has neither", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.steps = [step("step_1", LAUNCHED)];
      const asked = {
        threadId: ThreadId.make("thread:remote"),
        title: "Remote",
        kind: "question",
        label: null,
        readingThreadId: ORCHESTRATOR,
        direct: true,
      } as const;
      world.box = [
        { ...asked, promptId: "request:new", project: "Web Shop", since: 2_000 },
        { ...asked, promptId: "request:old" },
      ];
      const { reader: index } = yield* reader(world);
      const rows = new Map(
        (yield* index.read).index.map(({ entry }) => [
          entry.promptId,
          [entry.project, entry.since],
        ]),
      );
      expect(rows.get("request:launched-question")).toEqual(["Photo Library", 1_000]);
      expect(rows.get("step_1")).toEqual(["Photo Library", 1_000]);
      expect(rows.get("request:new")).toEqual(["Web Shop", 2_000]);
      expect(rows.get("request:old")).toEqual([undefined, undefined]);
    }),
  );

  it.effect("answers and run completion between lookups cannot produce a partial prompt set", () =>
    Effect.gen(function* () {
      const dir = yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped();
      const filename = `${dir}/prompts.sqlite`;
      const writer = Context.get(
        yield* Layer.build(NodeSqliteClient.layer({ filename })),
        SqlClient.SqlClient,
      );
      yield* writer`PRAGMA journal_mode = WAL`;
      yield* writer`CREATE TABLE pending (id TEXT, answered INTEGER, finished INTEGER)`;
      yield* writer`INSERT INTO pending VALUES ('a', 0, 0), ('b', 0, 0)`;
      const sql = Context.get(
        yield* Layer.build(NodeSqliteClient.layer({ filename, readonly: true })),
        SqlClient.SqlClient,
      );
      const read = (
        _thread: ThreadId,
        fields: readonly string[],
        filter?: ProjectionRecordFilter,
      ) =>
        sql.withTransaction(
          Effect.gen(function* () {
            const rows = yield* sql<{
              id: string;
              answered: number;
              finished: number;
            }>`SELECT * FROM pending ORDER BY id`;
            if (fields.includes("runtimeRequests")) {
              yield* writer`UPDATE pending SET answered = 1 WHERE id = 'a'`;
              return {
                runtimeRequests: rows
                  .filter((row) => !row.answered)
                  .map(({ id }) => ({
                    id,
                    nodeId: `node:${id}`,
                    kind: "user_input",
                    responseCapability: { type: "live" },
                    status: "pending",
                  })),
                turnItems: [],
              };
            }
            if (fields.includes("nodes")) {
              expect(filter?.nodeIds).toEqual(["node:a", "node:b"]);
              yield* writer`UPDATE pending SET answered = 1, finished = 1 WHERE id = 'b'`;
              return { nodes: rows.map(({ id }) => ({ id: `node:${id}`, runId: `run:${id}` })) };
            }
            expect(filter?.runIds).toEqual(["run:a", "run:b"]);
            return {
              runs: rows.map(({ id, finished }) => ({
                id: `run:${id}`,
                status: finished ? "completed" : "running",
              })),
            };
          }),
        );
      const questions = () =>
        Effect.gen(function* () {
          const rows = yield* PromptIndex.readPromptRecords(
            { ensureLegacyTranscript: () => Effect.void, getThreadRecords: read as never },
            sql,
            LAUNCHED,
          );
          return LocalTaskPrompts.promptsInRuns(
            rows,
            LocalTaskPrompts.openRuns(rows),
          ).questions.map((q) => q.requestId);
        });
      // Committed sets are AB, B and empty. Split snapshots would return A alone.
      expect(yield* questions()).toEqual(["a", "b"]);
      expect(yield* questions()).toEqual([]);
    }).pipe(Effect.scoped, Effect.provide(NodeFileSystem.layer)),
  );

  it.effect(
    "filtered child prompts match a full read with missing rows and a pairing after its run",
    () =>
      Effect.gen(function* () {
        const world = makeWorld();
        world.questions[SUBAGENT] = ["question", "approval", "missing-node", "missing-run"];
        world.links[SUBAGENT] = ["pairing"];
        const full = records(world, SUBAGENT);
        full.runtimeRequests[1]!.kind = "command";
        full.runtimeRequests[2]!.nodeId = NodeId.make("node:gone");
        full.runtimeRequests[3]!.nodeId = NodeId.make("node:orphan");
        full.nodes.push({ id: NodeId.make("node:orphan"), runId: RunId.make("run:gone") });
        const secretRun = RunId.make("run:secret");
        full.runs.push({ id: secretRun, status: "running" });
        full.turnItems[0]!.runId = secretRun;
        const read = (
          _thread: ThreadId,
          _fields: readonly string[],
          filter?: ProjectionRecordFilter,
        ) =>
          Effect.succeed({
            ...full,
            nodes: full.nodes.filter((node) => filter?.nodeIds?.includes(node.id)),
            runs: full.runs.filter((run) => filter?.runIds?.includes(run.id)),
          });
        const threads = {
          ensureLegacyTranscript: () => Effect.void,
          getThreadRecords: read as never,
        };
        const filtered = yield* PromptIndex.readPromptRecords(
          threads,
          yield* SqlClient.SqlClient,
          SUBAGENT,
        );
        const prompts = (rows: typeof filtered) =>
          LocalTaskPrompts.promptsInRuns(rows, LocalTaskPrompts.openRuns(rows));
        const actual = prompts(filtered);
        expect(actual).toEqual(prompts(full as never));
        expect(actual.questions.map((q) => q.requestId)).toEqual(["question"]);
        expect(actual.approvals.map((a) => a.requestId)).toEqual(["approval"]);
        expect(actual.secrets.map((s) => s.itemId)).toEqual(["item:subagent-secret"]);
        expect(actual.pairings.map((p) => p.itemId)).toEqual(["pairing"]);
      }).pipe(Effect.provide(NodeSqliteClient.layer({ filename: ":memory:" }))),
  );

  it.effect(
    "only direct asks reach the launcher; the helper still gets its own child's secret",
    () =>
      Effect.gen(function* () {
        const world = makeWorld();
        const { reader: index } = yield* reader(world);
        const { index: entries } = yield* index.read;
        expect(orchestratorCards(entries)).toEqual([
          [null, LAUNCHED, "request:launched-question", "open"],
        ]);
        expect(
          PromptIndex.cardsFor(entries, HERE, LAUNCHED, [], []).map((e) => e.promptId),
        ).toEqual(["item:subagent-secret"]);
        const secret = entries.find((entry) => entry.entry.kind === "secret")!.entry;
        expect(secret).toMatchObject({ taskId: null, label: "Deploy token", machine: null });
        // A reason or value never reaches a card.
        expect(JSON.stringify(entries)).not.toContain("to ship");
        // A second read of the same records gives the same cards, not more.
        expect(orchestratorCards((yield* index.read).index)).toEqual(orchestratorCards(entries));
      }),
  );

  it.effect("a step shows in its own chat and its direct starter until done", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.questions = {};
      world.secrets = {};
      // A step's whole text shows on its card, with its reason.
      const long = "Allow the disk access prompt for the backup helper. ".repeat(4).trim();
      world.steps = [{ ...step("step:disk", SUBAGENT), step: long }];
      const { reader: index } = yield* reader(world);
      const { index: entries } = yield* index.read;
      expect(orchestratorCards(entries)).toEqual([]);
      expect(PromptIndex.cardsFor(entries, HERE, SUBAGENT, [], [])).toHaveLength(1);
      expect(entries[0]!.entry).toMatchObject({
        kind: "step",
        label: long,
        why: "the backup reads the photos folder",
      });
      // A task card for the child covers its other prompts, never its step (it shows none).
      const covered = PromptIndex.cardsFor(
        entries,
        HERE,
        LAUNCHED,
        [],
        [{ machine: null, childThreadId: SUBAGENT }],
      );
      expect(covered.map((entry) => entry.promptId)).toEqual(["step:disk"]);
      // Marked done on Waiting on you: the next read has no card, nothing is kept.
      world.steps = [{ ...world.steps[0]!, state: "done", settledAt: 2_000 }];
      yield* TestClock.adjust("3 seconds");
      expect(PromptIndex.cardsFor((yield* index.read).index, HERE, LAUNCHED, [], [])).toEqual([]);
    }),
  );

  it.effect(
    "a stopped run leaves the chat’s step and its helper’s question in the index and chat",
    () =>
      Effect.gen(function* () {
        const world = makeWorld();
        world.steps = [step("step:login", ORCHESTRATOR)];
        const { reader: index } = yield* reader(world);
        for (const status of ["cancelled", "interrupted"] as const) {
          world.parentStatus = status;
          yield* TestClock.adjust("3 seconds");
          const rows = (yield* index.read).index;
          expect(orchestratorCards(rows)).toEqual([
            [null, LAUNCHED, "request:launched-question", "open"],
            [null, ORCHESTRATOR, "step:login", "open"],
          ]);
        }
      }),
  );

  it.effect("failed reads flag partial lists locally and over a link until recovery", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.unreadable = ThreadId.make("thread:unreadable");
      world.steps = [step("step:missing", world.unreadable), step("step:live", SUBAGENT)];
      const { reader: index, forPeer, localPage } = yield* reader(world);
      expect((yield* localPage).unavailable).toBe(true);
      const partial = yield* index.read;
      expect(partial.world.unavailable).toBe(true);
      expect(partial.index.map(({ entry }) => entry.promptId)).toContain("step:live");
      expect((yield* forPeer(BOX, BOX_SESSION, true))?.unavailable).toBe(true);
      delete world.unreadable;
      yield* TestClock.adjust("3 seconds");
      expect((yield* localPage).unavailable).toBeUndefined();
      expect((yield* index.read).world.unavailable).toBe(false);
      expect((yield* forPeer(BOX, BOX_SESSION, true))?.unavailable).toBeUndefined();
    }),
  );

  it.effect("a failed candidate query cannot look like an empty inbox", () =>
    Effect.gen(function* () {
      // The in-memory SQL service is present but the projection tables do not exist.
      const context = yield* Layer.build(layers(makeWorld()));
      const { reader: index } = yield* PromptIndex.makeReader({
        steps: Effect.succeed([]),
        readPeer: () => Effect.succeed({ type: "known" as const, prompts: [] }),
      }).pipe(Effect.provide(context));
      expect((yield* index.read).world.unavailable).toBe(true);
    }),
  );

  it.effect("a partial peer answer stays partial in cache until a fresh complete answer", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.boxPartial = true;
      const { reader: index } = yield* reader(world);
      expect((yield* index.read).world.unavailable).toBe(true);
      world.boxPartial = false;
      yield* TestClock.adjust("3 seconds");
      expect((yield* index.read).world.unavailable).toBe(true);
      yield* TestClock.adjust("3 seconds");
      expect((yield* index.read).world.unavailable).toBe(false);
    }),
  );

  it.effect("a full batch is complete only if the query has no further candidates", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.secrets = {};
      world.questions = Object.fromEntries(
        Array.from({ length: 100 }, (_, i) => [`thread:${i}`, []]),
      );
      const { reader: index } = yield* reader(world);
      expect((yield* index.read).world.unavailable).toBe(false);
      world.questions[SUBAGENT] = ["request:more"];
      yield* TestClock.adjust("3 seconds");
      expect((yield* index.read).world.unavailable).toBe(true);
    }),
  );

  it.effect("a broken starter stays in the inbox and an inactive chat loses its step", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.questions = {};
      world.secrets = {};
      const orphan = ThreadId.make("thread:orphan");
      SHELLS[orphan] = { lineage: { parentThreadId: ThreadId.make("missing") } };
      try {
        world.steps = [
          { ...step("step:orphan", orphan), link: "https://example.org/login", code: "A  B" },
        ];
        const { reader: index } = yield* reader(world);
        const { index: rows } = yield* index.read;
        expect(orchestratorCards(rows)).toEqual([]);
        expect(rows).toMatchObject([
          {
            entry: { code: "A  B", link: "https://example.org/login" },
            reading: { type: "waiting_list" },
          },
        ]);
        for (const inactive of [{ archivedAt: "yesterday" }, { deletedAt: "today" }]) {
          SHELLS[orphan] = { lineage: { parentThreadId: null }, ...inactive };
          yield* TestClock.adjust("3 seconds");
          expect((yield* index.read).index).toEqual([]);
        }
      } finally {
        delete SHELLS[orphan];
      }
    }),
  );

  it.effect("an answer given where it was asked drops its card on the next read", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const { reader: index } = yield* reader(world);
      yield* index.read;
      world.questions = {};
      // Past the moment reads share.
      yield* TestClock.adjust("3 seconds");
      expect(orchestratorCards((yield* index.read).index)).toEqual([]);
    }),
  );

  it.effect("a direct linked request leaves chat when offline, and remains in the index", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.questions = {};
      world.secrets = {};
      world.box = [
        {
          threadId: BOX_THREAD,
          title: "Box work",
          kind: "approval",
          promptId: "request:box-approval",
          label: "command",
          readingThreadId: ORCHESTRATOR,
          direct: true,
        },
      ];
      const { reader: index } = yield* reader(world);

      expect(orchestratorCards((yield* index.read).index)).toEqual([
        [BOX, BOX_THREAD, "request:box-approval", "open"],
      ]);
      world.box = null;
      yield* TestClock.adjust("6 seconds");
      expect(orchestratorCards((yield* index.read).index)).toEqual([]);
      expect((yield* index.read).index[0]?.entry.status).toBe("offline");
      // A new reader (a restart) holds nothing: no card it cannot back with an answer.
      const { reader: restarted } = yield* reader(world);
      expect(orchestratorCards((yield* restarted.read).index)).toEqual([]);
    }),
  );

  it.effect("a machine relinked while offline: its old cards are gone, read between or not", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.questions = {};
      world.secrets = {};
      world.box = [
        {
          threadId: BOX_THREAD,
          title: "Box work",
          kind: "approval",
          promptId: "request:box-approval",
          label: "command",
          readingThreadId: ORCHESTRATOR,
          direct: true,
        },
      ];
      const { reader: index } = yield* reader(world);
      yield* index.read;
      world.box = null;
      yield* TestClock.adjust("6 seconds");
      expect((yield* index.read).index[0]?.entry.status).toBe("offline");
      // Links that cannot be read for a moment forget no machine's kept cards.
      world.namesFail = true;
      yield* TestClock.adjust("6 seconds");
      expect(orchestratorCards((yield* index.read).index)).toEqual([]);
      world.namesFail = false;
      yield* TestClock.adjust("6 seconds");
      expect((yield* index.read).index[0]?.entry.status).toBe("offline");
      // Unlinked and paired again with no read in between, still not answering: nothing from
      // before the unlink.
      world.boxLinkedAt = 50_000;
      yield* TestClock.adjust("6 seconds");
      expect(orchestratorCards((yield* index.read).index)).toEqual([]);
    }),
  );

  it.effect("130 entry threads a linked machine reports leave the orchestrator's local cards", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      // No question of its own: only the walk from the launched thread reads the orchestrator.
      world.questions = { [LAUNCHED]: ["request:launched-question"] };
      world.box = Array.from({ length: 130 }, (_, index) => ({
        threadId: BOX_THREAD,
        title: "Box work",
        kind: "approval" as const,
        promptId: `request:box-${index}`,
        label: "command",
        readingThreadId: ThreadId.make(`thread:entry-${index}`),
      }));
      const { reader: index } = yield* reader(world);
      expect(orchestratorCards((yield* index.read).index)).toEqual([
        [null, LAUNCHED, "request:launched-question", "open"],
      ]);
    }),
  );

  // The remote-child case: this machine runs a task the box delegated; its link card (asked in a
  // run that then ended, as the tool says) must reach the box, which shows it to the owner.
  it.effect("a linked machine asks for its own prompts: only those whose chain leads to it", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      world.secrets = {};
      const delegated = ThreadId.make("thread:delegated-here");
      SHELLS[delegated] = {
        lineage: { parentThreadId: null },
        delegatedFrom: { environmentId: BOX, threadId: BOX_THREAD, title: "Box parent" },
        linkOrigin: { sessionId: BOX_SESSION, label: "box" },
      };
      world.questions[delegated] = ["request:delegated-question"];
      world.links[delegated] = ["item:delegated-link"];
      world.steps = [step("step:delegated", delegated)];
      // The box's task here names the orchestrator as its lane's thread (lane_start): that edge
      // must not carry the owner's own prompts (the orchestrator's, the launched thread's) to it.
      world.lanes = { build: { threadId: ORCHESTRATOR, startedBy: delegated } };
      const { forPeer, reader: index } = yield* reader(world);
      expect(orchestratorCards((yield* index.read).index)).toEqual([
        [null, LAUNCHED, "request:launched-question", "open"],
      ]);
      expect((yield* forPeer(BOX, BOX_SESSION, false))?.prompts).toEqual([
        {
          threadId: delegated,
          title: `Title of ${delegated}`,
          kind: "question",
          promptId: "request:delegated-question",
          label: null,
          project: "Photo Library",
          since: 1_000,
          direct: true,
          readingThreadId: BOX_THREAD,
        },
        {
          threadId: delegated,
          title: `Title of ${delegated}`,
          kind: "pairing",
          promptId: "item:delegated-link",
          label: "pc-a",
          project: "Photo Library",
          direct: true,
          readingThreadId: BOX_THREAD,
        },
      ]);
      expect(
        (yield* forPeer(EnvironmentId.make("environment-other"), BOX_SESSION, false))?.prompts,
      ).toEqual([]);
      // A build that reads steps asks for them: its step, with its reason, after the other prompts.
      const withSteps = yield* forPeer(BOX, BOX_SESSION, true);
      expect(withSteps?.prompts.map((prompt) => prompt.kind)).toEqual([
        "question",
        "pairing",
        "step",
      ]);
      expect(withSteps?.prompts.at(-1)?.why).toBe("the backup reads the photos folder");
      delete SHELLS[delegated];
    }),
  );

  it.effect(
    "a link naming this machine is refused; one naming the box over another session gets none",
    () =>
      Effect.gen(function* () {
        const world = makeWorld();
        const delegated = ThreadId.make("thread:delegated-here");
        SHELLS[delegated] = {
          lineage: { parentThreadId: null },
          delegatedFrom: { environmentId: BOX, threadId: BOX_THREAD, title: "Box parent" },
          linkOrigin: { sessionId: BOX_SESSION, label: "box" },
        };
        world.questions[delegated] = ["request:delegated-question"];
        const { forPeer } = yield* reader(world);
        // Not the owner's own prompts (thread ids, titles, secret labels) to a self-named caller.
        expect(yield* forPeer(HERE, "session:any-link", false)).toBeNull();
        // Another link calling itself the box: the delegated thread is not its session's work.
        expect((yield* forPeer(BOX, "session:other-link", false))?.prompts).toEqual([]);
        delete SHELLS[delegated];
      }),
  );

  it.effect("a link's asks within a moment share one read of the records", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const { forPeer } = yield* reader(world);
      yield* forPeer(BOX, BOX_SESSION, false);
      yield* forPeer(BOX, BOX_SESSION, false);
      // A link naming a new machine on each ask still shares it: no key the caller chooses.
      for (let n = 0; n < 5; n += 1) {
        yield* forPeer(EnvironmentId.make(`environment-x${n}`), BOX_SESSION, false);
      }
      yield* forPeer(BOX, "session:other-link", false);
      expect(world.listed).toBe(1);
      // Past the moment, the records are read again: an answer there drops its prompt.
      yield* TestClock.adjust("3 seconds");
      yield* forPeer(BOX, BOX_SESSION, false);
      expect(world.listed).toBe(2);
    }),
  );

  it.effect("the peer route answers a link's token only, never a browser", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const asked: Array<string> = [];
        const auth = {
          authenticateMcpClient: (incoming: HttpServerRequest.HttpServerRequest) => {
            const authorization = incoming.headers.authorization;
            if (authorization === "Bearer link") {
              return Effect.succeed({ peerLink: true, sessionId: "session:link" } as never);
            }
            if (authorization === "Bearer agent")
              return Effect.succeed({ peerLink: false } as never);
            return Effect.fail(new EnvironmentAuth.ServerAuthMissingCredentialError({}));
          },
        } as unknown as EnvironmentAuth.EnvironmentAuth["Service"];
        const route = HttpRouter.add(
          "GET",
          PromptIndex.PROMPT_INDEX_PEER_PATH,
          PromptIndex.handlePeer(auth, (caller, sessionId, withSteps) => {
            asked.push(`${caller} over ${sessionId}${withSteps ? " with steps" : ""}`);
            return Effect.succeed(caller === HERE ? null : { prompts: [] });
          }),
        );
        const services = yield* Layer.build(
          HttpRouter.serve(route, { disableListenLog: true, disableLogger: true }).pipe(
            Layer.provideMerge(NodeHttpServer.layerTest),
          ),
        );
        const client = Context.get(services, HttpClient.HttpClient);
        const get = (headers: Record<string, string>, query = `?environmentId=${BOX}`) =>
          client
            .execute(
              HttpClientRequest.get(`${PromptIndex.PROMPT_INDEX_PEER_PATH}${query}`, { headers }),
            )
            .pipe(Effect.map((response) => response.status));
        expect(yield* get({ authorization: "Bearer link" })).toBe(200);
        expect(yield* get({ authorization: "Bearer agent" })).toBe(404);
        expect(yield* get({})).toBe(404);
        expect(yield* get({ authorization: "Bearer link", origin: "https://app.example" })).toBe(
          404,
        );
        expect(yield* get({ authorization: "Bearer link" }, "")).toBe(400);
        expect(yield* get({ authorization: "Bearer link" }, `?environmentId=${HERE}`)).toBe(400);
        expect(
          yield* get(
            { authorization: "Bearer link" },
            `?environmentId=${BOX}&${PromptIndex.PEER_WITH_STEPS}`,
          ),
        ).toBe(200);
        expect(asked).toEqual([
          `${BOX} over session:link`,
          `${HERE} over session:link`,
          `${BOX} over session:link with steps`,
        ]);
      }),
    ),
  );

  it.effect(
    "the threads read: live ones with a pending request or a waiting secret or link card",
    () =>
      Effect.gen(function* () {
        const sql = yield* SqlClient.SqlClient;
        const thread = (id: string, fields: { archived?: boolean; deleted?: boolean } = {}) => sql`
        INSERT INTO orchestration_v2_projection_threads (thread_id, project_id, title,
          default_provider, runtime_mode, interaction_mode, active_provider_thread_id, created_at,
          updated_at, archived_at, deleted_at, payload_json)
        VALUES (${id}, 'project:app', ${id}, 'codex', 'full-access', 'default', NULL,
          '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z',
          ${fields.archived === true ? "2026-01-02T00:00:00.000Z" : null},
          ${fields.deleted === true ? "2026-01-02T00:00:00.000Z" : null}, '{}')
      `;
        const request = (id: string, threadId: string, status: string) => sql`
        INSERT INTO orchestration_v2_projection_runtime_requests (runtime_request_id, thread_id,
          node_id, provider_turn_id, kind, status, created_at, resolved_at, payload_json)
        VALUES (${id}, ${threadId}, 'node:x', NULL, 'user_input', ${status},
          '2026-01-01T00:00:00.000Z', NULL, '{}')
      `;
        const item = (id: string, threadId: string, type: string, status: string) => sql`
        INSERT INTO orchestration_v2_projection_turn_items (turn_item_id, thread_id, run_id,
          node_id, provider_thread_id, provider_turn_id, parent_item_id, ordinal, type, status,
          updated_at, payload_json)
        VALUES (${id}, ${threadId}, 'run:x', NULL, NULL, NULL, NULL, 1, ${type}, ${status},
          '2026-01-01T00:00:00.000Z', '{}')
      `;
        for (const id of ["t:question", "t:secret", "t:link", "t:answered", "t:message"]) {
          yield* thread(id);
        }
        yield* thread("t:archived", { archived: true });
        yield* thread("t:deleted", { deleted: true });
        yield* request("r:1", "t:question", "pending");
        yield* request("r:2", "t:answered", "resolved");
        yield* request("r:3", "t:archived", "pending");
        yield* request("r:4", "t:deleted", "pending");
        yield* item("i:1", "t:secret", "secret_request", "waiting");
        yield* item("i:2", "t:link", "link_request", "waiting");
        yield* item("i:3", "t:answered", "secret_request", "completed");
        yield* item("i:4", "t:message", "assistant_message", "waiting");
        yield* request("r:5", "t:link", "pending");
        let compiled: readonly [string, ReadonlyArray<unknown>] | undefined;
        const ids = yield* PromptIndex.threadsWithOpenPrompts().pipe(
          Effect.provideService(Statement.CurrentTransformer, (statement) => {
            compiled = statement.compile();
            return Effect.succeed(statement);
          }),
        );
        expect([...ids].toSorted()).toEqual(["t:link", "t:question", "t:secret"]);
        // Starts from the open prompts, never from every thread.
        const plan = yield* sql.unsafe<{ readonly detail: string }>(
          `EXPLAIN QUERY PLAN ${compiled![0]}`,
          compiled![1],
        );
        const steps = plan.map((row) => row.detail);
        expect(steps.filter((step) => /^SCAN/.test(step))).toEqual([
          "SCAN request USING COVERING INDEX orchestration_v2_projection_requests_recovery_idx",
          "SCAN item USING INDEX orchestration_v2_projection_turn_items_active_run_idx",
          "SCAN prompted",
        ]);
        expect(steps.some((step) => /^SEARCH t .*\(thread_id=\?\)/.test(step))).toBe(true);
      }).pipe(Effect.provide(SqlitePersistence.layerMemory)),
  );
});
