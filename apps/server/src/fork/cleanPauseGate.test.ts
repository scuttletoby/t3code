import type { HookInput } from "@anthropic-ai/claude-agent-sdk";
import { assert, describe, it } from "@effect/vitest";
import { ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";

import {
  askCleanPause,
  cleanPauseHook,
  compactReportHook,
  registerCleanPauseCheck,
} from "./cleanPauseGate.ts";

const threadId = ThreadId.make("thread-clean-pause");
const tool = { id: "toolu_1", name: "Bash" };

/** What the thread's hook answers for a call to `name`. */
const hookAnswer = (name: string, over: Record<string, unknown> = {}) =>
  Effect.promise(() =>
    cleanPauseHook(threadId).hooks[0]!(
      {
        hook_event_name: "PreToolUse",
        tool_name: name,
        tool_input: {},
        tool_use_id: "toolu_1",
        session_id: "session",
        transcript_path: "/tmp/transcript.jsonl",
        cwd: "/workspace",
        ...over,
      } as unknown as HookInput,
      "toolu_1",
      { signal: new AbortController().signal },
    ),
  );

const hold = { kind: "hold", refusal: "held: it did not run" } as const;

describe("cleanPauseGate", () => {
  it.effect("no check registered: every call runs", () =>
    Effect.gen(function* () {
      assert.deepEqual(yield* Effect.promise(() => askCleanPause({ threadId, tool })), {
        kind: "run",
      });
      assert.deepEqual(yield* hookAnswer("Bash"), {});
    }),
  );

  it.effect("a hold refuses the call before it starts, with the hold's refusal", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const asks: Array<unknown> = [];
        yield* registerCleanPauseCheck(async (ask) => {
          asks.push(ask);
          return ask.tool.name === "Bash" ? hold : { kind: "run" };
        });
        assert.deepEqual(yield* hookAnswer("Bash"), {
          hookSpecificOutput: {
            hookEventName: "PreToolUse",
            permissionDecision: "deny",
            permissionDecisionReason: hold.refusal,
          },
        });
        assert.deepEqual(yield* hookAnswer("Read"), {});
        assert.deepEqual(asks, [
          { threadId, tool: { id: "toolu_1", name: "Bash" } },
          { threadId, tool: { id: "toolu_1", name: "Read" } },
        ]);
      }),
    ),
  );

  it.effect(
    "a note runs the call and tells the agent; a read's file, a sub-agent and background work are named",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const asks: Array<unknown> = [];
          yield* registerCleanPauseCheck(async (ask) => {
            asks.push(ask);
            return { kind: "note", note: "Context 151K: end the turn" };
          });
          assert.deepEqual(
            yield* hookAnswer("Read", { tool_input: { file_path: "/w/state.md" } }),
            {
              hookSpecificOutput: {
                hookEventName: "PreToolUse",
                additionalContext: "Context 151K: end the turn",
              },
            },
          );
          yield* hookAnswer("Bash", { agent_id: "agent-1" });
          yield* hookAnswer("Bash", { tool_input: { command: "x", run_in_background: true } });
          assert.deepEqual(asks, [
            { threadId, tool: { id: "toolu_1", name: "Read" }, readPath: "/w/state.md" },
            { threadId, tool: { id: "toolu_1", name: "Bash" }, subagent: true },
            { threadId, tool: { id: "toolu_1", name: "Bash" }, startsBackground: true },
          ]);
        }),
      ),
  );

  it.effect(
    "PreCompact reports the thread and trigger, never blocks, and is quiet unregistered or for a sub-agent",
    () =>
      Effect.gen(function* () {
        const compact = (trigger: string, agentId?: string) =>
          Effect.promise(() =>
            compactReportHook(threadId).hooks[0]!(
              {
                hook_event_name: "PreCompact",
                trigger,
                custom_instructions: null,
                ...(agentId === undefined ? {} : { agent_id: agentId }),
              } as unknown as HookInput,
              undefined,
              { signal: new AbortController().signal },
            ),
          );
        const reports: Array<unknown> = [];
        yield* Effect.scoped(
          Effect.gen(function* () {
            yield* registerCleanPauseCheck(
              async () => ({ kind: "run" }),
              (report) => reports.push(report),
            );
            assert.deepEqual(yield* compact("auto"), {});
            // A sub-agent compacting its own context is not the thread's session.
            assert.deepEqual(yield* compact("auto", "agent-1"), {});
          }),
        );
        assert.deepEqual(yield* compact("auto"), {});
        assert.deepEqual(reports, [{ threadId, trigger: "auto" }]);
      }),
  );

  it.effect.each([
    { name: "throws", check: async () => Promise.reject(new Error("down")) },
    { name: "answers no refusal", check: async () => ({ kind: "hold" }) as never },
  ])("a check that $name lets the call run", ({ check }) =>
    Effect.scoped(
      Effect.gen(function* () {
        yield* registerCleanPauseCheck(check);
        assert.deepEqual(yield* hookAnswer("Bash"), {});
      }),
    ),
  );

  it.effect("its scope's close unregisters it, but leaves a newer registration", () =>
    Effect.gen(function* () {
      yield* Effect.scoped(registerCleanPauseCheck(async () => hold));
      assert.deepEqual(yield* hookAnswer("Bash"), {});
      yield* Effect.scoped(
        Effect.gen(function* () {
          const older = yield* Effect.forkScoped(
            Effect.scoped(
              Effect.andThen(
                registerCleanPauseCheck(async () => ({ kind: "run" })),
                Effect.never,
              ),
            ),
          );
          yield* Effect.yieldNow;
          yield* registerCleanPauseCheck(async () => hold);
          yield* Fiber.interrupt(older);
          const answer = (yield* hookAnswer("Bash")) as {
            hookSpecificOutput?: { permissionDecision?: string };
          };
          assert.strictEqual(answer.hookSpecificOutput?.permissionDecision, "deny");
        }),
      );
      assert.deepEqual(yield* hookAnswer("Bash"), {});
    }),
  );
});
