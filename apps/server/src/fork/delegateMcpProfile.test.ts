import * as NodeServices from "@effect/platform-node/NodeServices";
import { CommandId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import { ServerSettings } from "@t3tools/contracts/settings";
import { assert, describe, it } from "@effect/vitest";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import * as ServerConfig from "../config.ts";
import * as ServerSettingsService from "../serverSettings.ts";
import {
  type LineageThread,
  claudeMcpProfileForThread,
  makeThreadMcpProfilesWith,
} from "./claudeMcpProfile.ts";
import { makeDelegateMcpProfile } from "./delegateMcpProfile.ts";
import type { McpProfileSet } from "./mcpProfile.ts";
import { STARTER_MCP_PROFILES_FILE } from "./starterMcpProfiles.ts";

const fromFile = Schema.decodeSync(ServerSettings);
const PROJECT = ProjectId.make("project");
const PARENT = ThreadId.make("thread:parent");

const PROFILES: { readonly docs: McpProfileSet; readonly review: McpProfileSet } = {
  docs: { servers: ["docs", "game"], t3Tools: "all" },
  review: { servers: ["docs"], t3Tools: ["threads"] },
};

const lineageThread = (id: ThreadId, parent: ThreadId | null): LineageThread => ({
  id,
  projectId: PROJECT,
  lineage: {
    parentThreadId: parent,
    relationshipToParent: parent === null ? null : "subagent",
    rootThreadId: PARENT,
  },
});

const childOf = (commandId: string) =>
  IdAllocator.derive.delegatedTaskThread({ commandId: CommandId.make(commandId) });

/**
 * The seat-2 check and every later read of a thread's profile, over one settings value the test
 * changes, a state folder of its own and a thread store of `threads` (the parent, plus any child
 * the test says the dispatch made).
 */
const harness = Effect.gen(function* () {
  const settings: { current: Record<string, unknown> } = {
    current: { mcpProfiles: PROFILES, mcpThreadProfiles: { [PARENT]: "docs" } },
  };
  const threads = new Map<ThreadId, LineageThread>([[PARENT, lineageThread(PARENT, null)]]);
  const findThread = (id: ThreadId) => Effect.succeed(threads.get(id) ?? null);
  const service = yield* ServerSettingsService.ServerSettingsService;
  const withSettings = <A, E, R>(effect: Effect.Effect<A, E, R>) =>
    Effect.provideService(effect, ServerSettingsService.ServerSettingsService, {
      ...service,
      getSettings: Effect.suspend(() => Effect.succeed(fromFile(settings.current))),
    });
  /** Command ids the dispatch accepted (the thread service's receipts). */
  const receipts = new Set<string>();
  /** `fail`: every receipt read fails; `failAfterCommit`: they fail once the dispatch committed. */
  const receiptReads = { fail: false, failAfterCommit: false };
  const seat = yield* withSettings(
    makeDelegateMcpProfile({
      findThread,
      receipts: (commandId) =>
        receiptReads.fail
          ? Effect.fail("the receipt store is down")
          : Effect.sync(() => receipts.has(commandId)),
    }),
  );
  const profileFor = yield* withSettings(makeThreadMcpProfilesWith(findThread));
  const config = yield* ServerConfig.ServerConfig;
  const path = yield* Path.Path;
  const recordFile = path.join(config.stateDir, STARTER_MCP_PROFILES_FILE);
  /** The child of `commandId`, as the dispatch makes it: later reads find it in the store. */
  const dispatched = (commandId: string, parent: ThreadId = PARENT) => {
    const id = childOf(commandId);
    threads.set(id, lineageThread(id, parent));
    return id;
  };
  /**
   * Seat 2 as the service runs it, in the call's scope: the check, the slot gate (`slots_full`
   * refuses there), the claim, `whileHeld`, then the dispatch (`dispatch fails` stops before it),
   * which makes the child and its receipt.
   */
  const delegate = (
    commandId: string,
    pick: string | undefined,
    isRetry = false,
    options: {
      readonly stop?: "slots_full" | "dispatch fails" | "after commit";
      readonly whileHeld?: Effect.Effect<void>;
      readonly whileStarted?: Effect.Effect<void>;
    } = {},
  ) =>
    Effect.scoped(
      Effect.gen(function* () {
        const input = {
          isRetry,
          callerThreadId: PARENT,
          request: {
            commandId: CommandId.make(commandId),
            input: pick === undefined ? {} : { narrowMcpProfile: pick },
          },
        };
        yield* seat.check(input);
        if (options.stop === "slots_full") {
          return yield* new OrchestratorMcpFailure({ code: "slots_full", message: "full" });
        }
        const hold = yield* seat.claim(input);
        if (options.whileHeld !== undefined) yield* options.whileHeld;
        if (options.stop === "dispatch fails") {
          return yield* new OrchestratorMcpFailure({ code: "orchestration_error", message: "no" });
        }
        receipts.add(commandId);
        if (options.stop === "after commit") {
          // The dispatch committed, but the call fails before the child shows in the store.
          if (receiptReads.failAfterCommit) receiptReads.fail = true;
          return yield* new OrchestratorMcpFailure({
            code: "orchestration_error",
            message: "late",
          });
        }
        dispatched(commandId);
        yield* hold.started;
        if (options.whileStarted !== undefined) yield* options.whileStarted;
        yield* hold.release;
      }),
    );
  /** The record's entries, by child id (none when there is no file). */
  const recorded = Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    if (!(yield* fs.exists(recordFile))) return {};
    const text = yield* fs.readFileString(recordFile);
    return (JSON.parse(text) as { threads: Record<string, { profile: string }> }).threads;
  });
  return {
    settings,
    threads,
    profileFor,
    recordFile,
    dispatched,
    delegate,
    receipts,
    receiptReads,
    recorded,
  };
});

