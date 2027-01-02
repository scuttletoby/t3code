// oxlint-disable effecttsgo/node-builtin-import -- A path join in a test.
import * as NodePath from "node:path";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import {
  DEFAULT_SERVER_SETTINGS,
  MODEL_POLICY_FAIL_CLOSED,
  ProjectId,
  ThreadId,
} from "@t3tools/contracts";
import {
  FORK_SETTING_DEFAULTS,
  forkSettingAsSaved,
  pinnedPart,
} from "@t3tools/contracts/forkDefaults";
import { assert, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as SqlClient from "effect/sql/SqlClient";
import * as TestClock from "effect/testing/TestClock";

import {
  t3CodeOrchestrationInstructions,
  withHandsOnGuidance,
} from "@t3tools/provider-core/server/orchestrationInstructions";
import { buildCodexAdditionalContext } from "./provider/CodexDeveloperInstructions.ts";
import { handsOnForThread } from "./fork/roleQuestion.ts";
import * as ServerSecretStore from "./auth/ServerSecretStore.ts";
import * as ServerConfig from "./config.ts";
import {
  defaultsMarker,
  friendDefaultsMarker,
  handsOnMarker,
  skipWelcomeThread,
  supervisedMarker,
} from "./fork/installDefaults.ts";
import { piLimitRecord } from "./fork/piLimitRecord.ts";
import {
  SETTINGS_FILE_UNPARSEABLE,
  SETTINGS_FILE_UNPARSEABLE_WARNING,
} from "./fork/modelPolicyFile.ts";
import * as SqlitePersistence from "./persistence/Sqlite.ts";
import * as ManagedPolicy from "./policy/ManagedPolicy.ts";
import * as ServerSettingsModule from "./serverSettings.ts";

const layerServerSettings = () =>
  ServerSettingsModule.layer.pipe(
    Layer.provide(ServerSecretStore.layer),
    Layer.provide(ManagedPolicy.layerTest()),
    Layer.provideMerge(Layer.fresh(SqlitePersistence.layerMemory)),
    Layer.provideMerge(
      Layer.fresh(ServerConfig.layerTest(process.cwd(), { prefix: "t3code-fork-defaults-test-" })),
    ),
  );

const SERVER_ROWS = FORK_SETTING_DEFAULTS.filter((row) => row.scope === "server");

/** Each server fork setting as loaded, in the file's form, cut to the part its row pins. */
const loadedForkSettings = (contents: string | undefined) =>
  Effect.gen(function* () {
    const config = yield* ServerConfig.ServerConfig;
    const fs = yield* FileSystem.FileSystem;
    if (contents !== undefined) yield* fs.writeFileString(config.settingsPath, contents);
    const settings = yield* (yield* ServerSettingsModule.ServerSettingsService).getSettings;
    const values = settings as unknown as Readonly<Record<string, unknown>>;
    return Object.fromEntries(
      SERVER_ROWS.map((row) => [
        row.key,
        pinnedPart(row, forkSettingAsSaved(row, values[row.key])),
      ]),
    );
  });

const PINNED = Object.fromEntries(SERVER_ROWS.map((row) => [row.key, row.default]));

const LEGACY = {
  ...PINNED,
  automaticUpdates: false,
  accountFailover: false,
  modelPolicy: { mode: "off" },
  placement: { mode: "off" },
  stopFinishedChildren: { enabled: false },
  childPullRequestWatch: false,
  limitReportOnce: false,
  assistant: { enabled: true },
  waitFor: { enabled: true },
  proactiveDelegation: true,
  activityProbe: true,
  reviewRules: { preset: "recommended" },
  handoff: { mode: "off", roles: "handoff", source: "agent" },
};

/** As PINNED, but automaticUpdates stays off and modelPolicy fails closed on an unparseable file. */
const INACTIVE = {
  ...PINNED,
  proactiveDelegation: false,
  waitFor: { enabled: false },
  handoff: { mode: "off", roles: undefined, source: "none" },
  modelPolicy: { mode: "off" },
  automaticUpdates: false,
  accountFailover: false,
  placement: { mode: "off" },
  stopFinishedChildren: { enabled: false },
  childPullRequestWatch: false,
  limitReportOnce: false,
};
const UNPARSEABLE = Object.fromEntries(
  SERVER_ROWS.map((row) => [
    row.key,
    row.key === "automaticUpdates"
      ? false
      : row.key === "modelPolicy"
        ? pinnedPart(
            row,
            forkSettingAsSaved(row, {
              ...MODEL_POLICY_FAIL_CLOSED,
              unreadable: SETTINGS_FILE_UNPARSEABLE,
            }),
          )
        : INACTIVE[row.key as keyof typeof INACTIVE],
  ]),
);

const STATES: ReadonlyArray<{
  readonly state: string;
  readonly contents: string | undefined;
  readonly expected?: Readonly<Record<string, unknown>>;
}> = [
  { state: "no settings file", contents: undefined },
  { state: "an empty settings object", contents: "{}", expected: LEGACY },
  // Upstream writes only values that differ from its defaults, and its automatic updates default
  // on: a machine that ran an upstream build in between has no key and comes back off.
  {
    state: "a file an upstream build wrote",
    contents: JSON.stringify({ enableAgentBrowserAccess: false }),
    expected: LEGACY,
  },
  { state: "a file cut off half-way", contents: '{ "automaticUpdates": tr', expected: UNPARSEABLE },
  {
    state: "a file with a value of the wrong type",
    contents: JSON.stringify({ automaticUpdates: "yes" }),
    expected: INACTIVE,
  },
];

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))("fork setting defaults", (it) => {
  it.effect.each(STATES)("uses the correct defaults with $state", ({ contents, expected }) =>
    Effect.gen(function* () {
      assert.deepStrictEqual(yield* loadedForkSettings(contents), expected ?? PINNED);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  // "Did anyone choose a Pi folder limit?" is recorded beside the settings file, so a lost file
  // stops Pi only for a person who chose one.
  const piLimit = Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const { settingsPath } = yield* ServerConfig.ServerConfig;
    const service = yield* ServerSettingsModule.ServerSettingsService;
    const record = piLimitRecord(settingsPath);
    return {
      fs,
      settingsPath,
      service,
      record,
      recorded: fs.exists(record),
      write: (contents: string) => fs.writeFileString(settingsPath, contents),
      /** The limit Pi runs with, or the text that stops it. */
      read: Effect.map(service.permissionSettings!, (read) =>
        "stopped" in read ? read.stopped : read.settings.piFolderLimit,
      ),
    };
  });

  it.effect("keeps Pi unrestricted without a chosen limit, whatever happens to the file", () =>
    Effect.gen(function* () {
      const { fs, settingsPath, service, recorded, write, read } = yield* piLimit;
      // An install that wrote only the setup marker, before and after its first start.
      yield* fs.writeFileString(defaultsMarker(settingsPath), "new\n");
      assert.equal(yield* read, "anywhere");
      yield* service.getSettings;
      assert.isFalse(yield* fs.exists(settingsPath));
      assert.equal(yield* read, "anywhere");
      for (const contents of [
        "",
        '{ "automaticUpdates": tr',
        "null",
        '{"defaultRuntimeMode":"someday"}',
        '{"automaticUpdates":"yes"}',
        '{"projectSettingsOverrides":{"p":{"piFolderLimit":"anywhere","handoff":7}}}',
      ]) {
        yield* write(contents);
        assert.equal(yield* read, "anywhere", contents);
      }
      yield* fs.remove(settingsPath);
      assert.equal(yield* read, "anywhere");
      assert.isFalse(yield* recorded);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("stops Pi with the repair step when a chosen limit was lost or is wrong", () =>
    Effect.gen(function* () {
      const { fs, settingsPath, service, record, recorded, write, read } = yield* piLimit;
      yield* service.updateSettings({ piFolderLimit: "ask" });
      assert.equal(yield* read, "ask");
      for (const lose of [fs.remove(settingsPath), write(""), write('{ "piFolderLimit": "as')]) {
        yield* lose;
        const stopped = yield* read;
        assert.include(stopped, settingsPath);
        assert.include(stopped, "Settings");
        assert.isTrue(yield* recorded);
      }
      // A value elsewhere never matters; a permission value always does, recorded or not.
      yield* write('{"piFolderLimit":"ask","automaticUpdates":"yes"}');
      assert.equal(yield* read, "ask");
      // The list of projects damaged as a whole, and each project in it.
      for (const overrides of ["null", '"bad"', '{"p1":null}']) {
        yield* write(`{"piFolderLimit":"ask","projectSettingsOverrides":${overrides}}`);
        assert.include(yield* read, "damaged", overrides);
        assert.isTrue(yield* recorded);
      }
      yield* fs.remove(record);
      yield* write('{"piFolderLimit":"sometimes"}');
      assert.include(yield* read, "piFolderLimit");
      yield* write('{"projectSettingsOverrides":{"p1":{"piFolderLimit":false}}}');
      assert.include(yield* read, "projectSettingsOverrides.p1.piFolderLimit");
      // A hand edit is a choice too, also for one project.
      yield* write('{"projectSettingsOverrides":{"p1":{"piFolderLimit":"ask"}}}');
      assert.equal(yield* read, "anywhere");
      assert.isTrue(yield* recorded);
      // A good file without the key says nothing. An older T3 drops the keys it does not know.
      yield* write(
        '{"piFolderLimit":"ask","projectSettingsOverrides":{"p1":{"piFolderLimit":"ask"}}}',
      );
      assert.equal(yield* read, "ask");
      for (const [contents, key] of [
        ["{}", "piFolderLimit"],
        ['{"projectSettingsOverrides":{"p1":{"piFolderLimit":"ask"}}}', '"piFolderLimit"'],
      ] as const) {
        yield* write(contents);
        const stopped = yield* read;
        assert.include(stopped, key);
        assert.include(stopped, "Settings → Threads");
        assert.equal(yield* read, stopped);
        assert.isTrue(yield* recorded);
      }
      // The answer in Settings is asked for once.
      yield* service.updateSettings({
        piFolderLimit: "anywhere",
        projectSettingsOverrides: { [ProjectId.make("p1")]: { piFolderLimit: null } },
      });
      assert.equal(yield* read, "anywhere");
      assert.isFalse(yield* recorded);
      // Anywhere written in the file is an answer too.
      yield* write('{"piFolderLimit":"ask"}');
      assert.equal(yield* read, "ask");
      yield* write('{"piFolderLimit":"anywhere"}');
      assert.equal(yield* read, "anywhere");
      assert.isFalse(yield* recorded);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("records a limit before its save and forgets it only after Anywhere is saved", () =>
    Effect.gen(function* () {
      const { fs, settingsPath, service, record, recorded, read } = yield* piLimit;
      // The record cannot be written, so the limit is not saved either.
      yield* fs.makeDirectory(NodePath.join(record, "in-the-way"), { recursive: true });
      // Windows tries a locked file again for a moment.
      const save = TestClock.withLive(service.updateSettings({ piFolderLimit: "ask" }));
      assert.isTrue(Exit.isFailure(yield* Effect.exit(save)));
      assert.notInclude(
        yield* fs.readFileString(settingsPath).pipe(Effect.orElseSucceed(() => "")),
        "piFolderLimit",
      );
      yield* fs.remove(record, { recursive: true });
      // Stopped after the record, before the file: the old file has no limit. Pi asks, and the
      // answer in Settings ends it.
      yield* service.updateSettings({ enableAgentBrowserAccess: false });
      yield* fs.writeFileString(record, "");
      assert.include(yield* read, "Settings → Threads");
      assert.isTrue(yield* recorded);
      yield* service.updateSettings({ piFolderLimit: "anywhere" });
      assert.equal(yield* read, "anywhere");
      assert.isFalse(yield* recorded);
      const project = ProjectId.make("p");
      yield* service.updateSettings({
        projectSettingsOverrides: { [project]: { piFolderLimit: "ask" } },
      });
      assert.isTrue(yield* recorded);
      yield* service.updateSettings({
        projectSettingsOverrides: { [project]: { piFolderLimit: null } },
      });
      assert.isFalse(yield* recorded);
      // Stopped after the file said Anywhere, before the record went: the same file as read before.
      assert.equal(yield* read, "anywhere");
      yield* fs.writeFileString(record, "");
      assert.include(yield* read, "Settings → Threads");
      assert.isTrue(yield* recorded);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "shows a project's limit beside an unrelated bad value, and every name of the file",
    () =>
      Effect.gen(function* () {
        const { fs, settingsPath, service, write } = yield* piLimit;
        const dotfiles = yield* fs.makeTempDirectoryScoped();
        const target = NodePath.join(yield* fs.realPath(dotfiles), "t3-settings.json");
        yield* fs.makeDirectory(NodePath.dirname(settingsPath), { recursive: true });
        yield* fs.symlink(target, settingsPath);
        const project = ProjectId.make("p1");
        const files = Effect.map(service.permissionSettings!, (read) =>
          "stopped" in read ? [] : read.t3Files,
        );
        // Also while the link leads nowhere yet.
        assert.deepEqual(yield* files, [settingsPath, target]);
        yield* write(
          '{"automaticUpdates":"yes","projectSettingsOverrides":{"p1":{"piFolderLimit":"ask"}}}',
        );
        assert.deepEqual((yield* service.getSettings).projectSettingsOverrides[project], {
          piFolderLimit: "ask",
        });
        assert.deepEqual(yield* files, [settingsPath, target]);
      }).pipe(Effect.scoped, Effect.provide(layerServerSettings())),
  );

  it.effect("shows a lost limit as Only the project and keeps it on an unrelated save", () =>
    Effect.gen(function* () {
      const { fs, settingsPath, service, recorded, read } = yield* piLimit;
      yield* fs.writeFileString(piLimitRecord(settingsPath), "");
      assert.equal((yield* service.getSettings).piFolderLimit, "only");
      yield* service.updateSettings({ enableAgentBrowserAccess: false });
      assert.equal(yield* read, "only");
      yield* service.updateSettings({ piFolderLimit: "anywhere" });
      assert.equal(yield* read, "anywhere");
      assert.isFalse(yield* recorded);
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect.each([
    ["the file", undefined],
    ["the keys", "{}"],
    ["the file's contents", "{"],
    ["the project's key", '{"piFolderLimit":"ask"}'],
    [
      "the project's value",
      '{"piFolderLimit":"ask","projectSettingsOverrides":{"p1":{"piFolderLimit":null}}}',
    ],
  ] as const)(
    "never loosens a project's own limit with an answer for the default after %s was lost",
    ([, contents]) =>
      Effect.gen(function* () {
        const { fs, settingsPath, record, write } = yield* piLimit;
        const p1 = ProjectId.make("p1");
        yield* write(
          '{"piFolderLimit":"ask","projectSettingsOverrides":{"p1":{"piFolderLimit":"ask"},"p2":{"piFolderLimit":"anywhere"}}}',
        );
        const limits = Effect.map(
          (yield* ServerSettingsModule.ServerSettingsService).permissionSettings!,
          (read) =>
            "stopped" in read
              ? read.stopped
              : [
                  read.settings.piFolderLimit,
                  read.settings.projectSettingsOverrides[p1]?.piFolderLimit,
                ],
        );
        assert.deepEqual(yield* limits, ["ask", "ask"]);
        yield* contents === undefined ? fs.remove(settingsPath) : write(contents);
        // Twice: the first read must not forget what was lost. Other projects go on.
        const lost = contents === '{"piFolderLimit":"ask"}';
        for (const _ of [1, 2])
          if (lost) assert.deepEqual(yield* limits, ["ask", "only"]);
          else assert.isString(yield* limits);
        // A damaged file is repaired by hand, so a start after that reads the file again.
        if (contents === "{") yield* write("{}");
        const service = yield* ServerSettingsModule.ServerSettingsService;
        assert.equal(
          (yield* service.getSettings).projectSettingsOverrides[p1]?.piFolderLimit,
          "only",
        );
        yield* service.updateSettings({ piFolderLimit: "anywhere" });
        assert.deepEqual(yield* limits, ["anywhere", "only"]);
        assert.include(
          yield* fs.readFileString(record),
          "projectSettingsOverrides.p1.piFolderLimit",
        );
        yield* service.updateSettings({
          projectSettingsOverrides: { [p1]: { piFolderLimit: "anywhere" } },
        });
        assert.deepEqual(yield* limits, ["anywhere", "anywhere"]);
        assert.isFalse(yield* fs.exists(record));
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect.each([true, false])(
    "preserves the first decision across restarts with prior threads = %s",
    (prior) =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const { settingsPath } = yield* ServerConfig.ServerConfig;
        const sql = yield* SqlClient.SqlClient;
        const thread = sql`
        INSERT INTO orchestration_v2_projection_threads (
          thread_id, project_id, title, default_provider, runtime_mode, interaction_mode,
          created_at, updated_at, payload_json
        ) VALUES ('old', 'project', 'Thread', 'codex', 'full-access', 'default',
          '2026-01-01', '2026-01-01', '{}')
      `;
        if (prior) yield* thread;
        const service = yield* ServerSettingsModule.ServerSettingsService;
        assert.deepStrictEqual(yield* loadedForkSettings(undefined), prior ? LEGACY : PINNED);
        const mode = prior ? "full-access" : "approval-required";
        const settings = yield* service.getSettings;
        assert.strictEqual(settings.defaultRuntimeMode, mode);
        assert.strictEqual(settings.continueThreadsAfterServerUpdate, prior);
        assert.strictEqual(settings.autoResumeLimitedThreads, !prior);
        assert.strictEqual(settings.autoUpdateProviders, !prior);
        assert.strictEqual(settings.automaticUpdates, !prior);
        assert.strictEqual(settings.accountFailover, !prior);
        assert.isFalse(settings.workflowsEnabled);
        assert.isNull(settings.defaultModelSelection);
        assert.isNull(settings.fallbackModelSelection);
        const handsOn = handsOnForThread(settings, ThreadId.make("ordinary"));
        const codex = buildCodexAdditionalContext(
          { model: "selected" },
          { browser: true, device: false, handsOn },
        );
        const claude = withHandsOnGuidance(
          t3CodeOrchestrationInstructions({ widgetRouting: true }),
          handsOn,
        );
        for (const prompt of [codex.t3_code_orchestration_01!.value, claude]) {
          assert.isFalse(prompt.includes("Do the requested task yourself"));
          assert.isTrue(prompt.includes("by default for reviews"));
        }
        const marker = defaultsMarker(settingsPath);
        assert.isTrue(yield* fs.exists(marker));
        assert.isTrue(yield* fs.exists(handsOnMarker(settingsPath)));
        assert.isTrue(yield* fs.exists(supervisedMarker(settingsPath)));
        assert.strictEqual(yield* skipWelcomeThread(settingsPath), !prior);
        if (prior) {
          const saved = JSON.parse(yield* fs.readFileString(settingsPath));
          assert.strictEqual(saved.defaultRuntimeMode, mode);
          assert.strictEqual(saved.handoff.source, "agent");
          // Simulate interruption between the two renames.
          yield* fs.remove(marker);
        } else {
          yield* thread;
        }
        yield* service.updateSettings({ enableAgentBrowserAccess: false });
        assert.strictEqual((yield* service.getSettings).defaultRuntimeMode, mode);
        assert.isTrue(yield* fs.exists(marker));
        yield* service.updateSettings({
          defaultRuntimeMode: "approval-required",
          activityProbe: false,
          handoff: { ...(yield* service.getSettings).handoff, roles: "handoff", source: "none" },
          reviewRules: { preset: "off", minors: "issue" },
        });
        const saved = yield* fs.readFileString(settingsPath);
        const reloaded = ServerSettingsModule.decodeSettingsFileText(saved);
        assert.isTrue(Exit.isSuccess(reloaded));
        if (Exit.isSuccess(reloaded)) {
          assert.strictEqual(reloaded.value.defaultRuntimeMode, "approval-required");
          assert.isFalse(reloaded.value.activityProbe);
          assert.strictEqual(reloaded.value.handoff.source, "none");
          assert.deepStrictEqual(reloaded.value.reviewRules, { preset: "off", minors: "issue" });
        }
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("keeps sparse off choices through upgrade and honors a reset with custom limits", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const { settingsPath } = yield* ServerConfig.ServerConfig;
      yield* fs.writeFileString(friendDefaultsMarker(settingsPath), "new\n");
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const orchestrators = { "project-1": "thread-top" };
      yield* loadedForkSettings(
        JSON.stringify({ waitFor: { maxPerThread: 7 }, threadRoles: { orchestrators } }),
      );
      const previous = yield* service.getSettings;
      assert.isTrue(handsOnForThread(previous, ThreadId.make("ordinary")));
      assert.isFalse(previous.waitFor.enabled);
      assert.strictEqual(previous.handoff.mode, "off");
      assert.strictEqual(previous.handoff.roles, "handoff");
      yield* service.updateSettings({
        proactiveDelegation: DEFAULT_SERVER_SETTINGS.proactiveDelegation,
        waitFor: { enabled: DEFAULT_SERVER_SETTINGS.waitFor.enabled },
        handoff: { ...DEFAULT_SERVER_SETTINGS.handoff, idleTokens: 0 },
      });
      yield* service.updateSettings({});
      const decoded = ServerSettingsModule.decodeSettingsFileText(
        yield* fs.readFileString(settingsPath),
      );
      assert.isTrue(Exit.isSuccess(decoded));
      if (Exit.isFailure(decoded)) return;
      const restarted = decoded.value;
      assert.deepStrictEqual<unknown>(restarted.threadRoles.orchestrators, orchestrators);
      assert.isTrue(restarted.proactiveDelegation);
      assert.isTrue(restarted.waitFor.enabled);
      assert.strictEqual(restarted.waitFor.maxPerThread, 7);
      assert.strictEqual(restarted.handoff.mode, "handoff");
      assert.strictEqual(restarted.handoff.idleTokens, 0);
      assert.deepStrictEqual(restarted.reviewRules, { preset: "off" });
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect("keeps supervised installs and sparse choices across an interrupted upgrade", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const { settingsPath } = yield* ServerConfig.ServerConfig;
      yield* fs.writeFileString(supervisedMarker(settingsPath), "new\n");
      const service = yield* ServerSettingsModule.ServerSettingsService;
      const before = yield* loadedForkSettings(
        JSON.stringify({
          assistant: { enabled: false },
          waitFor: { maxPerThread: 7 },
          stopFinishedChildren: { graceSeconds: 30 },
          automaticUpdates: true,
        }),
      );
      assert.deepStrictEqual(before, {
        ...PINNED,
        handoff: { mode: "off", roles: "handoff", source: "none" },
        waitFor: { enabled: true },
        proactiveDelegation: true,
        automaticUpdates: true,
        accountFailover: false,
        modelPolicy: { mode: "off" },
        placement: { mode: "off" },
        stopFinishedChildren: { enabled: false },
        childPullRequestWatch: false,
        limitReportOnce: false,
      });
      assert.strictEqual((yield* service.getSettings).defaultRuntimeMode, "approval-required");
      yield* fs.remove(defaultsMarker(settingsPath));
      yield* service.updateSettings({ proactiveDelegation: false, waitFor: { enabled: false } });
      const saved = yield* fs.readFileString(settingsPath);
      const restarted = ServerSettingsModule.decodeSettingsFileText(saved);
      assert.isTrue(Exit.isSuccess(restarted));
      if (Exit.isSuccess(restarted)) {
        assert.isFalse(restarted.value.waitFor.enabled);
        assert.strictEqual(restarted.value.waitFor.maxPerThread, 7);
        assert.isFalse(restarted.value.assistant.enabled);
        assert.isFalse(restarted.value.proactiveDelegation);
        assert.isTrue(restarted.value.automaticUpdates);
        assert.isFalse(restarted.value.stopFinishedChildren.enabled);
        assert.strictEqual(restarted.value.stopFinishedChildren.graceSeconds, 30);
      }
    }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "proves an existing #3231 install does not change in any server key across upgrade, restart, stop half-way, and saved choices",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const { settingsPath } = yield* ServerConfig.ServerConfig;
        yield* fs.writeFileString(handsOnMarker(settingsPath), "new\n");
        yield* fs.writeFileString(settingsPath, "{}");
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const settings = yield* service.getSettings;
        // One check proves every single ServerSettings key stays at its exact previous value
        // (aside from upstream's own startup migrations for idleCompaction / display names).
        assert.deepStrictEqual(settings, {
          ...DEFAULT_SERVER_SETTINGS,
          handoff: { ...DEFAULT_SERVER_SETTINGS.handoff, mode: "off" },
          proactiveDelegation: false,
          waitFor: { ...DEFAULT_SERVER_SETTINGS.waitFor, enabled: false },
          idleCompaction: "onReturn",
          providerDisplayNamesMigrated: true,
          autoResumeLimitedThreads: false,
          autoUpdateProviders: false,
          automaticUpdates: false,
          accountFailover: false,
          modelPolicy: { mode: "off", allow: [] },
          placement: { ...DEFAULT_SERVER_SETTINGS.placement, mode: "off" },
          stopFinishedChildren: {
            ...DEFAULT_SERVER_SETTINGS.stopFinishedChildren,
            enabled: false,
          },
          childPullRequestWatch: false,
          limitReportOnce: false,
        });
        assert.isTrue(yield* skipWelcomeThread(settingsPath));
        // A downgraded writer drops unknown keys and all old defaults. Re-read from disk.
        yield* fs.writeFileString(settingsPath, "{}");
        yield* service.updateSettings({});
        assert.deepStrictEqual(yield* service.getSettings, settings);
        // Stop half-way (marker lost before second start) stays identical across all keys.
        yield* fs.remove(defaultsMarker(settingsPath));
        yield* service.updateSettings({});
        const afterInterrupt = yield* service.getSettings;
        assert.deepStrictEqual(afterInterrupt, settings);
        // Changing a setting to the new default sticks after the marker is present.
        yield* service.updateSettings({
          accountFailover: true,
          autoResumeLimitedThreads: true,
          placement: { mode: "enforce" },
        });
        const saved = yield* fs.readFileString(settingsPath);
        const reloaded = ServerSettingsModule.decodeSettingsFileText(saved);
        assert.isTrue(Exit.isSuccess(reloaded));
        if (Exit.isSuccess(reloaded)) {
          assert.isTrue(reloaded.value.accountFailover);
          assert.isTrue(reloaded.value.autoResumeLimitedThreads);
          assert.strictEqual(reloaded.value.placement.mode, "enforce");
          assert.isFalse(reloaded.value.childPullRequestWatch);
          assert.isFalse(reloaded.value.stopFinishedChildren.enabled);
        }
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect(
    "preserves explicit retired autoUpdateServer and sparse stopFinishedChildren on an existing #3231 install",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const { settingsPath } = yield* ServerConfig.ServerConfig;
        yield* fs.writeFileString(handsOnMarker(settingsPath), "new\n");
        yield* fs.writeFileString(
          settingsPath,
          JSON.stringify({
            autoUpdateServer: true,
            stopFinishedChildren: { graceSeconds: 45 },
          }),
        );
        const service = yield* ServerSettingsModule.ServerSettingsService;
        const settings = yield* service.getSettings;
        assert.isTrue(settings.automaticUpdates);
        assert.isFalse(settings.stopFinishedChildren.enabled);
        assert.strictEqual(settings.stopFinishedChildren.graceSeconds, 45);
      }).pipe(Effect.provide(layerServerSettings())),
  );

  it.effect.each([
    { state: "a file cut off half-way", contents: '{ "automaticUpdates": tr', warned: 1 },
    { state: "an empty file", contents: "", warned: 1 },
    {
      state: "a file with a value of the wrong type",
      contents: '{ "automaticUpdates": "yes" }',
      warned: 0,
    },
    { state: "an empty settings object", contents: "{}", warned: 0 },
  ])("the model policy warning for $state reaches the server's logger", ({ contents, warned }) => {
    const logs: Array<{ readonly level: string; readonly message: unknown }> = [];
    // The server's logger, under which the settings service is built and read.
    const serverLogger = Logger.layer(
      [Logger.make(({ logLevel, message }) => logs.push({ level: logLevel, message }))],
      { mergeWithExisting: false },
    );
    const isWarning = (log: (typeof logs)[number]) =>
      log.level === "Warn" &&
      JSON.stringify(log.message).includes(SETTINGS_FILE_UNPARSEABLE_WARNING);
    return Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      yield* fs.writeFileString(config.settingsPath, contents);
      const service = yield* ServerSettingsModule.ServerSettingsService;
      yield* service.getSettings;
      assert.lengthOf(logs.filter(isWarning), warned);
      // Read again: the same answer, from the same load.
      yield* service.getSettings;
      assert.lengthOf(logs.filter(isWarning), warned);
    }).pipe(Effect.provide(layerServerSettings().pipe(Layer.provideMerge(serverLogger))));
  });

  it.effect("serves no settings at all when the file cannot be read", () =>
    Effect.gen(function* () {
      // A directory where the file should be cannot be read by anyone, root included.
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      yield* fs.makeDirectory(config.settingsPath, { recursive: true });
      const service = yield* ServerSettingsModule.ServerSettingsService;
      // The update loop reads its switch from here; a failed read is a tick that does nothing
      // (autoUpdate.test.ts: "does nothing while the settings cannot be read").
      assert.isTrue(Exit.isFailure(yield* Effect.exit(service.getSettings)));
    }).pipe(Effect.provide(layerServerSettings())),
  );
});
