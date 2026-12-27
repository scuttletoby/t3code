import * as NodeServices from "@effect/platform-node/NodeServices";
import { CommandId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ServerCommand } from "@t3tools/contracts/orchestrationV2";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ThreadRoleSubject } from "@t3tools/contracts/rpc";
import { type ServerProvider } from "@t3tools/contracts/server";
import {
  ServerSettings,
  type ServerSettingsPatch,
  resolveMcpProfile,
} from "@t3tools/contracts/settings";
import { applyServerSettingsPatch } from "@t3tools/shared/serverSettings";
import { assert, describe, it } from "@effect/vitest";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";

import type * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import type { ServerSettingsService } from "../serverSettings.ts";
import {
  AssistantKeeperError,
  AssistantKeeperSave,
  type AssistantKeeperPorts,
  assistantCommandProblem,
  assistantModelSelection,
  assistantPointerSaveProblem,
  ensureAssistant,
} from "./assistantKeep.ts";
import { skipAutoSettleOfKeptAssistant } from "./assistantKeeper.ts";

const decodeSettings = Schema.decodeUnknownSync(ServerSettings);
const SCRATCH = ProjectId.make("project-scratch");
const MODEL = { instanceId: ProviderInstanceId.make("claudeAgent"), model: "claude-opus-5-5" };

const top = (
  extra: Partial<
    ThreadRoleSubject & { settledOverride?: "settled" | "active" | null; settledAt?: unknown }
  > = {},
): ThreadRoleSubject & { settledOverride?: "settled" | "active" | null; settledAt?: unknown } => ({
  projectId: SCRATCH,
  lineage: { relationshipToParent: null, parentThreadId: null } as never,
  archivedAt: null,
  deletedAt: null,
  settledOverride: null,
  settledAt: null,
  ...extra,
});

/** A server in memory: its settings, its threads, and every step the keeper took, in order. */
function fakeServer(input: {
  readonly settings?: unknown;
  readonly threads?: Record<string, ReturnType<typeof top>>;
  readonly model?: typeof MODEL | null;
  /** The pointer save fails, as a stop after the thread was made. */
  readonly pointerFails?: boolean;
  /** Another process makes this thread between the keeper's read and its create. */
  readonly racing?: string;
}) {
  const state = {
    settings: decodeSettings({ assistant: { enabled: true }, ...(input.settings as object) }),
    threads: new Map(Object.entries(input.threads ?? {})),
    steps: [] as Array<string>,
    modes: [] as Array<ServerSettings["defaultRuntimeMode"]>,
  };
  const ports: AssistantKeeperPorts = {
    settings: Effect.sync(() => state.settings),
    environmentId: "env-self",
    save: (patch: ServerSettingsPatch, keeper: boolean) =>
      Effect.gen(function* () {
        const next = applyServerSettingsPatch(state.settings, patch);
        const refused = yield* assistantPointerSaveProblem(state.settings, next).pipe(
          Effect.provideService(AssistantKeeperSave, keeper),
        );
        if (refused !== undefined) {
          return yield* new AssistantKeeperError({ step: "save", detail: refused });
        }
        if (patch.threadRoles !== undefined && input.pointerFails === true) {
          return yield* new AssistantKeeperError({ step: "save", detail: "stopped" });
        }
        state.steps.push(
          patch.threadRoles !== undefined
            ? "point"
            : Object.values(patch.mcpThreadProfiles ?? {}).includes(null as never)
              ? "unpick"
              : "pick",
        );
        state.settings = next;
      }),
    // As `getThreadRecords(threadId, [])` reads it: returns tombstoned threads with `deletedAt`,
    // and `null` only when no row exists for that id.
    thread: (threadId: ThreadId) =>
      Effect.sync(() => {
        if (threadId === input.racing && !state.threads.has(threadId)) return null;
        return state.threads.get(threadId) ?? null;
      }),
    scratchProject: Effect.sync(() => {
      state.steps.push("scratch");
      return SCRATCH;
    }),
    modelSelection: Effect.succeed(input.model === undefined ? MODEL : input.model),
    create: (threadId, _project, _model, runtimeMode) =>
      Effect.sync(() => {
        if (threadId === input.racing) state.threads.set(threadId, top());
        if (state.threads.has(threadId)) {
          state.steps.push(`used ${threadId}`);
          return "used" as const;
        }
        state.modes.push(runtimeMode);
        state.steps.push(`create ${threadId}`);
        state.threads.set(threadId, top());
        return "made" as const;
      }),
    unarchive: (threadId: ThreadId) =>
      Effect.sync(() => {
        state.steps.push(`unarchive ${threadId}`);
        const existing = state.threads.get(threadId) ?? top();
        state.threads.set(threadId, { ...existing, archivedAt: null });
      }),
    archive: (threadId: ThreadId) =>
      Effect.sync(() => {
        state.steps.push(`archive ${threadId}`);
        const existing = state.threads.get(threadId) ?? top();
        state.threads.set(threadId, { ...existing, archivedAt: "2026-12-18T00:00:00.000Z" });
      }),
    unsettle: (threadId: ThreadId) =>
      Effect.sync(() => {
        state.steps.push(`unsettle ${threadId}`);
        const existing = state.threads.get(threadId) ?? top();
        state.threads.set(threadId, { ...existing, settledOverride: "active", settledAt: null });
      }),
  };
  return { state, ports, run: ensureAssistant(ports).pipe(Effect.option) };
}

