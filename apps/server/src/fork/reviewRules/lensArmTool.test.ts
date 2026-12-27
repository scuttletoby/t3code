/**
 * Fork: the `lens_arm` handler (lensArmTool.ts) refuses before the server is asked: a thread below full access or in
 * plan mode (it would post and arm with no approval), and a linked environment's fenced work (it would post as this
 * environment's gh login). A full-access thread in default mode is passed on, with its own id and project.
 */
import { assert, it } from "@effect/vitest";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as McpInvocationContext from "../../mcp/McpInvocationContext.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import { Waits } from "../../waits/WaitWorker.ts";
import type { LensStartServer } from "./lensStartServer.ts";
import { lensArmCall } from "./lensArmTool.ts";

const THREAD = ThreadId.make("thread-orchestrator");
const PROJECT = ProjectId.make("project-a");

const scope: McpInvocationContext.McpInvocationScope = {
  environmentId: EnvironmentId.make("environment-a"),
  requestNamespace: "session-1",
  thread: {
    threadId: THREAD,
    providerSessionId: "session-1",
    providerInstanceId: ProviderInstanceId.make("claude"),
  },
  client: undefined,
  capabilities: new Set(["orchestration"]),
  issuedAt: 1,
};

const run = (shell: Record<string, unknown>, asked: Array<unknown>) =>
  lensArmCall({ pr: 7, why: "typo fix" }).pipe(
    Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
    Effect.provide(
      Layer.mergeAll(
        Layer.mock(ThreadManagement.ThreadManagementService)({
          getThreadShell: () =>
            Effect.succeed({
              id: THREAD,
              projectId: PROJECT,
              deletedAt: null,
              runtimeMode: "full-access",
              interactionMode: "default",
              lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: THREAD },
              ...shell,
            } as never),
        }),
        Layer.mock(Waits)({
          lensStart: {
            arm: (args: unknown) =>
              Effect.sync(() => {
                asked.push(args);
                return {
                  pr: 7,
                  head: null,
                  state: "refused",
                  code: "unread",
                  override: null,
                  mergeMethod: null,
                  round: null,
                  notes: [],
                  next: "x",
                };
              }),
          } as unknown as LensStartServer,
        }),
      ),
    ),
  );

it.effect("a full-access thread in default mode is passed on as itself", () =>
  Effect.gen(function* () {
    const asked: Array<unknown> = [];
    const result = yield* run({}, asked);
    assert.strictEqual(result.code, "unread");
    assert.deepStrictEqual(asked, [
      { threadId: THREAD, projectId: PROJECT, pr: 7, why: "typo fix" },
    ]);
  }),
);

it.effect("plan mode, approval-required and a fenced link's work are refused, nothing asked", () =>
  Effect.gen(function* () {
    for (const shell of [
      { interactionMode: "plan" },
      { runtimeMode: "approval-required" },
      { linkOrigin: { sessionId: "link-1", label: "the laptop", access: "approval-required" } },
    ]) {
      const asked: Array<unknown> = [];
      const failure = yield* run(shell, asked).pipe(Effect.flip);
      assert.strictEqual(failure.code, "capability_denied", JSON.stringify(shell));
      assert.deepStrictEqual(asked, []);
    }
  }),
);
