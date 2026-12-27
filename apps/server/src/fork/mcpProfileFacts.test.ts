import * as NodeServices from "@effect/platform-node/NodeServices";
import { CommandId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { assert, describe, it } from "@effect/vitest";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import * as ServerConfig from "../config.ts";
import { ASSISTANT_THREAD_MARKS_FILE } from "./assistantThreadMarks.ts";
import { read } from "./mcpProfileFacts.ts";
import { STARTER_MCP_PROFILES_FILE } from "./starterMcpProfiles.ts";

const PARENT = ThreadId.make("thread:parent");
const LAUNCHED = ThreadId.make("thread:launched");
const child = IdAllocator.derive.delegatedTaskThread({ commandId: CommandId.make("command:a") });
const other = IdAllocator.derive.delegatedTaskThread({ commandId: CommandId.make("command:b") });

/** Writes `name` in the server's state folder. */
const writeState = (name: string, text: string) =>
  Effect.gen(function* () {
    const config = yield* ServerConfig.ServerConfig;
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    yield* fs.makeDirectory(config.stateDir, { recursive: true });
    yield* fs.writeFileString(path.join(config.stateDir, name), text);
  });

const pickRecord = (threads: Record<string, string>) =>
  JSON.stringify({
    version: 1,
    threads: Object.fromEntries(
      Object.entries(threads).map(([id, profile]) => [
        id,
        { profile, parentThreadId: PARENT, recordedAt: "2026-11-29T00:00:00.000Z" },
      ]),
    ),
  });

const run = <A, E>(
  effect: Effect.Effect<A, E, ServerConfig.ServerConfig | FileSystem.FileSystem | Path.Path>,
) =>
  effect.pipe(
    Effect.provide(
      Layer.fresh(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-mcp-facts-" })).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  );

describe("fork.mcpProfileFacts: what only the server knows of a thread's MCP profile (#875)", () => {
  it.effect("gives the starter's pick and the assistant's mark of each thread asked about", () =>
    run(
      Effect.gen(function* () {
        yield* writeState(
          STARTER_MCP_PROFILES_FILE,
          pickRecord({ [child]: "review", [other]: "x" }),
        );
        yield* writeState(
          ASSISTANT_THREAD_MARKS_FILE,
          JSON.stringify({ version: 1, threads: [LAUNCHED, "thread:not-asked"] }),
        );
        const answer = yield* read({ threadIds: [child, PARENT, LAUNCHED, child] });
        // Only the threads asked about: `other`'s pick and the unasked mark stay on the server.
        assert.deepStrictEqual(answer, {
          starterPicks: { state: "answered", picks: [{ threadId: child, profile: "review" }] },
          assistantMarks: { state: "answered", threadIds: [LAUNCHED] },
        });
      }),
    ),
  );

  it.effect("no files: no picks and no marks", () =>
    run(
      Effect.gen(function* () {
        assert.deepStrictEqual(yield* read({ threadIds: [child, PARENT] }), {
          starterPicks: { state: "answered", picks: [] },
          assistantMarks: { state: "answered", threadIds: [] },
        });
      }),
    ),
  );

  it.effect(
    "an unreadable pick record is unknown, with the server's refusal, only for a lineage with a delegate_task child",
    () =>
      run(
        Effect.gen(function* () {
          yield* writeState(STARTER_MCP_PROFILES_FILE, "{ not json");
          const plain = yield* read({ threadIds: [LAUNCHED, PARENT] });
          assert.deepStrictEqual(plain.starterPicks, { state: "answered", picks: [] });
          const delegated = yield* read({ threadIds: [child, PARENT] });
          assert.strictEqual(delegated.starterPicks.state, "unknown");
          assert.include(delegated.starterPicks.reason, STARTER_MCP_PROFILES_FILE);
          assert.include(delegated.starterPicks.reason, "it is not JSON");
          assert.isUndefined(delegated.starterPicks.picks);
        }),
      ),
  );

  it.effect("an unreadable mark list is unknown, never no marks", () =>
    run(
      Effect.gen(function* () {
        yield* writeState(ASSISTANT_THREAD_MARKS_FILE, JSON.stringify({ version: 9, threads: [] }));
        const answer = yield* read({ threadIds: [LAUNCHED] });
        assert.strictEqual(answer.assistantMarks.state, "unknown");
        assert.include(answer.assistantMarks.reason, ASSISTANT_THREAD_MARKS_FILE);
        assert.isUndefined(answer.assistantMarks.threadIds);
      }),
    ),
  );

  it.effect("a server with no state folder cannot say a delegate_task child's pick", () =>
    Effect.gen(function* () {
      const answer = yield* read({ threadIds: [child, PARENT] });
      assert.strictEqual(answer.starterPicks.state, "unknown");
      assert.include(answer.starterPicks.reason, "no state folder");
      assert.deepStrictEqual(answer.assistantMarks, { state: "answered", threadIds: [] });
    }),
  );
});
