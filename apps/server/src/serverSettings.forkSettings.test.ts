// Fork: the fork settings keep their behaviour when they move into forkSettings.ts (FS0). A file
// that sets every fork setting loads, takes one patch per patch rule and is written back exactly
// as it was before the move. The expected files were captured on the code before the move.

import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import {
  DEFAULT_MODEL_POLICY,
  type ManagedPolicyDocument,
  type ModelPolicy,
  modelPolicyStance,
  ProjectId,
  type ProviderInstanceId,
  resolveHandoffSettings,
  ServerSettingsError,
  ServerSettingsPatch,
} from "@t3tools/contracts";
import {
  clearProjectSettingsOverridesWithForkKeys,
  ForkSettingsWriteError,
} from "@t3tools/shared/forkSettingsPatch";
import { agentSlotsMode } from "@t3tools/shared/agentSlots";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Schema from "effect/Schema";

import * as ServerSecretStore from "./auth/ServerSecretStore.ts";
import * as ServerConfig from "./config.ts";
import * as ForkModelPolicyCheck from "./fork/modelPolicyCheck.ts";
import * as ForkModelPolicyFile from "./fork/modelPolicyFile.ts";
import * as ForkSettingsFileRead from "./fork/settingsFileRead.ts";
import * as SqlitePersistence from "./persistence/Sqlite.ts";
import * as ManagedPolicy from "./policy/ManagedPolicy.ts";
import * as PlaytestKit from "./playtest/PlaytestService.testkit.ts";
import * as ServerSettingsModule from "./serverSettings.ts";

const layerServerSettings = (policy?: ManagedPolicyDocument) =>
  ServerSettingsModule.layer.pipe(
    Layer.provide(ServerSecretStore.layer),
    Layer.provideMerge(ManagedPolicy.layerTest(policy)),
    Layer.provideMerge(Layer.fresh(SqlitePersistence.layerMemory)),
    Layer.provideMerge(
      Layer.fresh(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-fork-settings-test-" })),
    ),
  );

const PROJECT = "project-1";

/** A settings file that sets every fork setting away from its default, and one upstream key. */
const FULL_FILE = {
  enableAgentBrowserAccess: false,
  automaticUpdates: true,
  automaticUpdatesQuietCommand: "/usr/local/bin/quiet-check",
  usagePacing: {
    "claude-a": { reservePercent: 20, burnFirst: true, noLimits: false },
    "codex-b": { reservePercent: 5, burnFirst: false, noLimits: true },
  },
  usagePacingGate: "advise",
  usagePacingLowerEffort: { high: "medium", xhigh: "high" },
  waitFor: { enabled: true, maxPerThread: 7, prSweepSeconds: 60 },
  waitChecks: {
    "ci-green": { argv: ["/bin/true"], maxArgs: 1 },
    "build-done": { argv: ["/bin/true"], intervalSeconds: 60 },
    // Dropped on read (bad name), so the next save leaves it out.
    "Bad Name": { argv: ["/bin/true"] },
  },
  agentSlots: { enabled: true, maxPerMachine: 4, maxPerAccount: { "claude-a": 2, "codex-b": 1 } },
  headlessUsageRefreshInterval: 300_000,
  projectSettingsOverrides: {
    [PROJECT]: { waitChecks: { "lint-ok": { argv: ["/bin/true"] } } },
    "project-2": { waitChecks: {} },
  },
};

const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);

/** The model policy check's refusal of an allowed-looking agent pick under this policy. */
const refusalOf = (policy: ModelPolicy) => {
  const answer = ForkModelPolicyCheck.answerPick(policy, "delegate_task", {
    driver: "claudeAgent",
    model: "m",
    options: [{ id: "effort", value: "high" }],
  });
  return "refuse" in answer ? answer.refuse : "";
};

const readFile = Effect.gen(function* () {
  const config = yield* ServerConfig.ServerConfig;
  const fs = yield* FileSystem.FileSystem;
  return JSON.parse(yield* fs.readFileString(config.settingsPath)) as unknown;
});

const loadThenPatch = (start: unknown, json: unknown) =>
  Effect.gen(function* () {
    const patch = decodePatch(json);
    const config = yield* ServerConfig.ServerConfig;
    const fs = yield* FileSystem.FileSystem;
    yield* fs.writeFileString(config.settingsPath, JSON.stringify(start));
    const service = yield* ServerSettingsModule.ServerSettingsService;
    yield* service.getSettings;
    yield* service.updateSettings(patch);
    return yield* readFile;
  });

// Each case: the file on disk (FULL_FILE unless named), a patch as a client sends it, and the file
// the save leaves (captured before the move).
const ARG_PATTERN = "^[A-Za-z0-9._:/][A-Za-z0-9._:/@=+-]{0,199}$";
/** A check as the server saves it: with every default written out. */
const savedCheck = (argv: ReadonlyArray<string>, fields: Record<string, unknown> = {}) => ({
  argv,
  maxArgs: 0,
  argPattern: ARG_PATTERN,
  intervalSeconds: 30,
  timeoutSeconds: 20,
  description: "",
  ...fields,
});
const without = (file: Record<string, unknown>, ...keys: ReadonlyArray<string>) =>
  Object.fromEntries(Object.entries(file).filter(([key]) => !keys.includes(key)));

const UPGRADED = {
  assistant: { enabled: true },
  waitFor: { enabled: true },
  proactiveDelegation: true,
  continueThreadsAfterServerUpdate: true,
  defaultRuntimeMode: "full-access",
  activityProbe: true,
  reviewRules: { preset: "recommended" },
  handoff: { roles: "handoff", source: "agent" },
  autoResumeLimitedThreads: false,
  autoUpdateProviders: false,
  accountFailover: false,
  childPullRequestWatch: false,
  limitReportOnce: false,
  modelPolicy: { mode: "off", allow: [] },
  placement: { mode: "off" },
  stopFinishedChildren: { enabled: false },
};

/** FULL_FILE as saved sparsely with current defaults. */
const SAVED_FULL_FILE: Record<string, unknown> = {
  ...UPGRADED,
  automaticUpdatesQuietCommand: "/usr/local/bin/quiet-check",
  enableAgentBrowserAccess: false,
  usagePacing: {
    "claude-a": { reservePercent: 20, burnFirst: true, noLimits: false },
    "codex-b": { reservePercent: 5, burnFirst: false, noLimits: true },
  },
  usagePacingLowerEffort: { high: "medium", xhigh: "high" },
  waitFor: { enabled: true, maxPerThread: 7, prSweepSeconds: 60 },
  waitChecks: {
    "ci-green": savedCheck(["/bin/true"], { maxArgs: 1 }),
    "build-done": savedCheck(["/bin/true"], { intervalSeconds: 60 }),
  },
  agentSlots: {
    enabled: true,
    maxPerMachine: 4,
    maxPerAccount: { "claude-a": 2, "codex-b": 1 },
    minFreeMemoryMb: 0,
  },
  projectSettingsOverrides: {
    [PROJECT]: { waitChecks: { "lint-ok": savedCheck(["/bin/true"]) } },
    "project-2": { waitChecks: {} },
  },
  idleCompaction: "onReturn",
  providerDisplayNamesMigrated: true,
  headlessUsageRefreshInterval: 300_000,
};

