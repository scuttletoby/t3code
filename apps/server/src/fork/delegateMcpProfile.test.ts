import * as NodeServices from "@effect/platform-node/NodeServices";
import {
  CommandId,
  OrchestratorMcpFailure,
  ProjectId,
  ServerSettings,
  ThreadId,
} from "@t3tools/contracts";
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
import { type LineageThread, makeThreadMcpProfilesWith } from "./claudeMcpProfile.ts";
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
  const seat = yield* withSettings(
    makeDelegateMcpProfile({
      findThread,
      hasReceipt: (commandId) => Effect.sync(() => receipts.has(commandId)),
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
      readonly stop?: "slots_full" | "dispatch fails";
      readonly whileHeld?: Effect.Effect<void>;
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
        dispatched(commandId);
        yield* hold.started;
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
  return { settings, threads, profileFor, recordFile, dispatched, delegate, receipts, recorded };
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
});