describe("assistant keeper", () => {
  it.effect("makes the thread in the safe order (pick, thread, role), once", () =>
    Effect.gen(function* () {
      const server = fakeServer({});
      const made = yield* server.run;
      assert.deepStrictEqual(made._tag === "Some" ? made.value : null, {
        _tag: "Made",
        threadId: ThreadId.make("t3-assistant"),
      });
      assert.deepStrictEqual(server.state.steps, [
        "pick",
        "scratch",
        "create t3-assistant",
        "point",
      ]);
      const { settings } = server.state;
      assert.strictEqual(settings.threadRoles.assistant, "t3-assistant");
      const resolved = resolveMcpProfile(settings, [
        { threadId: ThreadId.make("t3-assistant"), delegated: false },
      ]);
      assert.deepStrictEqual(resolved._tag === "Resolved" ? resolved.profile : null, {
        servers: [],
        t3Tools: ["read", "start", "message"],
      });
      // Run again (a settings push, the timer, a second trigger): nothing more.
      const again = yield* server.run;
      assert.strictEqual(again._tag === "Some" && again.value._tag, "Kept");
      assert.strictEqual(server.state.steps.length, 4);
      assert.deepStrictEqual(server.state.modes, ["approval-required"]);
      const upgraded = fakeServer({ settings: { defaultRuntimeMode: "full-access" } });
      yield* upgraded.run;
      assert.deepStrictEqual(upgraded.state.modes, ["full-access"]);
    }),
  );

  it.effect("each case keeps one assistant", () =>
    Effect.gen(function* () {
      const cases: ReadonlyArray<{
        readonly name: string;
        readonly server: ReturnType<typeof fakeServer>;
        readonly outcome: string;
        readonly steps: ReadonlyArray<string>;
      }> = [
        {
          name: "off: nothing",
          server: fakeServer({ settings: { assistant: { enabled: false } } }),
          outcome: "Off",
          steps: [],
        },
        {
          name: "a thread made by the old button keeps the role",
          server: fakeServer({
            settings: {
              threadRoles: { assistant: "old" },
              mcpThreadProfiles: { old: "assistant" },
            },
            threads: { old: top() },
          }),
          outcome: "Kept old",
          steps: [],
        },
        {
          name: "an archived assistant is unarchived, not replaced",
          server: fakeServer({
            settings: {
              threadRoles: { assistant: "old" },
              mcpThreadProfiles: { old: "assistant" },
            },
            threads: { old: top({ archivedAt: "2026-11-01T00:00:00.000Z" }) },
          }),
          outcome: "Unarchived old",
          steps: ["unarchive old"],
        },
        {
          name: "a settled assistant (settled while off, or on upgrade) is unsettled when switched on",
          server: fakeServer({
            settings: {
              threadRoles: { assistant: "old" },
              mcpThreadProfiles: { old: "assistant" },
            },
            threads: {
              old: top({ settledOverride: "settled", settledAt: "2026-11-01T00:00:00.000Z" }),
            },
          }),
          outcome: "Unsettled old",
          steps: ["unsettle old"],
        },
        {
          name: "a restored backup with the thread but an old pointer adopts it",
          server: fakeServer({
            settings: { threadRoles: { assistant: "gone" } },
            threads: { "t3-assistant": top() },
          }),
          outcome: "Adopted t3-assistant",
          steps: ["pick", "point"],
        },
        {
          name: "a restored backup with a deleted first id and live replacement adopts it even without Claude",
          server: fakeServer({
            settings: { threadRoles: { assistant: "gone" } },
            threads: {
              "t3-assistant": top({ deletedAt: "2026-11-01T00:00:00.000Z" }),
              "t3-assistant-2": top({
                settledOverride: "settled",
                settledAt: "2026-11-02T00:00:00.000Z",
              }),
            },
            model: null,
          }),
          outcome: "Unsettled t3-assistant-2",
          steps: ["pick", "unsettle t3-assistant-2", "point"],
        },
        {
          name: "an old settings file naming a missing thread makes one; a tombstoned id is skipped without a temporary pick",
          server: fakeServer({
            settings: { threadRoles: { assistant: "gone" } },
            threads: { "t3-assistant": top({ deletedAt: "2026-11-01T00:00:00.000Z" }) },
          }),
          outcome: "Made t3-assistant-2",
          steps: ["pick", "scratch", "create t3-assistant-2", "point"],
        },
        {
          name: "another process made it at the same moment: that one, no second",
          server: fakeServer({ racing: "t3-assistant" }),
          outcome: "Adopted t3-assistant",
          steps: ["pick", "scratch", "used t3-assistant", "point"],
        },
        {
          name: "no usable Claude: nothing saved or made",
          server: fakeServer({ model: null }),
          outcome: "NoModel",
          steps: [],
        },
      ];
      for (const entry of cases) {
        const outcome = yield* entry.server.run;
        const text =
          outcome._tag === "None"
            ? "failed"
            : [outcome.value._tag, "threadId" in outcome.value ? outcome.value.threadId : null]
                .filter((part) => part !== null)
                .join(" ");
        assert.strictEqual(text, entry.outcome, entry.name);
        assert.deepStrictEqual(entry.server.state.steps, entry.steps, entry.name);
      }
      // Skipping a deleted fixed id writes no pick for it, leaving only the new thread's pick.
      assert.deepStrictEqual(cases[6]!.server.state.settings.mcpThreadProfiles, {
        "t3-assistant-2": "assistant",
      });
      // A repeat run after unsettling sees the active thread and changes nothing.
      const unsettledAgain = yield* cases[3]!.server.run;
      assert.strictEqual(unsettledAgain._tag === "Some" && unsettledAgain.value._tag, "Kept");
      assert.deepStrictEqual(cases[3]!.server.state.steps, ["unsettle old"]);
    }),
  );

  it.effect("a stop after the thread was made is finished by the next run, not repeated", () =>
    Effect.gen(function* () {
      const stopped = fakeServer({ pointerFails: true });
      assert.strictEqual((yield* stopped.run)._tag, "None");
      // The next run (after a restart, say) on the same threads and settings adopts the thread.
      const next = fakeServer({
        settings: { mcpThreadProfiles: { "t3-assistant": "assistant" } },
        threads: Object.fromEntries(stopped.state.threads),
      });
      const outcome = yield* next.run;
      assert.strictEqual(outcome._tag === "Some" && outcome.value._tag, "Adopted");
      assert.deepStrictEqual(next.state.steps, ["point"]);
    }),
  );

  it.effect(
    "a device (home elsewhere) retires its assistant without deleting it, and can return",
    () =>
      Effect.gen(function* () {
        const kept = {
          threadRoles: { assistant: "t3-assistant" },
          mcpThreadProfiles: { "t3-assistant": "assistant" },
        };
        // Stops half-way: archived, but the pointer save fails.
        const stopped = fakeServer({
          settings: { assistant: { enabled: true, home: "env-server" }, ...kept },
          threads: { "t3-assistant": top() },
          pointerFails: true,
        });
        assert.strictEqual((yield* stopped.run)._tag, "None");
        assert.deepStrictEqual(stopped.state.steps, ["archive t3-assistant"]);
        // The next run only clears the pointer; the thread stays (archived), never deleted.
        const device = fakeServer({
          settings: { assistant: { enabled: true, home: "env-server" }, ...kept },
          threads: Object.fromEntries(stopped.state.threads),
        });
        const retired = yield* device.run;
        assert.strictEqual(retired._tag === "Some" && retired.value._tag, "Retired");
        assert.deepStrictEqual(device.state.steps, ["point"]);
        assert.strictEqual(device.state.settings.threadRoles.assistant, null);
        assert.isNotNull(device.state.threads.get("t3-assistant")?.archivedAt);
        // Runs again: nothing made, adopted or archived (an empty device, too).
        const again = yield* device.run;
        assert.strictEqual(again._tag === "Some" && again.value._tag, "Elsewhere");
        assert.deepStrictEqual(device.state.steps, ["point"]);
        // Named the home again: the same thread comes back, unarchived.
        device.state.settings = {
          ...device.state.settings,
          assistant: { enabled: true, home: "env-self" },
        };
        const back = yield* device.run;
        assert.strictEqual(back._tag === "Some" && back.value._tag, "Unarchived");
        assert.deepStrictEqual(device.state.steps, ["point", "unarchive t3-assistant", "point"]);
      }),
  );

  it.effect("while on, only the keeper moves or clears the pointer; off, a person may", () =>
    Effect.gen(function* () {
      const on = decodeSettings({ assistant: { enabled: true }, threadRoles: { assistant: "a" } });
      const off = decodeSettings({
        assistant: { enabled: false },
        threadRoles: { assistant: "a" },
      });
      const moved = (base: ServerSettings, assistant: string | null) =>
        applyServerSettingsPatch(base, {
          threadRoles: { assistant: assistant === null ? null : ThreadId.make(assistant) },
        } as ServerSettingsPatch);
      const problem = (current: ServerSettings, next: ServerSettings, keeper = false) =>
        assistantPointerSaveProblem(current, next).pipe(
          Effect.provideService(AssistantKeeperSave, keeper),
        );
      assert.include(String(yield* problem(on, moved(on, "b"))), "kept by T3");
      assert.include(String(yield* problem(on, moved(on, null))), "kept by T3");
      assert.isUndefined(yield* problem(on, moved(on, "b"), true));
      // Mid-run toggle race: if the person switched assistant off before the keeper saved, refuse.
      assert.include(String(yield* problem(off, moved(off, "b"), true)), "switched off");
      assert.isUndefined(yield* problem(off, moved(off, "b")));
      // Switching it off keeps the pointer; any other save leaves it alone.
      const switchedOff = applyServerSettingsPatch(on, { assistant: { enabled: false } });
      assert.isUndefined(yield* problem(on, switchedOff));
      assert.isUndefined(
        yield* problem(on, applyServerSettingsPatch(on, { calmSidebarEnabled: true } as never)),
      );
    }),
  );
});