const CASES: ReadonlyArray<{
  readonly name: string;
  readonly start?: unknown;
  readonly patch: unknown;
  readonly file: unknown;
}> = [
  // An older client that knows no fork setting sends only upstream keys.
  {
    name: "an upstream patch",
    patch: { enableAgentBrowserAccess: true },
    file: without(SAVED_FULL_FILE, "enableAgentBrowserAccess"),
  },
  { name: "an empty patch", patch: {}, file: SAVED_FULL_FILE },
  {
    name: "a patch on an empty file",
    start: {},
    patch: { waitFor: { enabled: false }, usagePacing: { "claude-a": { reservePercent: 10 } } },
    file: {
      ...without(UPGRADED, "waitFor"),
      automaticUpdates: false,
      usagePacing: { "claude-a": { reservePercent: 10, burnFirst: false, noLimits: false } },
      idleCompaction: "onReturn",
      providerDisplayNamesMigrated: true,
    },
  },
  {
    name: "a patch on a file with the old names",
    start: { autoUpdateServer: true, autoUpdateQuietCommand: "/usr/local/bin/quiet-check" },
    patch: { usagePacingGate: "enforce" },
    file: {
      ...UPGRADED,
      automaticUpdatesQuietCommand: "/usr/local/bin/quiet-check",
      usagePacingGate: "enforce",
      idleCompaction: "onReturn",
      providerDisplayNamesMigrated: true,
    },
  },
  {
    name: "replaced values",
    patch: {
      automaticUpdates: false,
      automaticUpdatesQuietCommand: "",
      usagePacingGate: "enforce",
      usagePacingLowerEffort: { high: "low" },
      waitChecks: { "only-one": { argv: ["/bin/false"] } },
      headlessUsageRefreshInterval: 0,
    },
    file: {
      ...without(SAVED_FULL_FILE, "automaticUpdatesQuietCommand"),
      automaticUpdates: false,
      usagePacingGate: "enforce",
      usagePacingLowerEffort: { high: "low" },
      waitChecks: { "only-one": savedCheck(["/bin/false"]) },
      headlessUsageRefreshInterval: 0,
    },
  },
  {
    name: "merged fields",
    patch: { waitFor: { maxPerThread: 9 }, agentSlots: { maxPerAccount: { "claude-a": 3 } } },
    file: {
      ...SAVED_FULL_FILE,
      waitFor: { enabled: true, maxPerThread: 9, prSweepSeconds: 60 },
      agentSlots: {
        enabled: true,
        maxPerMachine: 4,
        maxPerAccount: { "claude-a": 3 },
        minFreeMemoryMb: 0,
      },
    },
  },
  {
    name: "merged entries",
    patch: {
      usagePacing: {
        "claude-a": { burnFirst: false },
        "codex-b": null,
        "new-c": { reservePercent: 10 },
      },
    },
    file: {
      ...SAVED_FULL_FILE,
      usagePacing: {
        "claude-a": { reservePercent: 20, burnFirst: false, noLimits: false },
        "new-c": { reservePercent: 10, burnFirst: false, noLimits: false },
      },
    },
  },
  {
    name: "project overrides",
    patch: {
      projectSettingsOverrides: {
        [PROJECT]: { waitChecks: { "lint-ok": { argv: ["/bin/false"] } } },
        "project-2": null,
      },
    },
    file: {
      ...SAVED_FULL_FILE,
      projectSettingsOverrides: {
        [PROJECT]: { waitChecks: { "lint-ok": savedCheck(["/bin/false"]) } },
      },
    },
  },
];

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))("fork settings round trip", (it) => {
  it.effect.each(CASES)("writes the same file after $name", ({ start, patch, file }) =>
    Effect.gen(function* () {
      assert.deepStrictEqual(yield* loadThenPatch(start ?? FULL_FILE, patch), file);
    }).pipe(Effect.provide(layerServerSettings())),
  );
});

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))("fork MCP profile keys", (it) => {
  it.effect("keeps every other setting when an MCP key in the file holds a bad value", () =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      yield* fs.writeFileString(
        config.settingsPath,
        JSON.stringify({ ...FULL_FILE, mcpThreadProfiles: { t1: null }, mcpProfile: 5 }),
      );
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const settings = yield* service.getSettings;
      assert.strictEqual(settings.enableAgentBrowserAccess, false);
      assert.strictEqual(settings.usagePacingGate, "advise");
      assert.strictEqual(settings.agentSlots.maxPerMachine, 4);
      assert.deepStrictEqual(Object.keys(settings.waitChecks).toSorted(), [
        "build-done",
        "ci-green",
      ]);
      // The unset pick is dropped; the bad default reads as a name no profile can have, so the
      // resolver refuses it instead of widening it to "all".
      assert.deepStrictEqual(settings.mcpThreadProfiles, {});
      assert.strictEqual(settings.mcpProfile, "(unreadable number)");
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "refuses a save that names a profile that is not set up, with the fix as its cause",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        yield* fs.writeFileString(config.settingsPath, JSON.stringify(FULL_FILE));
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const error = yield* service
          .updateSettings(decodePatch({ mcpProfile: "lean" }))
          .pipe(Effect.flip);
        const reason =
          'mcpProfile names MCP profile "lean", which is not set up: add that profile first, or pick "all" or "t3-only".';
        // Upstream's error type, unchanged; the reason is its cause, a tagged error.
        assert.strictEqual(error.operation, "normalize");
        assert.instanceOf(error.cause, ForkSettingsWriteError);
        assert.strictEqual((error.cause as ForkSettingsWriteError)._tag, "ForkSettingsWriteError");
        assert.strictEqual((error.cause as Error).message, reason);
        // The reason reaches a client: the error as the RPC sends it and decodes it.
        const json = Schema.toCodecJson(ServerSettingsError);
        const received = yield* Schema.decodeEffect(json)(yield* Schema.encodeEffect(json)(error));
        assert.deepInclude(received.cause as object, {
          name: "ForkSettingsWriteError",
          message: reason,
        });
        // Nothing was written: the file still has no MCP keys.
        const file = (yield* readFile) as Record<string, unknown>;
        assert.isFalse("mcpProfile" in file);
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("refuses deleting a profile a thread still picks, and writes nothing", () =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      const start = {
        ...FULL_FILE,
        mcpProfiles: { lean: { servers: [], t3Tools: [] } },
        mcpThreadProfiles: { t1: "lean" },
      };
      yield* fs.writeFileString(config.settingsPath, JSON.stringify(start));
      const service = yield* ServerSettingsModule.ServerSettingsService;
      // A second client, or one with stale settings, deletes it without clearing the pick.
      const error = yield* service
        .updateSettings(decodePatch({ mcpProfiles: { lean: null } }))
        .pipe(Effect.flip);
      assert.instanceOf(error.cause, ForkSettingsWriteError);
      assert.strictEqual(
        (error.cause as Error).message,
        'MCP profile "lean" cannot be deleted: it is in use by the pick for thread t1. Change those first.',
      );
      const kept = (yield* readFile) as { mcpProfiles: Record<string, unknown> };
      assert.deepStrictEqual(Object.keys(kept.mcpProfiles), ["lean"]);
      // Cleared in the same save, it goes; the same save again changes nothing and is taken.
      const both = decodePatch({ mcpProfiles: { lean: null }, mcpThreadProfiles: { t1: null } });
      yield* service.updateSettings(both);
      yield* service.updateSettings(both);
      const file = (yield* readFile) as Record<string, unknown>;
      assert.isFalse("mcpProfiles" in file && Object.keys(file.mcpProfiles as object).length > 0);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("keeps a project's MCP profile when an older client saves the project without it", () =>
    Effect.gen(function* () {
      const start = {
        ...FULL_FILE,
        mcpProfiles: { lean: { servers: [], t3Tools: [] } },
        projectSettingsOverrides: {
          [PROJECT]: { mcpProfile: "lean", mcpSubagentProfile: "t3-only" },
        },
      };
      // A client that does not know the MCP keys sends the project's entry without them.
      const file = (yield* loadThenPatch(start, {
        projectSettingsOverrides: { [PROJECT]: { enableAgentBrowserAccess: true } },
      })) as { projectSettingsOverrides: Record<string, unknown> };
      assert.deepStrictEqual(file.projectSettingsOverrides[PROJECT], {
        enableAgentBrowserAccess: true,
        mcpProfile: "lean",
        mcpSubagentProfile: "t3-only",
      });
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("clears a project's MCP profile when the screen resets it with the fork's helper", () =>
    Effect.gen(function* () {
      const start = {
        ...FULL_FILE,
        mcpProfile: "t3-only",
        projectSettingsOverrides: { [PROJECT]: { mcpProfile: "all", defaultAutoPull: true } },
      };
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      yield* fs.writeFileString(config.settingsPath, JSON.stringify(start));
      const settings = yield* service.getSettings;
      // What the client sends for "reset to inherited" on the project's MCP profile.
      const entry = clearProjectSettingsOverridesWithForkKeys(settings, ProjectId.make(PROJECT), [
        "mcpProfile",
      ]);
      yield* service.updateSettings(
        decodePatch({ projectSettingsOverrides: { [PROJECT]: entry } }),
      );
      const file = (yield* readFile) as { projectSettingsOverrides: Record<string, unknown> };
      assert.deepStrictEqual(file.projectSettingsOverrides[PROJECT], { defaultAutoPull: true });
    }).pipe(Effect.provide(layerServerSettings())),
  );
});

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))("fork playtest settings", (it) => {
  /** A full path on this system, as a save needs. */
  const GAME =
    HostProcess.Platform.defaultValue() === "win32" ? "C:\\tools\\game.exe" : "/usr/local/bin/game";
  const ADAPTER = {
    enabled: true,
    claim: { argv: [GAME, "claim"] },
    renew: { argv: [GAME, "renew"] },
    push: [{ name: "deploy", argv: [GAME, "deploy"], timeoutSeconds: 300 }],
    release: { argv: [GAME, "release"] },
  };
  const savedStep = (argv: ReadonlyArray<string>, fields: Record<string, unknown> = {}) => ({
    argv,
    timeoutSeconds: 120,
    description: "",
    ...fields,
  });
  /** ADAPTER as the server saves it: steps whole, limits equal to their defaults left out. */
  const SAVED_ADAPTER = {
    enabled: true,
    claim: savedStep([GAME, "claim"]),
    renew: savedStep([GAME, "renew"]),
    push: [{ name: "deploy", ...savedStep([GAME, "deploy"], { timeoutSeconds: 300 }) }],
    release: savedStep([GAME, "release"]),
  };
  /** As read back: the limits the file leaves out (they are the defaults) filled in. */
  const READ_ADAPTER = { ...SAVED_ADAPTER, renewMinutes: 10, idleMinutes: 90, maxHours: 6 };

  it.effect("saves an adapter, and the same save again leaves the same file", () =>
    Effect.gen(function* () {
      const once = yield* loadThenPatch(FULL_FILE, { playtest: ADAPTER });
      assert.deepStrictEqual(once, { ...SAVED_FULL_FILE, playtest: SAVED_ADAPTER });
      const service = yield* ServerSettingsModule.ServerSettingsService;
      yield* service.updateSettings(decodePatch({ playtest: ADAPTER }));
      assert.deepStrictEqual(yield* readFile, once);
      assert.deepStrictEqual((yield* service.getSettings).playtest, READ_ADAPTER);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("writes nothing for playtest while it is off and the file never had it", () =>
    Effect.gen(function* () {
      const file = yield* loadThenPatch({}, { playtest: { enabled: false } });
      assert.isFalse("playtest" in (file as Record<string, unknown>));
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("replaces a saved adapter whole: a step left out of the save is gone", () =>
    Effect.gen(function* () {
      const file = yield* loadThenPatch(
        { ...FULL_FILE, playtest: ADAPTER },
        { playtest: { claim: ADAPTER.claim } },
      );
      const playtest = (file as { playtest?: Record<string, unknown> }).playtest;
      assert.deepStrictEqual(Object.keys(playtest ?? {}).toSorted(), ["claim"]);
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const settings = yield* service.getSettings;
      assert.isFalse(settings.playtest.enabled);
      assert.isUndefined(settings.playtest.renew);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("reads a bad file value as off, keeps the rest, and the next save drops it", () =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      // Turned on by hand without a release step, and a project with a relative program.
      const bad = { ...ADAPTER, release: undefined };
      yield* fs.writeFileString(
        config.settingsPath,
        JSON.stringify({
          ...FULL_FILE,
          playtest: bad,
          projectSettingsOverrides: {
            [PROJECT]: { playtest: { ...ADAPTER, claim: { argv: ["scripts/claim"] } } },
          },
        }),
      );
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const settings = yield* service.getSettings;
      assert.isFalse(settings.playtest.enabled);
      assert.isFalse(
        settings.projectSettingsOverrides[ProjectId.make(PROJECT)]?.playtest?.enabled ?? true,
      );
      assert.strictEqual(settings.enableAgentBrowserAccess, false);
      assert.strictEqual(settings.waitFor.maxPerThread, 7);
      yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: true }));
      const file = (yield* readFile) as Record<string, unknown>;
      assert.isFalse("playtest" in file);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("refuses a program that is not a full path on the server's OS", () =>
    Effect.gen(function* () {
      // Relative to the worktree there: `/…` is drive-relative on Windows, `C:\…` a file name elsewhere.
      for (const [platform, program] of [
        ["win32", "/opt/game"],
        ["linux", "C:\\game"],
      ] as const) {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        yield* fs.writeFileString(config.settingsPath, JSON.stringify(FULL_FILE));
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const error = yield* service
          .updateSettings(
            decodePatch({ playtest: { ...ADAPTER, claim: { argv: [program, "claim"] } } }),
          )
          .pipe(Effect.provideService(HostProcess.Platform, platform), Effect.flip);
        assert.instanceOf(error.cause, ForkSettingsWriteError, platform);
        assert.include((error.cause as Error).message, "not a full path on this server's OS");
      }
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "keeps a project off after every save: it never falls back to the server's adapter",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        // The server's adapter is on; the project's value is bad (a relative program), so it is off.
        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({
            ...FULL_FILE,
            playtest: ADAPTER,
            projectSettingsOverrides: {
              [PROJECT]: { playtest: { ...ADAPTER, claim: { argv: ["scripts/claim"] } } },
            },
          }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const projectPlaytest = Effect.gen(function* () {
          const file = (yield* readFile) as {
            projectSettingsOverrides: Record<string, { playtest?: { enabled: boolean } }>;
          };
          const read = (yield* service.getSettings).projectSettingsOverrides[
            ProjectId.make(PROJECT)
          ];
          return {
            file: file.projectSettingsOverrides[PROJECT]?.playtest?.enabled,
            read: read?.playtest?.enabled,
          };
        });
        // An unrelated save writes the project's value back as an explicit off.
        yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: true }));
        assert.deepStrictEqual(yield* projectPlaytest, { file: false, read: false });
        // A client that does not know `playtest` saves the project's entry without it.
        yield* service.updateSettings(
          decodePatch({ projectSettingsOverrides: { [PROJECT]: { defaultAutoPull: true } } }),
        );
        assert.deepStrictEqual(yield* projectPlaytest, { file: false, read: false });
        assert.isTrue((yield* service.getSettings).playtest.enabled);
      }).pipe(Effect.provide(layerServerSettings())),
  );
});

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))("fork handoff settings", (it) => {
  const ON = { mode: "handoff", threads: { "thread-1": "compact" }, sizeTokens: 120_000 };

  it.effect("saves a value, and the same save again leaves the same file", () =>
    Effect.gen(function* () {
      const once = yield* loadThenPatch(FULL_FILE, { handoff: ON });
      assert.deepStrictEqual((once as { handoff?: unknown }).handoff, ON);
      const service = yield* ServerSettingsModule.ServerSettingsService;
      yield* service.updateSettings(decodePatch({ handoff: ON }));
      assert.deepStrictEqual(yield* readFile, once);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("reads a hand-edited or newer value as off, keeps the rest, and a save drops it", () =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      yield* fs.writeFileString(
        config.settingsPath,
        JSON.stringify({
          ...FULL_FILE,
          handoff: { ...ON, fromANewerBuild: true },
          projectSettingsOverrides: { [PROJECT]: { handoff: { mode: "always" } } },
        }),
      );
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const settings = yield* service.getSettings;
      assert.strictEqual(settings.handoff.mode, "off");
      assert.strictEqual(
        settings.projectSettingsOverrides[ProjectId.make(PROJECT)]?.handoff?.mode,
        "off",
      );
      assert.strictEqual(settings.waitFor.maxPerThread, 7);
      yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: true }));
      // Keeping the empty block prevents the role default from coming back on reload.
      assert.deepStrictEqual(((yield* readFile) as Record<string, unknown>).handoff, {});
      assert.strictEqual((yield* service.getSettings).handoff.source, "none");
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("keeps a project's value when a client that does not know the key saves", () =>
    Effect.gen(function* () {
      const file = yield* loadThenPatch(
        { ...FULL_FILE, projectSettingsOverrides: { [PROJECT]: { handoff: ON } } },
        { projectSettingsOverrides: { [PROJECT]: { defaultAutoPull: true } } },
      );
      const project = (file as { projectSettingsOverrides: Record<string, unknown> })
        .projectSettingsOverrides[PROJECT];
      // Kept whole; a project's entry is written with its defaults filled in.
      assert.deepInclude((project as { handoff?: object }).handoff, ON);
      // `null` clears it: the project then uses the server's.
      const service = yield* ServerSettingsModule.ServerSettingsService;
      yield* service.updateSettings(
        decodePatch({
          projectSettingsOverrides: { [PROJECT]: { defaultAutoPull: true, handoff: null } },
        }),
      );
      const read = (yield* service.getSettings).projectSettingsOverrides[ProjectId.make(PROJECT)];
      assert.isUndefined(read?.handoff);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "preserves legacy sparse handoff and project overrides through load, unrelated save, and reload",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const reload = (raw: string) =>
          ServerSettingsModule.decodeSettingsFileText(raw, (persisted) => persisted);

        // 1. Legacy server handoff with mode: off, sizeTokens: 100000 -> roles omitted ("Same as above"), source none.
        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({
            handoff: { mode: "off", sizeTokens: 100_000 },
            projectSettingsOverrides: { [PROJECT]: { handoff: { mode: "compact" } } },
          }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const loaded = yield* service.getSettings;
        assert.strictEqual(loaded.handoff.mode, "off");
        assert.isUndefined(loaded.handoff.roles);
        assert.strictEqual(loaded.handoff.source, "none");
        assert.strictEqual(loaded.handoff.sizeTokens, 100_000);
        const loadedProject = loaded.projectSettingsOverrides[ProjectId.make(PROJECT)]?.handoff;
        assert.strictEqual(loadedProject?.mode, "compact");
        assert.isUndefined(loadedProject?.roles);
        assert.strictEqual(loadedProject?.source, "none");

        // Unrelated save must preserve all of those values across reload.
        yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: false }));
        const saved = yield* fs.readFileString(config.settingsPath);
        // A build from before this field reads a `handoff` that holds it as off.
        assert.notInclude(saved, "refuseMarginTokens");
        const reloadedExit = reload(saved);
        assert.isTrue(Exit.isSuccess(reloadedExit));
        if (Exit.isSuccess(reloadedExit)) {
          assert.strictEqual(reloadedExit.value.handoff.mode, "off");
          assert.isUndefined(reloadedExit.value.handoff.roles);
          assert.strictEqual(reloadedExit.value.handoff.source, "none");
          assert.strictEqual(reloadedExit.value.handoff.sizeTokens, 100_000);
          assert.strictEqual(
            resolveHandoffSettings(reloadedExit.value.handoff, undefined, "t-orch", "orchestrator")
              .mode,
            "off",
          );
          const reloadedProject =
            reloadedExit.value.projectSettingsOverrides[ProjectId.make(PROJECT)]?.handoff;
          assert.strictEqual(reloadedProject?.mode, "compact");
          assert.isUndefined(reloadedProject?.roles);
          assert.strictEqual(reloadedProject?.source, "none");
          assert.strictEqual(
            resolveHandoffSettings(
              reloadedExit.value.handoff,
              reloadedProject,
              "t-orch",
              "orchestrator",
            ).mode,
            "compact",
          );
        }
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "preserves legacy sparse mode:handoff (no source) and fresh handoff edits across reload",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const reload = (raw: string) =>
          ServerSettingsModule.decodeSettingsFileText(raw, (persisted) => persisted);

        // Legacy { handoff: { mode: "handoff" } } keeps source: "none" and omitted roles across unrelated save + reload.
        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({ handoff: { mode: "handoff" } }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        assert.strictEqual((yield* service.getSettings).handoff.source, "none");
        yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: false }));
        const legacyReloaded = reload(yield* fs.readFileString(config.settingsPath));
        assert.isTrue(Exit.isSuccess(legacyReloaded));
        if (Exit.isSuccess(legacyReloaded)) {
          assert.strictEqual(legacyReloaded.value.handoff.mode, "handoff");
          assert.isUndefined(legacyReloaded.value.handoff.roles);
          assert.strictEqual(legacyReloaded.value.handoff.source, "none");
          assert.strictEqual(
            resolveHandoffSettings(
              legacyReloaded.value.handoff,
              undefined,
              "t-orch",
              "orchestrator",
            ).mode,
            "handoff",
          );
        }

        // An explicit paid writer survives a size edit and reload.
        yield* service.updateSettings(
          decodePatch({
            handoff: { mode: "off", roles: "handoff", source: "agent", sizeTokens: 100_000 },
          }),
        );
        const freshReloaded = reload(yield* fs.readFileString(config.settingsPath));
        assert.isTrue(Exit.isSuccess(freshReloaded));
        if (Exit.isSuccess(freshReloaded)) {
          assert.strictEqual(freshReloaded.value.handoff.mode, "off");
          assert.strictEqual(freshReloaded.value.handoff.roles, "handoff");
          assert.strictEqual(freshReloaded.value.handoff.source, "agent");
          assert.strictEqual(freshReloaded.value.handoff.sizeTokens, 100_000);
        }
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "preserves legacy sparse agentSlots and fresh slot edits through load, unrelated save, and reload",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const reload = (raw: string) =>
          ServerSettingsModule.decodeSettingsFileText(raw, (persisted) => persisted);

        // Legacy fixed profile without memory floor stays implicit fixed with 0 MB floor across unrelated save + reload.
        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({ agentSlots: { enabled: true, maxPerMachine: 4 } }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const loaded = yield* service.getSettings;
        assert.isUndefined(loaded.agentSlots.mode);
        assert.strictEqual(agentSlotsMode(loaded.agentSlots), "fixed");
        assert.strictEqual(loaded.agentSlots.minFreeMemoryMb, 0);
        yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: false }));
        const reloadedFixed = reload(yield* fs.readFileString(config.settingsPath));
        assert.isTrue(Exit.isSuccess(reloadedFixed));
        if (Exit.isSuccess(reloadedFixed)) {
          assert.strictEqual(reloadedFixed.value.agentSlots.enabled, true);
          assert.isUndefined(reloadedFixed.value.agentSlots.mode);
          assert.strictEqual(agentSlotsMode(reloadedFixed.value.agentSlots), "fixed");
          assert.strictEqual(reloadedFixed.value.agentSlots.maxPerMachine, 4);
          assert.strictEqual(reloadedFixed.value.agentSlots.minFreeMemoryMb, 0);
        }

        // Turning off a fresh observe profile stays observe (off), never flips to legacy enforce on reload.
        yield* service.updateSettings(
          decodePatch({
            agentSlots: {
              enabled: false,
              mode: "observe",
              maxPerMachine: 10,
              minFreeMemoryMb: 1024,
            },
          }),
        );
        const reloadedOffObserve = reload(yield* fs.readFileString(config.settingsPath));
        assert.isTrue(Exit.isSuccess(reloadedOffObserve));
        if (Exit.isSuccess(reloadedOffObserve)) {
          assert.strictEqual(reloadedOffObserve.value.agentSlots.enabled, false);
          assert.strictEqual(reloadedOffObserve.value.agentSlots.mode, "observe");
          assert.strictEqual(reloadedOffObserve.value.agentSlots.maxPerMachine, 10);
          assert.strictEqual(reloadedOffObserve.value.agentSlots.minFreeMemoryMb, 1024);
        }
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "preserves legacy { agentSlots: { enabled: false } } implicit enforce across reload",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const reload = (raw: string) =>
          ServerSettingsModule.decodeSettingsFileText(raw, (persisted) => persisted);

        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({ agentSlots: { enabled: false } }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const loaded = yield* service.getSettings;
        assert.strictEqual(loaded.agentSlots.enabled, false);
        assert.isUndefined(loaded.agentSlots.mode);
        assert.strictEqual(agentSlotsMode(loaded.agentSlots), "enforce");
        assert.strictEqual(loaded.agentSlots.minFreeMemoryMb, 0);
        yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: false }));
        const reloaded = reload(yield* fs.readFileString(config.settingsPath));
        assert.isTrue(Exit.isSuccess(reloaded));
        if (Exit.isSuccess(reloaded)) {
          assert.strictEqual(reloaded.value.agentSlots.enabled, false);
          assert.isUndefined(reloaded.value.agentSlots.mode);
          assert.strictEqual(agentSlotsMode(reloaded.value.agentSlots), "enforce");
          assert.strictEqual(reloaded.value.agentSlots.maxPerMachine, 0);
          assert.strictEqual(reloaded.value.agentSlots.minFreeMemoryMb, 0);
        }
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "does not backfill built-in handoff defaults over a managed handoff default on an unrelated save",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const { settings: managed } = yield* ManagedPolicy.ManagedPolicy;

        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({ handoff: { mode: "off", sizeTokens: 100_000 } }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const loaded = yield* service.getSettings;
        assert.strictEqual(loaded.handoff.mode, "off");
        assert.strictEqual(loaded.handoff.roles, "off");
        assert.strictEqual(loaded.handoff.source, "none");
        assert.strictEqual(loaded.handoff.sizeTokens, 100_000);

        // Unrelated save must not write roles:"handoff" or source:"agent" into the file.
        yield* service.updateSettings(decodePatch({ defaultAutoPull: true }));
        const raw = yield* fs.readFileString(config.settingsPath);
        const written = JSON.parse(raw) as { handoff?: Record<string, unknown> };
        assert.notStrictEqual(written.handoff?.roles, "handoff");
        assert.notStrictEqual(written.handoff?.source, "agent");

        const reloaded = ServerSettingsModule.decodeSettingsFileText(raw, managed.withDefaults);
        assert.isTrue(Exit.isSuccess(reloaded));
        if (Exit.isSuccess(reloaded)) {
          assert.strictEqual(reloaded.value.handoff.mode, "off");
          assert.strictEqual(reloaded.value.handoff.roles, "off");
          assert.strictEqual(reloaded.value.handoff.source, "none");
          assert.strictEqual(reloaded.value.handoff.sizeTokens, 100_000);
        }
      }).pipe(
        Effect.provide(
          layerServerSettings({
            schemaVersion: 1,
            organization: "Test Org",
            settings: {
              handoff: {
                locked: false,
                value: {
                  mode: "off",
                  threads: {},
                  source: "none",
                  instructions: "",
                  sizeTokens: 150_000,
                  idleTokens: 75_000,
                  roles: "off",
                },
              },
            },
          }),
        ),
      ),
  );

  it.effect(
    "does not overwrite an inherited managed agentSlots.maxPerMachine default on an unrelated save",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const { settings: managed } = yield* ManagedPolicy.ManagedPolicy;

        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({ agentSlots: { enabled: true, mode: "fixed" } }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const loaded = yield* service.getSettings;
        assert.strictEqual(loaded.agentSlots.enabled, true);
        assert.strictEqual(loaded.agentSlots.mode, "fixed");
        assert.strictEqual(loaded.agentSlots.maxPerMachine, 4);
        assert.strictEqual(loaded.agentSlots.minFreeMemoryMb, 0);

        yield* service.updateSettings(decodePatch({ defaultAutoPull: true }));
        const raw = yield* fs.readFileString(config.settingsPath);
        const written = JSON.parse(raw) as { agentSlots?: Record<string, unknown> };
        assert.isUndefined(written.agentSlots?.maxPerMachine);

        const reloaded = ServerSettingsModule.decodeSettingsFileText(raw, managed.withDefaults);
        assert.isTrue(Exit.isSuccess(reloaded));
        if (Exit.isSuccess(reloaded)) {
          assert.strictEqual(reloaded.value.agentSlots.enabled, true);
          assert.strictEqual(reloaded.value.agentSlots.mode, "fixed");
          assert.strictEqual(reloaded.value.agentSlots.maxPerMachine, 4);
          assert.strictEqual(reloaded.value.agentSlots.minFreeMemoryMb, 0);
        }
      }).pipe(
        Effect.provide(
          layerServerSettings({
            schemaVersion: 1,
            organization: "Test Org",
            settings: {
              "agentSlots.maxPerMachine": { locked: false, value: 4 },
            },
          }),
        ),
      ),
  );

  it.effect(
    "preserves fresh agentSlots defaults under a managed maxPerMachine default on an unrelated save",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const { settings: managed } = yield* ManagedPolicy.ManagedPolicy;

        const service = yield* ServerSettingsModule.ServerSettingsService;
        const loaded = yield* service.getSettings;
        assert.strictEqual(loaded.agentSlots.enabled, true);
        assert.strictEqual(loaded.agentSlots.mode, "observe");
        assert.strictEqual(loaded.agentSlots.maxPerMachine, 4);
        assert.strictEqual(loaded.agentSlots.minFreeMemoryMb, 1024);

        yield* service.updateSettings(decodePatch({ defaultAutoPull: true }));
        const raw = yield* fs.readFileString(config.settingsPath);
        const written = JSON.parse(raw) as { agentSlots?: Record<string, unknown> };
        assert.isUndefined(written.agentSlots?.maxPerMachine);

        const reloaded = ServerSettingsModule.decodeSettingsFileText(raw, managed.withDefaults);
        assert.isTrue(Exit.isSuccess(reloaded));
        if (Exit.isSuccess(reloaded)) {
          assert.strictEqual(reloaded.value.agentSlots.enabled, true);
          assert.strictEqual(reloaded.value.agentSlots.mode, "observe");
          assert.strictEqual(reloaded.value.agentSlots.maxPerMachine, 4);
          assert.strictEqual(reloaded.value.agentSlots.minFreeMemoryMb, 1024);
        }

        // Explicitly stored user choice matching the managed default stays preserved with observe fields.
        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({
            agentSlots: {
              enabled: true,
              mode: "observe",
              maxPerMachine: 4,
              minFreeMemoryMb: 1024,
            },
          }),
        );
        yield* service.updateSettings(decodePatch({ defaultAutoPull: false }));
        const rawStored = yield* fs.readFileString(config.settingsPath);
        const reloadedStored = ServerSettingsModule.decodeSettingsFileText(
          rawStored,
          managed.withDefaults,
        );
        assert.isTrue(Exit.isSuccess(reloadedStored));
        if (Exit.isSuccess(reloadedStored)) {
          assert.strictEqual(reloadedStored.value.agentSlots.enabled, true);
          assert.strictEqual(reloadedStored.value.agentSlots.mode, "observe");
          assert.strictEqual(reloadedStored.value.agentSlots.maxPerMachine, 4);
          assert.strictEqual(reloadedStored.value.agentSlots.minFreeMemoryMb, 1024);
        }
      }).pipe(
        Effect.provide(
          layerServerSettings({
            schemaVersion: 1,
            organization: "Test Org",
            settings: {
              "agentSlots.maxPerMachine": { locked: false, value: 4 },
            },
          }),
        ),
      ),
  );

  it.effect(
    "keeps legacy omitted handoff.roles following ordinary mode ('Same as above') and persists choosing 'Same as above' on a fresh profile",
    () =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const reload = (raw: string) =>
          ServerSettingsModule.decodeSettingsFileText(raw, (persisted) => persisted);

        // Legacy profile without roles: roles stays undefined so changing mode also updates role threads.
        yield* fs.writeFileString(
          config.settingsPath,
          JSON.stringify({ handoff: { mode: "off", sizeTokens: 100_000 } }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const loaded = yield* service.getSettings;
        assert.isUndefined(loaded.handoff.roles);
        assert.strictEqual(
          resolveHandoffSettings(loaded.handoff, undefined, "t-orch", "orchestrator").mode,
          "off",
        );

        // Changing only ordinary mode keeps roles omitted ("Same as above"), so orchestrator follows it.
        const { roles: _omitted, ...withoutRoles } = loaded.handoff;
        const updated = yield* service.updateSettings(
          decodePatch({ handoff: { ...withoutRoles, mode: "handoff" } }),
        );
        assert.isUndefined(updated.handoff.roles);
        assert.strictEqual(
          resolveHandoffSettings(updated.handoff, undefined, "t-orch", "orchestrator").mode,
          "handoff",
        );

        // Explicitly choosing "Same as above" (omitted roles) with all other fresh defaults persists across reload.
        yield* service.updateSettings(
          decodePatch({
            handoff: {
              mode: "off",
              threads: {},
              source: "agent",
              instructions: "",
              sizeTokens: 150_000,
              idleTokens: 75_000,
            },
          }),
        );
        const reloaded = reload(yield* fs.readFileString(config.settingsPath));
        assert.isTrue(Exit.isSuccess(reloaded));
        if (Exit.isSuccess(reloaded)) {
          assert.isUndefined(reloaded.value.handoff.roles);
          assert.strictEqual(reloaded.value.handoff.source, "agent");
        }
      }).pipe(Effect.provide(layerServerSettings())),
  );
});

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))("fork review rules", (it) => {
  const ON = { preset: "recommended" };
  const CUSTOM = {
    preset: "recommended",
    runner: { driver: "codex", model: "gpt-review", effort: "medium" },
    minors: "issue",
  };

  it.effect(
    "records the previous review preset for an old file without rules or with empty rules",
    () =>
      Effect.gen(function* () {
        for (const start of [{}, { reviewRules: {} }]) {
          const file = yield* loadThenPatch(start, { enableAgentBrowserAccess: false });
          assert.deepStrictEqual((file as Record<string, unknown>).reviewRules, ON);
          const service = yield* ServerSettingsModule.ServerSettingsService;
          assert.deepStrictEqual((yield* service.getSettings).reviewRules, {
            preset: "recommended",
          });
        }
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("saves a value whole, and the same save again leaves the same file", () =>
    Effect.gen(function* () {
      const OFF = { preset: "off" as const };
      const once = yield* loadThenPatch(
        { ...FULL_FILE, reviewRules: CUSTOM },
        { reviewRules: OFF },
      );
      assert.isFalse("reviewRules" in (once as Record<string, unknown>));
      const service = yield* ServerSettingsModule.ServerSettingsService;
      yield* service.updateSettings(decodePatch({ reviewRules: OFF }));
      assert.deepStrictEqual(yield* readFile, once);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("keeps a bad hand edit as written through saves of other keys, read as off", () =>
    Effect.gen(function* () {
      const bad = { preset: "strict", runner: { driver: "claudeAgent" } };
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      yield* fs.writeFileString(
        config.settingsPath,
        JSON.stringify({
          ...FULL_FILE,
          reviewRules: bad,
          projectSettingsOverrides: { [PROJECT]: { reviewRules: bad, defaultAutoPull: false } },
        }),
      );
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const settings = yield* service.getSettings;
      assert.strictEqual(settings.reviewRules.preset, "off");
      assert.strictEqual(settings.waitFor.maxPerThread, 7);
      // Saved twice: the second save starts from what the first one wrote. The project's entry is
      // resent whole, as a client does when it saves the project's other settings.
      for (const enableAgentBrowserAccess of [true, false]) {
        const entry = (yield* service.getSettings).projectSettingsOverrides[
          ProjectId.make(PROJECT)
        ];
        yield* service.updateSettings(
          decodePatch({
            enableAgentBrowserAccess,
            projectSettingsOverrides: { [PROJECT]: { ...entry, defaultAutoPull: true } },
          }),
        );
        const file = (yield* readFile) as {
          reviewRules?: unknown;
          projectSettingsOverrides: Record<string, { reviewRules?: unknown }>;
        };
        assert.deepStrictEqual(file.reviewRules, bad);
        assert.deepStrictEqual(file.projectSettingsOverrides[PROJECT]?.reviewRules, bad);
        const read = yield* service.getSettings;
        assert.strictEqual(read.reviewRules.preset, "off");
        assert.strictEqual(
          read.projectSettingsOverrides[ProjectId.make(PROJECT)]?.reviewRules?.preset,
          "off",
        );
      }
      // The person's own save of the key replaces the unreadable value.
      yield* service.updateSettings(decodePatch({ reviewRules: ON }));
      assert.deepStrictEqual(((yield* readFile) as Record<string, unknown>).reviewRules, ON);
      assert.deepStrictEqual((yield* service.getSettings).reviewRules, ON);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("keeps a project's value when a client that does not know the key saves", () =>
    Effect.gen(function* () {
      const file = yield* loadThenPatch(
        {
          ...FULL_FILE,
          projectSettingsOverrides: { [PROJECT]: { reviewRules: { preset: "off" } } },
        },
        { projectSettingsOverrides: { [PROJECT]: { defaultAutoPull: true } } },
      );
      const project = (file as { projectSettingsOverrides: Record<string, unknown> })
        .projectSettingsOverrides[PROJECT];
      assert.deepStrictEqual(project, { defaultAutoPull: true, reviewRules: { preset: "off" } });
      // `null` clears it: the project then uses the server's.
      const service = yield* ServerSettingsModule.ServerSettingsService;
      yield* service.updateSettings(
        decodePatch({
          projectSettingsOverrides: { [PROJECT]: { defaultAutoPull: true, reviewRules: null } },
        }),
      );
      const read = (yield* service.getSettings).projectSettingsOverrides[ProjectId.make(PROJECT)];
      assert.isUndefined(read?.reviewRules);
    }).pipe(Effect.provide(layerServerSettings())),
  );
});

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))("fork model policy", (it) => {
  const ROW = { driver: "claudeAgent", model: "m", efforts: ["low", "high"] };

  it.effect.each([
    { name: "a bad mode", bad: { mode: "Enforce", allow: [ROW] } },
    { name: "a misspelt row key", bad: { mode: "advise", allow: [{ ...ROW, effort: ["low"] }] } },
  ])("keeps $name as written when another key is saved, read as nothing allowed", ({ bad }) =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      yield* fs.writeFileString(
        config.settingsPath,
        JSON.stringify({ ...FULL_FILE, modelPolicy: bad }),
      );
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const settings = yield* service.getSettings;
      assert.strictEqual(settings.modelPolicy.mode, "enforce");
      assert.deepStrictEqual(settings.modelPolicy.allow, []);
      // Saved twice: the second save starts from what the first one wrote.
      for (const enableAgentBrowserAccess of [true, false]) {
        yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess }));
        const file = (yield* readFile) as Record<string, unknown>;
        assert.deepStrictEqual(file.modelPolicy, bad);
        assert.deepStrictEqual((yield* service.getSettings).modelPolicy.allow, []);
      }
      // The person's own save of the key replaces it.
      const good = { mode: "advise", allow: [ROW] };
      yield* service.updateSettings(decodePatch({ modelPolicy: good }));
      assert.deepStrictEqual(((yield* readFile) as Record<string, unknown>).modelPolicy, good);
      assert.deepStrictEqual((yield* service.getSettings).modelPolicy as unknown, good);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("a saved list identical to the examples stays custom until reset", () =>
    Effect.gen(function* () {
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const custom = { mode: "advise", allow: DEFAULT_MODEL_POLICY.allow };
      yield* service.getSettings;
      yield* service.updateSettings(decodePatch({ modelPolicy: custom }));
      assert.deepStrictEqual(((yield* readFile) as Record<string, unknown>).modelPolicy, custom);
      assert.deepStrictEqual((yield* service.getSettings).modelPolicy, custom);
      yield* service.updateSettings(decodePatch({ modelPolicy: DEFAULT_MODEL_POLICY }));
      assert.isFalse("modelPolicy" in ((yield* readFile) as Record<string, unknown>));
      assert.deepStrictEqual((yield* service.getSettings).modelPolicy, DEFAULT_MODEL_POLICY);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("writes nothing for modelPolicy on a fresh install when it stays at its default", () =>
    Effect.gen(function* () {
      const service = yield* ServerSettingsModule.ServerSettingsService;
      yield* service.getSettings;
      yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: false }));
      const file = yield* readFile;
      assert.isFalse("modelPolicy" in (file as Record<string, unknown>));
    }).pipe(Effect.provide(layerServerSettings())),
  );
  /** The policy a load gives for this file text, read twice (runs again: the same answer). */
  const loadPolicy = (text: string | undefined) =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      if (text !== undefined) yield* fs.writeFileString(config.settingsPath, text);
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const first = (yield* service.getSettings).modelPolicy;
      assert.deepStrictEqual((yield* service.getSettings).modelPolicy, first);
      return first;
    });

  it.effect.each([
    { name: "broken JSON", text: `{ "modelPolicy": { "mode": "off", "allow": [] }, ` },
    { name: "an empty file", text: "" },
    { name: "a file that is no object", text: `["advise"]` },
  ])("$name: the policy cannot be read, so it fails closed (never off)", ({ text }) =>
    Effect.gen(function* () {
      const policy = yield* loadPolicy(text);
      assert.deepStrictEqual(policy, {
        mode: "enforce",
        allow: [],
        unreadable: ForkModelPolicyFile.SETTINGS_FILE_UNPARSEABLE,
      });
      assert.strictEqual(modelPolicyStance(policy).mode, "enforce");
      assert.include(
        refusalOf(policy),
        "a settings file that does not parse), so every agent pick is refused",
      );
      // Nothing is written back: the save is refused while the file does not load.
      const service = yield* ServerSettingsModule.ServerSettingsService;
      yield* service
        .updateSettings(decodePatch({ enableAgentBrowserAccess: true }))
        .pipe(Effect.flip);
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      assert.strictEqual(yield* fs.readFileString(config.settingsPath), text);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("a file that parses but fails elsewhere keeps its own policy", () =>
    Effect.gen(function* () {
      const policy = { mode: "advise", allow: [ROW] };
      const bad = { enableAgentBrowserAccess: "yes" };
      assert.deepStrictEqual(
        (yield* loadPolicy(JSON.stringify({ ...bad, modelPolicy: policy }))) as unknown,
        policy,
      );
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("a file that fails elsewhere with a bad policy reads it as a bad value reads", () =>
    Effect.gen(function* () {
      const raw = { mode: "Enforce", allow: [ROW] };
      const policy = yield* loadPolicy(
        JSON.stringify({ enableAgentBrowserAccess: "yes", modelPolicy: raw }),
      );
      assert.deepStrictEqual(policy, { mode: "enforce", allow: [], unreadable: raw });
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("a failing file without a policy keeps advice off", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual(
        yield* loadPolicy(JSON.stringify({ enableAgentBrowserAccess: "yes" })),
        { mode: "off", allow: [] },
      );
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("a fresh install starts with model advice", () =>
    Effect.gen(function* () {
      assert.deepStrictEqual(yield* loadPolicy(undefined), DEFAULT_MODEL_POLICY);
    }).pipe(Effect.provide(layerServerSettings())),
  );
});

describe.skipIf(HostProcess.Platform.defaultValue() === "win32")(
  "fork playtest with a project's hand-written null",
  () => {
    it.live("uses the server's adapter for that project: a session starts and ends", () =>
      PlaytestKit.live(
        Effect.gen(function* () {
          const fx = yield* PlaytestKit.fixture;
          const dir = yield* fx.adapterDir("a");
          const config = yield* ServerConfig.ServerConfig;
          const fs = yield* FileSystem.FileSystem;
          // An old file: the project's playtest hand-written as `null` (once read as off).
          yield* fs.writeFileString(
            config.settingsPath,
            JSON.stringify({
              playtest: PlaytestKit.adapter(fx, dir),
              projectSettingsOverrides: {
                [PlaytestKit.PROJECT]: { playtest: null, defaultAutoPull: false },
              },
            }),
          );
          const settings = yield* ServerSettingsModule.ServerSettingsService;
          const loaded = yield* settings.getSettings;
          const resolved = resolveProjectSettings(loaded, PlaytestKit.PROJECT);
          assert.strictEqual(resolved.sources.playtest, "environment");
          assert.deepStrictEqual(resolved.settings.playtest, loaded.playtest);

          const service = yield* PlaytestKit.makeService(fx, settings);
          const started = yield* service.start({ threadId: PlaytestKit.THREAD, target: "dev-1" });
          assert.strictEqual(started.outcome, "started");
          const ended = yield* service.end({ threadId: PlaytestKit.THREAD, reason: "agent" });
          assert.strictEqual(ended.outcome, "ended");
          assert.deepStrictEqual(
            (yield* PlaytestKit.ran(dir)).filter((line) => !line.startsWith("finished")),
            ["claim:0", "release:0"],
          );

          // A save of another key writes the entry without the `null`; still the server's.
          yield* settings.updateSettings(decodePatch({ enableAgentBrowserAccess: false }));
          const file = (yield* readFile) as { projectSettingsOverrides: Record<string, unknown> };
          assert.deepStrictEqual(file.projectSettingsOverrides[PlaytestKit.PROJECT], {
            defaultAutoPull: false,
          });
          const after = resolveProjectSettings(yield* settings.getSettings, PlaytestKit.PROJECT);
          assert.strictEqual(after.sources.playtest, "environment");
        }).pipe(Effect.provide(layerServerSettings().pipe(Layer.provide(NodeCrypto.layer)))),
      ),
    );
  },
);

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))(
  "usagePacing: a hand-edited entry (#975)",
  (it) => {
    /**
     * Loads `file` under the server's logger and saves another key twice. Returns what the load
     * logged (`warnings`), what the first save wrote, and what the second save logged: a save reads
     * the file again first, so it warns until a save has written the entry clean.
     */
    const loadThenSaveOther = (file: unknown) => {
      const warnings: Array<string> = [];
      const serverLogger = Logger.layer(
        [
          Logger.make(({ logLevel, message }) => {
            if (logLevel === "Warn") warnings.push(JSON.stringify(message));
          }),
        ],
        { mergeWithExisting: false },
      );
      return Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        yield* fs.writeFileString(config.settingsPath, JSON.stringify(file));
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const loaded = yield* service.getSettings;
        const atLoad = [...warnings];
        yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: false }));
        const written = (yield* readFile) as { usagePacing?: Record<string, unknown> };
        const beforeSecondSave = warnings.length;
        yield* service.updateSettings(decodePatch({ enableAgentBrowserAccess: true }));
        return { loaded, written, warnings: atLoad, secondSave: warnings.slice(beforeSecondSave) };
      }).pipe(Effect.provide(layerServerSettings().pipe(Layer.provideMerge(serverLogger))));
    };

    it.effect(
      "warns on a misspelled key and on unknown window names, and the next save writes the cleaned entry",
      () =>
        Effect.gen(function* () {
          const { loaded, written, warnings, secondSave } = yield* loadThenSaveOther({
            usagePacing: {
              "claude-a": {
                burnFirst: true,
                // Misspelled: dropped, so every window burns first, as before the list existed.
                burnFirstWindow: ["weekly"],
              },
              "codex-b": { burnFirst: true, burnFirstWindows: ["weekly", "weekley"] },
            },
          });
          assert.isUndefined(
            loaded.usagePacing["claude-a" as ProviderInstanceId]?.burnFirstWindows,
          );
          const misspelled = warnings.filter((text) => text.includes('burnFirstWindow"'));
          assert.lengthOf(misspelled, 1, warnings.join("\n"));
          assert.include(misspelled[0], "claude-a");
          assert.include(misspelled[0], "burnFirstWindows");
          assert.include(misspelled[0], "next settings save");
          const names = warnings.filter((text) => text.includes("weekley"));
          assert.lengthOf(names, 1, warnings.join("\n"));
          assert.include(names[0], "next settings save");
          // The save writes what was read: the unknown key and name are gone from the file.
          assert.deepStrictEqual(written.usagePacing, {
            "claude-a": { reservePercent: 0, burnFirst: true, noLimits: false },
            "codex-b": {
              reservePercent: 0,
              burnFirst: true,
              burnFirstWindows: ["weekly"],
              noLimits: false,
            },
          });
          // Runs again: the file is clean now, so the next read warns nothing.
          assert.deepStrictEqual(secondSave, []);
        }),
    );

    it.effect("an unreadable list saves back as empty; a clean entry warns nothing", () =>
      Effect.gen(function* () {
        const unreadable = yield* loadThenSaveOther({
          usagePacing: { "claude-a": { burnFirst: true, burnFirstWindows: "weekly" } },
        });
        assert.lengthOf(
          unreadable.warnings.filter((text) => text.includes("burnFirstWindows")),
          1,
        );
        assert.deepStrictEqual(unreadable.secondSave, []);
        assert.deepStrictEqual(unreadable.written.usagePacing, {
          "claude-a": { reservePercent: 0, burnFirst: true, burnFirstWindows: [], noLimits: false },
        });
        const clean = yield* loadThenSaveOther({
          usagePacing: { "claude-a": { burnFirst: true, burnFirstWindows: ["weekly"] } },
        });
        assert.deepStrictEqual(
          clean.warnings.filter((text) => text.includes("usagePacing")),
          [],
        );
      }),
    );
  },
);

describe("the load's decode, moved to fork/settingsFileRead.ts (#975)", () => {
  const usagePacingEntry = { reservePercent: 0, burnFirst: true, noLimits: false };
  const FILES: ReadonlyArray<string> = [
    "",
    "{}",
    "{ not json",
    // As main saves usagePacing (no list), as this change saves it (a list), and hand-edited.
    JSON.stringify({ usagePacing: { "claude-a": usagePacingEntry } }),
    JSON.stringify({
      usagePacing: { "claude-a": { ...usagePacingEntry, burnFirstWindows: ["weekly"] } },
    }),
    JSON.stringify({ usagePacing: { "claude-a": { burnFirst: true, burnFirstWindow: ["x"] } } }),
    JSON.stringify({
      usagePacing: { "claude-a": { burnFirst: true, burnFirstWindows: "weekly" } },
    }),
    JSON.stringify({ autoUpdateServer: false, headlessUsageRefreshInterval: -1 }),
    JSON.stringify({ defaultRuntimeMode: 5 }),
  ];
  const withDefaults = (persisted: unknown) => persisted;

  /** Runs `effect` under a logger that keeps each warning's text. */
  const capturingWarnings = <A>(effect: Effect.Effect<A>) => {
    const warnings: Array<string> = [];
    const logger = Logger.layer(
      [
        Logger.make(({ logLevel, message }) => {
          if (logLevel === "Warn") warnings.push(JSON.stringify(message));
        }),
      ],
      { mergeWithExisting: false },
    );
    return effect.pipe(
      Effect.map((value) => ({ value, warnings })),
      Effect.provide(logger),
    );
  };

  it.effect("reads each file as main's synchronous decode does", () =>
    Effect.gen(function* () {
      for (const raw of FILES) {
        const main = ServerSettingsModule.decodeSettingsFileText(raw, withDefaults);
        const { value: logged } = yield* capturingWarnings(
          ForkSettingsFileRead.decodeSettingsFile(
            raw,
            withDefaults,
            ServerSettingsModule.decodePersistedSettings,
          ),
        );
        const silent = ForkSettingsFileRead.decodeSettingsFileSilently(
          raw,
          withDefaults,
          ServerSettingsModule.decodePersistedSettings,
        );
        for (const moved of [logged, silent]) {
          assert.strictEqual(moved._tag, main._tag, raw);
          if (Exit.isSuccess(main) && Exit.isSuccess(moved)) {
            assert.deepStrictEqual(moved.value, main.value, raw);
          }
        }
      }
    }),
  );

  it.effect(
    "logs an interval and a lenient field to the caller's logger; the silent read logs nothing",
    () =>
      Effect.gen(function* () {
        const raw = JSON.stringify({
          headlessUsageRefreshInterval: -1,
          usagePacing: { "claude-a": { burnFirst: true, burnFirstWindow: ["weekly"] } },
        });
        const { warnings } = yield* capturingWarnings(
          ForkSettingsFileRead.decodeSettingsFile(
            raw,
            withDefaults,
            ServerSettingsModule.decodePersistedSettings,
          ),
        );
        assert.lengthOf(
          warnings.filter((text) => text.includes("headlessUsageRefreshInterval")),
          1,
        );
        assert.lengthOf(
          warnings.filter((text) => text.includes('burnFirstWindow"')),
          1,
        );
        const printed: Array<unknown> = [];
        const { log, error } = console;
        console.log = (...args: Array<unknown>) => void printed.push(args);
        console.error = (...args: Array<unknown>) => void printed.push(args);
        try {
          ForkSettingsFileRead.decodeSettingsFileSilently(
            raw,
            withDefaults,
            ServerSettingsModule.decodePersistedSettings,
          );
        } finally {
          console.log = log;
          console.error = error;
        }
        assert.deepStrictEqual(printed, []);
      }),
  );
});
