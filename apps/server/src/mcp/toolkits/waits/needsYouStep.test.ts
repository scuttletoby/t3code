/**
 * Fork (seamless prompts, issue 808 row 7): the `needs_you_step` tool as the server registers it,
 * over a real state folder. The rules are tested in fork/needsYou/needsYouSteps.test.ts; these
 * tests show the tool records for the calling thread only, reads and withdraws only that thread's
 * steps, sees a person's Done, and is not offered to a client outside any T3 thread.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  EnvironmentId,
  type OrchestrationV2ThreadShell,
  ProviderInstanceId,
  ThreadId,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import { McpSchema, McpServer } from "effect/ai";
import { TestClock } from "effect/testing";

import * as ServerConfig from "../../../config.ts";
import { LaneStore } from "../../../fork/lanes/LaneStore.ts";
import { makeNeedsYouStore, NEEDS_YOU_STEPS_FILE } from "../../../fork/needsYou/needsYouStore.ts";
import { settleStep } from "../../../fork/needsYou/needsYouSteps.ts";
import { listGuardApprovals } from "../../../fork/guardApprovals/guardApprovals.ts";
import {
  approvalSha,
  makeGuardApprovalsStore,
} from "../../../fork/guardApprovals/guardApprovalsStore.ts";
import { readOpenCards } from "../../../fork/openCardsRead.ts";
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

const HELPER = ThreadId.make("thread:helper");

const task = { status: "running" };

const shells: Record<string, OrchestrationV2ThreadShell> = {
  [HELPER]: {
    ...McpToolAccessTestkit.liveThreadShell(HELPER),
    lineage: { parentThreadId: MINE, rootThreadId: MINE, relationshipToParent: "subagent" },
  },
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
          // The parent's task of the helper, and the helper's run that task started.
          getThreadRecords: (threadId: ThreadId) =>
            Effect.sync(() => ({
              subagents:
                threadId === MINE
                  ? [{ id: "task", childThreadId: HELPER, status: task.status }]
                  : [],
              runs: [{ status: "running", delegatedTaskId: "task" }],
            })),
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

/** What a step says beside its title: it stops this task, why, and what would end it. */
const ASK = { blocks: "this_task", why: "the capture test", until: "the capture works" };

const errorText = (result: McpSchema.CallToolResult) => {
  assert.strictEqual(result.isError, true);
  return JSON.stringify(result.content);
};

/** Parks a refused command as a guard kit does: in `refused/`, where no card comes from. */
const park = Effect.fnUntraced(function* (id: string, threadId: ThreadId) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const home = path.join((yield* ServerConfig.ServerConfig).stateDir, "guard-approvals");
  const folder = path.join(home, "refused");
  yield* fs.makeDirectory(folder, { recursive: true, mode: 0o700 });
  yield* fs.chmod(home, 0o700);
  const command = "codex features list | grep fast";
  yield* fs.writeFileString(
    path.join(folder, `${id}.json`),
    JSON.stringify({
      version: 1,
      id,
      guard: "actions-disable-guard",
      threadId,
      command,
      commandSha256: approvalSha(command, []),
      cwd: "/work",
      reason: "starts Codex",
      createdAt: yield* Clock.currentTimeMillis,
    }),
    { mode: 0o600 },
  );
});

/** What the owner sees: the open steps and the guard cards. */
const shown = Effect.gen(function* () {
  const now = yield* Clock.currentTimeMillis;
  const steps = yield* (yield* makeNeedsYouStore).read;
  const world = { shell: () => Effect.succeed(null) };
  const guard = yield* listGuardApprovals(yield* makeGuardApprovalsStore, world, now);
  assert.isTrue(steps.ok && guard.state === "read");
  return {
    steps: steps.ok ? steps.records.filter((record) => record.state === "open") : [],
    guard: guard.state === "read" ? guard.approvals : [],
  };
});