describe("the kept assistant's thread", () => {
  it("refuses archive, delete, settle and rename of the assistant while it is on", () => {
    const on = decodeSettings({ assistant: { enabled: true }, threadRoles: { assistant: "a" } });
    const off = decodeSettings({ assistant: { enabled: false }, threadRoles: { assistant: "a" } });
    const command = (type: string, extra: object = {}, threadId = "a") =>
      ({ type, commandId: "c", threadId, ...extra }) as unknown as OrchestrationV2ServerCommand;
    const rows: ReadonlyArray<[OrchestrationV2ServerCommand, ServerSettings, string | null]> = [
      [command("thread.archive"), on, "archived"],
      [command("thread.delete"), on, "deleted"],
      [command("thread.settle"), on, "settled"],
      [command("thread.auto-settle"), on, "settled"],
      [command("thread.metadata.update", { title: "New" }), on, "renamed"],
      [command("thread.metadata.update", { regenerateTitle: true }), on, "renamed"],
      // Other changes, other threads, or the assistant off: as upstream.
      [command("thread.metadata.update", { branch: null }), on, null],
      [command("thread.unarchive"), on, null],
      [command("thread.pin"), on, null],
      [command("thread.archive", {}, "b"), on, null],
      [command("thread.auto-settle", {}, "b"), on, null],
      [command("thread.archive"), off, null],
      [command("thread.delete"), off, null],
      [command("thread.auto-settle"), off, null],
    ];
    for (const [cmd, settings, refused] of rows) {
      const problem = assistantCommandProblem(cmd, settings);
      if (refused === null) assert.isUndefined(problem, cmd.type);
      else assert.include(problem, `cannot be ${refused}`, cmd.type);
    }
  });

  it("runs on an on, available Claude instance (the default first) with Claude's default model", () => {
    const provider = (
      instanceId: string,
      driver: string,
      models: ReadonlyArray<{ slug: string; isDefault?: boolean }>,
      extra: Partial<ServerProvider> = {},
    ): ServerProvider =>
      ({
        instanceId: ProviderInstanceId.make(instanceId),
        driver: ProviderDriverKind.make(driver),
        enabled: true,
        installed: true,
        status: "ready",
        auth: { status: "authenticated" },
        availability: "available",
        models: models.map((model) => ({ ...model, name: model.slug, isCustom: false })),
        ...extra,
      }) as unknown as ServerProvider;
    const providers = [
      provider("codex", "codex", [{ slug: "gpt" }]),
      provider("claudeWork", "claudeAgent", [{ slug: "claude-x", isDefault: true }]),
      provider("claudeAgent", "claudeAgent", [{ slug: "claude-x" }, { slug: "claude-opus-5-6" }]),
    ];
    assert.deepStrictEqual(assistantModelSelection(providers), {
      instanceId: "claudeAgent",
      model: "claude-opus-5-6",
    } as never);
    assert.deepStrictEqual(assistantModelSelection(providers.slice(0, 2)), {
      instanceId: "claudeWork",
      model: "claude-x",
    } as never);
    // No usable Claude: falls back to Codex (which also applies servers: []).
    assert.deepStrictEqual(
      assistantModelSelection([provider("codex", "codex", [{ slug: "gpt" }])]),
      { instanceId: "codex", model: "gpt" } as never,
    );
    // A bundled catalog can be present at startup before setup, or after sign-out.
    const pending = provider("claudeAgent", "claudeAgent", [{ slug: "c" }], {
      installed: false,
      status: "warning",
      auth: { status: "unknown" },
    });
    const signedOut = provider("claudeWork", "claudeAgent", [{ slug: "c" }], {
      auth: { status: "unauthenticated" },
    });
    const empty = provider("claudeEmpty", "claudeAgent", []);
    const checking = provider("checking", "claudeAgent", [{ slug: "c" }], {
      status: "warning",
      auth: { status: "unknown" },
    });
    const warning = provider("warning", "claudeAgent", [{ slug: "c" }], { status: "warning" });
    assert.isNull(assistantModelSelection([pending, signedOut, empty, checking]));
    assert.strictEqual(assistantModelSelection([warning])?.instanceId, "warning");
    assert.deepStrictEqual(assistantModelSelection([pending, signedOut, empty, providers[0]!]), {
      instanceId: "codex",
      model: "gpt",
    } as never);
    // Providers that do not apply servers: [] (such as opencode) are not picked.
    assert.isNull(assistantModelSelection([provider("oc", "opencode", [{ slug: "m" }])]));
    const off = provider("claudeAgent", "claudeAgent", [{ slug: "c" }], { enabled: false });
    const gone = provider("claudeAgent", "claudeAgent", [{ slug: "c" }], {
      availability: "unavailable",
    } as Partial<ServerProvider>);
    assert.isNull(assistantModelSelection([off, gone]));
  });

  it.effect(
    "automatic settlement worker skips thread.auto-settle on the kept assistant, never other threads",
    () =>
      Effect.gen(function* () {
        const sent: Array<string> = [];
        let settings = decodeSettings({
          assistant: { enabled: true },
          threadRoles: { assistant: "t3-assistant" },
        });
        const upstream = {
          dispatch: (cmd: OrchestrationV2ServerCommand) =>
            Effect.sync(() => {
              sent.push(`${cmd.type}:${"threadId" in cmd ? cmd.threadId : ""}`);
              return { sequence: sent.length, storedEvents: [] };
            }),
        } as unknown as Orchestrator.OrchestratorV2["Service"];
        const settingsService = {
          getSettings: Effect.sync(() => settings),
        } as unknown as ServerSettingsService["Service"];
        const wrapped = skipAutoSettleOfKeptAssistant(upstream, settingsService);
        const autoSettle = (threadId: string) =>
          ({
            type: "thread.auto-settle",
            commandId: CommandId.make(`cmd:${threadId}`),
            threadId: ThreadId.make(threadId),
            snapshotAt: DateTime.makeUnsafe("2026-01-01T00:00:00.000Z"),
          }) as unknown as OrchestrationV2ServerCommand;
        // Kept assistant while on: skipped cleanly (nothing dispatched).
        assert.deepStrictEqual(yield* wrapped.dispatch(autoSettle("t3-assistant")), {
          sequence: 0,
          storedEvents: [],
        });
        assert.deepStrictEqual(sent, []);
        // Normal thread: dispatched as upstream.
        yield* wrapped.dispatch(autoSettle("thread-other"));
        // Assistant switched off: pointer preserved, auto-settle passes through again.
        settings = decodeSettings({
          assistant: { enabled: false },
          threadRoles: { assistant: "t3-assistant" },
        });
        yield* wrapped.dispatch(autoSettle("t3-assistant"));
        assert.deepStrictEqual(sent, [
          "thread.auto-settle:thread-other",
          "thread.auto-settle:t3-assistant",
        ]);
        // server.ts wires layerThreadSettlementWorker under ForkLayers.handoffThreadsSkipIdleCompaction.
        const path = yield* Path.Path;
        const fs = yield* FileSystem.FileSystem;
        const server = yield* fs.readFileString(
          yield* path.fromFileUrl(new URL("../server.ts", import.meta.url)),
        );
        const start = server.indexOf("const layerRuntimeCoreDependenciesBase = Layer.mergeAll(");
        const pipe = server.indexOf("\n).pipe(\n", start) + 1;
        assert.match(server.slice(start, pipe), /^\s*layerThreadSettlementWorker,$/m);
      }).pipe(Effect.provide(NodeServices.layer)),
  );
});
