/**
 * Fork (supervisor step 4): the tick over the server's records and its own file. The state question:
 * a restart keeps the measured gaps, an unreadable source gives no row and is named, the setting off
 * in between starts the count again.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { type ForkSupervisorDryRun, ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import { ServerConfig } from "../../config.ts";
import * as ProjectionStore from "../../orchestration-v2/ProjectionStore.ts";
import * as ProviderSessionManager from "../../orchestration-v2/ProviderSessionManager.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../../peer/PeerLinks.ts";
import * as PullRequestService from "../../pullRequest/PullRequestService.ts";
import { ServerSettingsService } from "../../serverSettings.ts";
import { WAIT_STORE_FILE } from "../../waits/WaitStore.ts";
import * as HeadLedger from "../budgets/headLedger.ts";
import * as DelegatedResultsStore from "../delegatedResults/DelegatedResultsStore.ts";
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

/**
 * Child `c` ended with a report that its parent `p` never got. With `comments`, `c` also opened
 * PR o/r#7, and those are its comments.
 */
const world = (unread: Set<ThreadId>, comments?: ReadonlyArray<Comment>) =>
  Layer.mergeAll(
    Layer.mock(DelegatedResultsStore.DelegatedResultsStore)({
      supervisedTasks: () =>
        Effect.succeed([
          {
            id: "t",
            parent: P,
            child: C,
            status: "completed",
            delivery: "pending",
            result: false,
            prompt: null,
          },
        ]),
    }),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      listActiveShellIndex: () => Effect.succeed([]),
      getThreadShell: (threadId) =>
        unread.has(threadId)
          ? Effect.fail("unreadable" as never)
          : Effect.succeed({
              projectId: "proj",
              archivedAt: null,
              deletedAt: null,
              status: "idle",
            } as never),
      getThreadRecords: ((threadId: ThreadId, fields: ReadonlyArray<string>) =>
        Effect.succeed(
          fields.includes("messages")
            ? { messages: [{ text: "Done." }] }
            : {
                runs: [
                  {
                    id: `${threadId}-r1`,
                    status: "completed",
                    delegatedTaskId: threadId === C ? "t" : null,
                  },
                ],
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
    }),
    HeadLedger.layerMemory,
    Layer.mock(ProviderSessionManager.ProviderSessionManagerV2)({}),
    Layer.mock(PeerLinks.PeerLinks)({}),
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
    read: readDryRun(dryRun).pipe(Effect.map((run) => run!)),
  };
});
const rows = (run: ForkSupervisorDryRun) =>
  run.rows.map(({ key, ticks, wouldSend }) => ({ key, ticks, wouldSend }));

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
});
