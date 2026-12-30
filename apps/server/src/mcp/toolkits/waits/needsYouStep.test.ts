/**
 * Fork (seamless prompts, issue 808 row 7): the `needs_you_step` tool as the server registers it,
 * over a real state folder. The rules are tested in fork/needsYou/needsYouSteps.test.ts; these
 * tests show the tool records for the calling thread only, reads and withdraws only that thread's
 * steps, sees a person's Done, and is not offered to a client outside any T3 thread.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as McpSchema from "effect/ai/McpSchema";
import * as McpServer from "effect/ai/McpServer";

import * as ServerConfig from "../../../config.ts";
import { LaneStore } from "../../../fork/lanes/LaneStore.ts";
import { makeNeedsYouStore, NEEDS_YOU_STEPS_FILE } from "../../../fork/needsYou/needsYouStore.ts";
import { settleStep } from "../../../fork/needsYou/needsYouSteps.ts";
import * as ThreadManagement from "../../../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../../../peer/PeerForwarding.ts";
import * as RemoteDelegation from "../../../peer/RemoteDelegation.ts";
import { Playtest } from "../../../playtest/PlaytestLayer.ts";
import { ProjectService } from "../../../project/ProjectService.ts";
import * as ProviderRegistry from "../../../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../../../serverSettings.ts";
import { Waits } from "../../../waits/WaitWorker.ts";
import * as ForkToolsTestkit from "./forkTools.testkit.ts";
import * as McpInvocationContext from "../../McpInvocationContext.ts";
import * as McpToolAccessTestkit from "../../McpToolAccess.testkit.ts";
import { BackgroundPolicy } from "../../../background/BackgroundPolicy.ts";
import { SessionStore } from "../../../auth/SessionStore.ts";

const MINE = ThreadId.make("thread:mine");
const OTHER = ThreadId.make("thread:other");

const shells: Record<string, OrchestrationV2ThreadShell> = {
  [MINE]: McpToolAccessTestkit.liveThreadShell(MINE),
  [OTHER]: McpToolAccessTestkit.liveThreadShell(OTHER),
};

const scopeOf = (threadId: ThreadId | null): McpInvocationContext.McpInvocationScope => ({
  environmentId: EnvironmentId.make("needs-you-environment"),
  requestNamespace: "needs-you-session",
  thread:
    threadId === null
      ? undefined
      : {
          threadId,
          providerSessionId: "needs-you-session",
          providerInstanceId: ProviderInstanceId.make("codex"),
        },
  client: undefined,
  issuedAt: 0,
  capabilities: new Set(["orchestration"]),
});

const client = McpSchema.McpServerClient.of({
  clientId: 1,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "needs-you", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "needs-you", version: "1" },
  },
  getClient: Effect.die("unused"),
});

const toolsLayer = ForkToolsTestkit.layer.pipe(
  Layer.provideMerge(
    Layer.mergeAll(
      Layer.succeed(
        ThreadManagement.ThreadManagementService,
        ThreadManagement.ThreadManagementService.of({
          getThreadShell: (threadId: ThreadId) => Effect.succeed(shells[threadId] ?? null),
        } as unknown as ThreadManagement.ThreadManagementService["Service"]),
      ),
      // The other fork tools' services; these tests never call them.
      Layer.mock(Waits)({}),
      Layer.mock(RemoteDelegation.RemoteDelegation)({}),
      Layer.mock(PeerForwarding.PeerForwarding)({}),
      Layer.mock(Playtest)({ filePath: "unused" }),
      Layer.mock(ProjectService)({}),
      Layer.mock(ProviderRegistry.ProviderRegistry)({}),
      Layer.mock(LaneStore)({}),
      Layer.mock(BackgroundPolicy)({}),
      Layer.mock(SessionStore)({ cookieName: "unused", legacyCookieName: undefined }),
      ServerSettingsService.layerTest({}),
      ServerConfig.layerTest(process.cwd(), { prefix: "t3-needs-you-tool-" }).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  ),
);

type Answer = {
  readonly state: string;
  readonly id: string | null;
  readonly refused: string | null;
  readonly next: string;
};

const call = (args: Record<string, unknown>, caller: ThreadId | null = MINE) =>
  Effect.gen(function* () {
    const server = yield* McpServer.McpServer;
    return yield* server
      .callTool({ name: "needs_you_step", arguments: args })
      .pipe(
        Effect.provideService(McpInvocationContext.McpInvocationContext, scopeOf(caller)),
        Effect.provideService(McpSchema.McpServerClient, client),
      );
  });

const answered = (result: McpSchema.CallToolResult) => {
  assert.notStrictEqual(result.isError, true, JSON.stringify(result.content));
  return result.structuredContent as Answer;
};

const errorText = (result: McpSchema.CallToolResult) => {
  assert.strictEqual(result.isError, true);
  return JSON.stringify(result.content);
};

describe("needs_you_step", () => {
  it.effect("records a step for the calling thread, once, and reads its state", () =>
    Effect.gen(function* () {
      const recorded = answered(
        yield* call({
          step: "Open System Settings, Privacy, allow T3 Code",
          why: "screen capture",
          code: "open settings",
          link: "https://example.org/help",
        }),
      );
      assert.strictEqual(recorded.state, "recorded");
      assert.match(recorded.id ?? "", /^step_[0-9a-f]{16}$/);
      assert.include(recorded.next, "Do not wait");

      // The same step again is the same record.
      const again = answered(
        yield* call({
          step: "Open System Settings,  Privacy, allow T3 Code",
          code: "open settings",
          link: "https://example.org/help",
        }),
      );
      assert.deepStrictEqual([again.state, again.id], ["open", recorded.id]);

      const store = yield* makeNeedsYouStore;
      const loaded = yield* store.read;
      assert.isTrue(loaded.ok);
      if (!loaded.ok) return;
      assert.strictEqual(loaded.records[0]?.code, "open settings");
      assert.strictEqual(loaded.records[0]?.link, "https://example.org/help");
      assert.deepStrictEqual(
        loaded.records.map((r) => [r.threadId, r.step, r.why, r.state]),
        [[MINE, "Open System Settings, Privacy, allow T3 Code", "screen capture", "open"]],
      );

      assert.strictEqual(answered(yield* call({ id: recorded.id })).state, "open");
      // Another thread cannot read it.
      assert.strictEqual(answered(yield* call({ id: recorded.id }, OTHER)).state, "unknown");
    }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect("sees a person's Done, and a later withdraw keeps it done", () =>
    Effect.gen(function* () {
      const { id } = answered(yield* call({ step: "Approve the keychain prompt" }));
      assert.isNotNull(id);
      const store = yield* makeNeedsYouStore;
      const now = yield* Clock.currentTimeMillis;
      yield* store.update((records) => {
        const settled = settleStep(records, { id: id!, by: { kind: "person" }, now });
        return { records: settled.type === "settled" ? settled.records : null, answer: null };
      });
      const read = answered(yield* call({ id }));
      assert.strictEqual(read.state, "done");
      assert.include(read.next, "try again");
      assert.strictEqual(answered(yield* call({ id, withdraw: true })).state, "done");
    }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect("withdraws only the calling thread's own step", () =>
    Effect.gen(function* () {
      const { id } = answered(yield* call({ step: "Plug in the security key" }));
      assert.strictEqual(answered(yield* call({ id, withdraw: true }, OTHER)).state, "unknown");
      assert.strictEqual(answered(yield* call({ id, withdraw: true })).state, "withdrawn");
      assert.strictEqual(answered(yield* call({ id })).state, "withdrawn");
    }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect(
    "refuses an empty step and a call with both or neither; an outside client has no such tool",
    () =>
      Effect.gen(function* () {
        const empty = answered(yield* call({ step: "   " }));
        assert.deepStrictEqual([empty.state, empty.refused], ["refused", "the step is empty"]);
        assert.include(errorText(yield* call({})), "either `step`");
        assert.include(errorText(yield* call({ step: "a", id: "b" })), "either `step`");
        assert.include(errorText(yield* call({ step: "a", withdraw: true })), "`withdraw` needs");
        // A client outside any T3 thread is not offered the tool at all.
        const outside = yield* call({ step: "a" }, null).pipe(Effect.flip);
        assert.include(String(outside), "not found");
      }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect("refuses a huge step, why or id before reading it", () =>
    Effect.gen(function* () {
      const huge = "x".repeat(5_000);
      for (const args of [{ step: huge }, { step: "a", why: huge }, { id: huge }]) {
        const refused = yield* call(args).pipe(Effect.flip);
        assert.include(String(refused), "at most 4000");
      }
      // Up to the limit is accepted (and folded to one stored line).
      assert.strictEqual(answered(yield* call({ step: "y".repeat(4_000) })).state, "refused");
    }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect(
    "an id read of an unreadable file says to read again later, not that nothing was recorded",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        yield* fs.makeDirectory(config.stateDir, { recursive: true });
        yield* fs.writeFileString(path.join(config.stateDir, NEEDS_YOU_STEPS_FILE), "not json");

        const read = answered(yield* call({ id: "step_0000000000000000" }));
        assert.strictEqual(read.state, "refused");
        assert.notInclude(read.next, "Nothing was recorded");
        assert.notInclude(read.next, "Do not retry");
        assert.include(read.next, "read it again later");

        // Recording on that file still says nothing was recorded.
        const record = answered(yield* call({ step: "Approve the dialog" }));
        assert.strictEqual(record.state, "refused");
        assert.include(record.next, "Nothing was recorded");
      }).pipe(Effect.provide(toolsLayer)),
  );
});