const run = <A, E>(
  effect: Effect.Effect<
    A,
    E,
    | ServerConfig.ServerConfig
    | ServerSettingsService.ServerSettingsService
    | FileSystem.FileSystem
    | Path.Path
  >,
) =>
  effect.pipe(
    Effect.provide(
      Layer.mergeAll(
        ServerSettingsService.ServerSettingsService.layerTest(),
        Layer.fresh(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-starter-pick-" })),
      ).pipe(Layer.provideMerge(NodeServices.layer)),
    ),
  );

/** The refusal's code and its whole text (the message, as the agent reads it). */
const failureOf = (exit: Exit.Exit<unknown, unknown>) => {
  assert.isTrue(Exit.isFailure(exit));
  const text = JSON.stringify(exit);
  return { code: /"code":"([a-z_]+)"/.exec(text)?.[1], message: text };
};

describe("delegate_task narrowMcpProfile: a starter gives its sub-agent fewer tools (#875 PR 6)", () => {
  it.effect(
    "records a narrower pick before the dispatch; the child and its own sub-agents get it",
    () =>
      run(
        Effect.gen(function* () {
          const h = yield* harness;
          yield* h.delegate("command:review", "review");
          const child = h.dispatched("command:review");
          const own = yield* h.profileFor(lineageThread(child, PARENT));
          assert.strictEqual(own.name, "review");
          assert.strictEqual(own.source, "starter-pick");
          assert.deepStrictEqual(own.profile, PROFILES.review);
          // The child's own sub-agent is cut to the pick, not to the grandparent's wider docs.
          const grandchild = ThreadId.make("thread:grandchild");
          h.threads.set(grandchild, lineageThread(grandchild, child));
          const below = yield* h.profileFor(lineageThread(grandchild, child));
          assert.deepStrictEqual(below.profile, PROFILES.review);
          // Its own sibling, started with no pick, keeps the parent's profile as before.
          const sibling = h.dispatched("command:plain");
          const plain = yield* h.profileFor(lineageThread(sibling, PARENT));
          assert.deepStrictEqual(plain.profile, PROFILES.docs);
        }),
      ),
  );

  it.effect("refuses a wider pick or an unknown name before anything starts, records nothing", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        const wider = failureOf(yield* Effect.exit(h.delegate("command:wide", "all")));
        assert.strictEqual(wider.code, "capability_denied");
        assert.include(wider.message, "keeps MCP servers that one does not");
        const unknown = failureOf(yield* Effect.exit(h.delegate("command:typo", "reveiw")));
        assert.strictEqual(unknown.code, "invalid_request");
        assert.include(unknown.message, "reveiw");
        const fs = yield* FileSystem.FileSystem;
        assert.isFalse(yield* fs.exists(h.recordFile));
      }),
    ),
  );

  it.effect("a call with no pick writes nothing and the child resolves as before", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        yield* h.delegate("command:none", undefined);
        yield* h.delegate("command:blank", "  ");
        const fs = yield* FileSystem.FileSystem;
        assert.isFalse(yield* fs.exists(h.recordFile));
      }),
    ),
  );

  it.effect("a retry keeps the first pick: the same one passes, a different one is refused", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        yield* h.delegate("command:retry", "review");
        const child = h.dispatched("command:retry");
        yield* h.delegate("command:retry", "review", true);
        yield* h.delegate("command:retry", undefined, true);
        const changed = failureOf(yield* Effect.exit(h.delegate("command:retry", "docs", true)));
        assert.strictEqual(changed.code, "invalid_request");
        assert.include(changed.message, "review");
        // A retry of a call accepted with no pick cannot add one to the running child either.
        yield* h.delegate("command:first-plain", undefined);
        h.dispatched("command:first-plain");
        const added = failureOf(
          yield* Effect.exit(h.delegate("command:first-plain", "review", true)),
        );
        assert.strictEqual(added.code, "invalid_request");
        const own = yield* h.profileFor(lineageThread(child, PARENT));
        assert.strictEqual(own.name, "review");
      }),
    ),
  );

  it.effect("two delegations at once both keep their picks (one writer at a time)", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        const ids = Array.from({ length: 6 }, (_, index) => `command:at-once-${index}`);
        yield* Effect.forEach(ids, (id) => h.delegate(id, "review"), { concurrency: "unbounded" });
        for (const id of ids) {
          const child = h.dispatched(id);
          assert.strictEqual((yield* h.profileFor(lineageThread(child, PARENT))).name, "review");
        }
      }),
    ),
  );

  it.effect("a record that cannot be read refuses delegated children, never widens them", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        yield* h.delegate("command:before", "review");
        const child = h.dispatched("command:before");
        const fs = yield* FileSystem.FileSystem;
        yield* fs.writeFileString(h.recordFile, "{ not json");
        const exit = yield* Effect.exit(h.profileFor(lineageThread(child, PARENT)));
        assert.isTrue(Exit.isFailure(exit));
        assert.include(JSON.stringify(exit), STARTER_MCP_PROFILES_FILE);
        // A thread that is no delegated child does not read it, so it is not refused.
        assert.strictEqual((yield* h.profileFor(lineageThread(PARENT, null))).name, "docs");
        // A new pick cannot be recorded, so it is refused before anything starts.
        const refused = failureOf(yield* Effect.exit(h.delegate("command:after", "review")));
        assert.strictEqual(refused.code, "invalid_request");
        // The owner's pick for the child still stands.
        h.settings.current = {
          ...h.settings.current,
          mcpThreadProfiles: { [PARENT]: "docs", [child]: "review" },
        };
        assert.strictEqual((yield* h.profileFor(lineageThread(child, PARENT))).name, "review");
      }),
    ),
  );

  it.effect("a recorded pick whose profile is later removed refuses the child's turn", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        yield* h.delegate("command:removed", "review");
        const child = h.dispatched("command:removed");
        h.settings.current = { ...h.settings.current, mcpProfiles: { docs: PROFILES.docs } };
        const exit = yield* Effect.exit(h.profileFor(lineageThread(child, PARENT)));
        assert.isTrue(Exit.isFailure(exit));
        assert.include(JSON.stringify(exit), "review");
      }),
    ),
  );

  it.effect(
    "two calls at once with one clientRequestId: the first pick wins, a different one is refused",
    () =>
      run(
        Effect.gen(function* () {
          const h = yield* harness;
          const held = yield* Deferred.make<void>();
          const go = yield* Deferred.make<void>();
          const first = yield* Effect.forkChild(
            h.delegate("command:same", "review", false, {
              whileHeld: Effect.andThen(Deferred.succeed(held, undefined), Deferred.await(go)),
            }),
          );
          yield* Deferred.await(held);
          // Both calls read no receipt before the dispatch, so neither is a retry.
          const wider = failureOf(yield* Effect.exit(h.delegate("command:same", "docs")));
          assert.strictEqual(wider.code, "invalid_request");
          assert.include(wider.message, "Another delegate_task call");
          const none = failureOf(yield* Effect.exit(h.delegate("command:same", undefined)));
          assert.include(none.message, "Another delegate_task call");
          yield* Deferred.succeed(go, undefined);
          yield* Fiber.join(first);
          // A late call that read no receipt before the dispatch finds it now: the first pick stands.
          const late = failureOf(yield* Effect.exit(h.delegate("command:same", "docs")));
          assert.include(late.message, 'started with narrowMcpProfile \\"review\\"');
          const child = h.dispatched("command:same");
          assert.strictEqual((yield* h.profileFor(lineageThread(child, PARENT))).name, "review");
        }),
      ),
  );

  it.effect("a call refused by the slot gate writes no pick; its retry without one gets none", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        const full = failureOf(
          yield* Effect.exit(h.delegate("command:full", "review", false, { stop: "slots_full" })),
        );
        assert.strictEqual(full.code, "slots_full");
        assert.deepStrictEqual(yield* h.recorded, {});
        yield* h.delegate("command:full", undefined);
        const child = h.dispatched("command:full");
        const own = yield* h.profileFor(lineageThread(child, PARENT));
        assert.deepStrictEqual(own.profile, PROFILES.docs);
      }),
    ),
  );

  it.effect(
    "a call stopped before its child is made removes its pick, also once it is deleted",
    () =>
      run(
        Effect.gen(function* () {
          const h = yield* harness;
          const stopped = yield* Effect.exit(
            h.delegate("command:stopped", "review", false, { stop: "dispatch fails" }),
          );
          assert.isTrue(Exit.isFailure(stopped));
          assert.deepStrictEqual(yield* h.recorded, {});
          // The owner deletes the profile; the retry names no pick, and its child runs.
          h.settings.current = { ...h.settings.current, mcpProfiles: { docs: PROFILES.docs } };
          yield* h.delegate("command:stopped", undefined);
          const child = h.dispatched("command:stopped");
          const own = yield* h.profileFor(lineageThread(child, PARENT));
          assert.deepStrictEqual(own.profile, PROFILES.docs);
        }),
      ),
  );

  it.effect("a pick a stopped server left behind is dropped by the retry that names none", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        const fs = yield* FileSystem.FileSystem;
        const child = childOf("command:crashed");
        const entry = {
          profile: "review",
          parentThreadId: PARENT,
          recordedAt: "2026-11-28T00:00:00Z",
        };
        yield* fs.writeFileString(
          h.recordFile,
          JSON.stringify({ version: 1, threads: { [child]: entry } }),
        );
        yield* h.delegate("command:crashed", undefined);
        assert.deepStrictEqual(yield* h.recorded, {});
        const own = yield* h.profileFor(lineageThread(child, PARENT));
        assert.deepStrictEqual(own.profile, PROFILES.docs);
      }),
    ),
  );

  it.effect("a hand-padded recorded name still matches its retry", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        const fs = yield* FileSystem.FileSystem;
        const child = h.dispatched("command:padded");
        h.receipts.add("command:padded");
        const entry = {
          profile: " review ",
          parentThreadId: PARENT,
          recordedAt: "2026-11-28T00:00:00Z",
        };
        yield* fs.writeFileString(
          h.recordFile,
          JSON.stringify({ version: 1, threads: { [child]: entry } }),
        );
        yield* h.delegate("command:padded", "review", true);
        assert.strictEqual((yield* h.profileFor(lineageThread(child, PARENT))).name, "review");
      }),
    ),
  );

  it.effect(
    "a retry that finds its child in the thread store keeps its pick, whatever the receipt says",
    () =>
      run(
        Effect.gen(function* () {
          const h = yield* harness;
          yield* h.delegate("command:made", "review");
          const child = h.dispatched("command:made");
          // The retry read no receipt (it is not a retry to the service), but the child is there.
          h.receipts.delete("command:made");
          yield* h.delegate("command:made", undefined);
          const wider = failureOf(yield* Effect.exit(h.delegate("command:made", "docs")));
          assert.include(wider.message, 'started with narrowMcpProfile \\"review\\"');
          assert.strictEqual((yield* h.profileFor(lineageThread(child, PARENT))).name, "review");
        }),
      ),
  );

  it.effect("a receipt read that fails refuses the retry; the running child keeps its pick", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        yield* h.delegate("command:unread", "review");
        const child = childOf("command:unread");
        // The thread store does not show the child yet, and its receipt cannot be read.
        h.threads.delete(child);
        h.receiptReads.fail = true;
        const none = failureOf(yield* Effect.exit(h.delegate("command:unread", undefined)));
        assert.strictEqual(none.code, "invalid_request");
        assert.include(none.message, "cannot be read");
        const wider = failureOf(yield* Effect.exit(h.delegate("command:unread", "docs")));
        assert.include(wider.message, "cannot be read");
        assert.strictEqual((yield* h.recorded)[child]?.profile, "review");
      }),
    ),
  );

  it.effect(
    "a call that fails after its child was made keeps the pick when nothing proves otherwise",
    () =>
      run(
        Effect.gen(function* () {
          const h = yield* harness;
          // The dispatch commits (a receipt), the call fails before the child is marked started, and
          // the receipt read then fails: the record stays.
          h.receiptReads.failAfterCommit = true;
          const exit = yield* Effect.exit(
            h.delegate("command:committed", "review", false, { stop: "after commit" }),
          );
          assert.isTrue(Exit.isFailure(exit));
          const child = childOf("command:committed");
          assert.strictEqual((yield* h.recorded)[child]?.profile, "review");
          h.receiptReads.fail = false;
          h.dispatched("command:committed");
          assert.strictEqual((yield* h.profileFor(lineageThread(child, PARENT))).name, "review");
        }),
      ),
  );

  // regression: a retry naming no pick was refused until the child's workspace was ready, though
  // no pick keeps the first one on every other retry.
  it.effect(
    "a retry while the child is still being prepared keeps its pick; another pick is refused",
    () =>
      run(
        Effect.gen(function* () {
          const h = yield* harness;
          const held = yield* Deferred.make<void>();
          const go = yield* Deferred.make<void>();
          const first = yield* Effect.forkChild(
            h.delegate("command:preparing", "review", false, {
              whileStarted: Effect.andThen(Deferred.succeed(held, undefined), Deferred.await(go)),
            }),
          );
          yield* Deferred.await(held);
          yield* h.delegate("command:preparing", undefined, true);
          yield* h.delegate("command:preparing", "review", true);
          const other = failureOf(
            yield* Effect.exit(h.delegate("command:preparing", "docs", true)),
          );
          assert.strictEqual(other.code, "invalid_request");
          assert.include(other.message, "still being prepared");
          yield* Deferred.succeed(go, undefined);
          yield* Fiber.join(first);
          // The retries took no share of the first call's hold: its pick stays recorded and applied.
          const child = h.dispatched("command:preparing");
          assert.strictEqual((yield* h.recorded)[child]?.profile, "review");
          assert.strictEqual((yield* h.profileFor(lineageThread(child, PARENT))).name, "review");
          yield* h.delegate("command:preparing", undefined, true);
        }),
      ),
  );

  it.effect("the plan read reads the pick too", () =>
    run(
      Effect.gen(function* () {
        const h = yield* harness;
        yield* h.delegate("command:plan", "review");
        const child = h.dispatched("command:plan");
        const plan = yield* claudeMcpProfileForThread(
          fromFile(h.settings.current),
          lineageThread(child, PARENT),
          ["t3-code"],
          (id) => Effect.succeed(h.threads.get(id) ?? null),
        );
        assert.strictEqual(plan.name, "review");
      }),
    ),
  );
});

describe("starter picks with no state folder (#875 PR 6)", () => {
  it.effect("a delegated child whose picks cannot be read is refused, never run without them", () =>
    Effect.gen(function* () {
      const child = childOf("command:no-folder");
      const threads = new Map([
        [PARENT, lineageThread(PARENT, null)],
        [child, lineageThread(child, PARENT)],
      ]);
      const profileFor = yield* makeThreadMcpProfilesWith((id) =>
        Effect.succeed(threads.get(id) ?? null),
      );
      const exit = yield* Effect.exit(profileFor(lineageThread(child, PARENT)));
      assert.include(JSON.stringify(exit), "no state folder");
      // A thread that is no delegated child reads none, so it runs.
      assert.strictEqual((yield* profileFor(lineageThread(PARENT, null))).name, "all");
    }).pipe(
      Effect.provide(
        ServerSettingsService.ServerSettingsService.layerTest().pipe(
          Layer.provideMerge(NodeServices.layer),
        ),
      ),
    ),
  );
});