describe("needs_you_step", () => {
  it.effect(
    "an optional step is no card: refused with the reason, its text kept for the parent",
    () =>
      Effect.gen(function* () {
        const step = { step: "Restart the app when you like", blocks: "nothing", why: "a tip" };
        const answer = answered(yield* call(step, HELPER));
        assert.strictEqual(answer.state, "refused");
        assert.include(answer.refused, "blocks nothing");
        assert.include(answer.next, "the thread that started you");
        assert.deepStrictEqual((yield* shown).steps, []);
        const { notes, cards } = yield* readOpenCards();
        assert.deepStrictEqual(cards, []);
        assert.deepStrictEqual(
          notes.map(({ threadId, text, why }) => [threadId, text, why]),
          [[HELPER, step.step, "a tip"]],
        );
        // Nobody started this thread: it says the thing itself, and nothing is kept.
        assert.include(answered(yield* call(step)).next, "your own reply");
        assert.strictEqual((yield* readOpenCards()).notes.length, 1);
      }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect("a card says what stops and what ends it; a cancelled task's helper gets none", () =>
    Effect.gen(function* () {
      const step = "Approve the keychain prompt";
      assert.include(answered(yield* call({ step }, HELPER)).refused, "`blocks`");
      assert.include(
        answered(yield* call({ step, ...ASK, until: " " }, HELPER)).refused,
        "`until`",
      );
      task.status = "cancelled";
      assert.include(answered(yield* call({ step, ...ASK }, HELPER)).refused, "was cancelled");
      task.status = "running";
      assert.deepStrictEqual((yield* shown).steps, []);
      assert.strictEqual(answered(yield* call({ step, ...ASK }, HELPER)).state, "recorded");
    }).pipe(
      Effect.ensuring(Effect.sync(() => void (task.status = "running"))),
      Effect.provide(toolsLayer),
    ),
  );

  it.effect("a sign-in step still passes", () =>
    Effect.gen(function* () {
      const signIn = {
        step: "Sign in to the registry",
        link: "https://example.org/device",
        code: "ABCD-1234",
        blocks: "more",
        why: "no release can be published",
        until: "the login is renewed",
      };
      assert.strictEqual(answered(yield* call(signIn, HELPER)).state, "recorded");
      assert.deepStrictEqual(
        (yield* shown).steps.map(({ step, blocks }) => [step, blocks]),
        [[signIn.step, "more"]],
      );
    }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect("a refused command is a card only once its own thread says it cannot go on", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(1_800_000_000_000);
      const id = "0727".repeat(4);
      yield* park(id, HELPER);
      // Refused, and the helper went on another way: nothing ever shows.
      assert.deepStrictEqual((yield* shown).guard, []);

      const ask = { ...ASK, step: "Run the command", request: id, tried: "the docs, the source" };
      assert.include(answered(yield* call({ ...ask, tried: "" }, HELPER)).refused, "`tried`");
      assert.include(answered(yield* call(ask, OTHER)).refused, "no guard refused this thread");
      assert.deepStrictEqual((yield* shown).guard, []);

      const asked = answered(yield* call(ask, HELPER));
      assert.strictEqual(asked.state, "recorded", asked.next);
      assert.strictEqual(answered(yield* call(ask, HELPER)).state, "open");
      const { guard, steps } = yield* shown;
      assert.deepStrictEqual(
        guard.map((card) => [card.id, card.threadId, card.why, card.tried]),
        [[id, HELPER, ASK.why, ask.tried]],
      );
      assert.deepStrictEqual(steps, []);
    }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect("records a step for the calling thread, once, and reads its state", () =>
    Effect.gen(function* () {
      const recorded = answered(
        yield* call({
          step: "Open System Settings, Privacy, allow T3 Code",
          ...ASK,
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
          ...ASK,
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
      const { id } = answered(yield* call({ ...ASK, step: "Approve the keychain prompt" }));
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
      const { id } = answered(yield* call({ ...ASK, step: "Plug in the security key" }));
      assert.strictEqual(answered(yield* call({ id, withdraw: true }, OTHER)).state, "unknown");
      assert.strictEqual(answered(yield* call({ id, withdraw: true })).state, "withdrawn");
      assert.strictEqual(answered(yield* call({ id })).state, "withdrawn");
    }).pipe(Effect.provide(toolsLayer)),
  );

  it.effect(
    "refuses an empty step and a call with both or neither; an outside client has no such tool",
    () =>
      Effect.gen(function* () {
        const empty = answered(yield* call({ ...ASK, step: "   " }));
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
      assert.strictEqual(
        answered(yield* call({ ...ASK, step: "y".repeat(4_000) })).state,
        "refused",
      );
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
        const record = answered(yield* call({ ...ASK, step: "Approve the dialog" }));
        assert.strictEqual(record.state, "refused");
        assert.include(record.next, "Nothing was recorded");
      }).pipe(Effect.provide(toolsLayer)),
  );
});
