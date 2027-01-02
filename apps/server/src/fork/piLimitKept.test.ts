import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { CommandId, PI_LIMITS_UNREADABLE, ProjectId } from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as TestClock from "effect/testing/TestClock";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as EventStore from "../orchestration-v2/EventStore.ts";
import * as LegacyV1ThreadImporter from "../orchestration-v2/legacy/LegacyV1ThreadImporter.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProjectStore from "../orchestration-v2/ProjectStore.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ProjectEnrichmentService from "../project/ProjectEnrichmentService.ts";
import * as ProjectFaviconResolver from "../project/ProjectFaviconResolver.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as ProjectSettingsOverrideSweep from "../provider/ProjectSettingsOverrideSweep.ts";
import * as ServerSettings from "../serverSettings.ts";
import {
  defaultsMarker,
  friendDefaultsMarker,
  handsOnMarker,
  supervisedMarker,
} from "./installDefaults.ts";
import { piLimitRecord } from "./piLimitRecord.ts";
import * as WorkspacePaths from "../workspace/WorkspacePaths.ts";

const layer = Layer.mergeAll(
  LegacyV1ThreadImporter.layer,
  ProjectStore.layer,
  IdAllocator.layer,
  ThreadCommandExecutor.layer,
  Layer.succeed(WorkspacePaths.WorkspacePaths, {
    normalizeWorkspaceRoot: (workspaceRoot) => Effect.succeed(workspaceRoot),
    resolveRelativePathWithinRoot: ({ workspaceRoot, relativePath }) =>
      Effect.succeed({ absolutePath: `${workspaceRoot}/${relativePath}`, relativePath }),
  }),
).pipe(
  Layer.provideMerge(EventSink.layer),
  Layer.provideMerge(
    Layer.merge(
      EventStore.layer,
      ProjectionStore.layer.pipe(Layer.provide(NodeCrypto.layerDigest)),
    ),
  ),
  Layer.provideMerge(
    ProjectEnrichmentService.layer.pipe(
      Layer.provide(
        Layer.merge(
          Layer.succeed(RepositoryIdentityResolver.RepositoryIdentityResolver, {
            resolve: () => Effect.succeed(null),
          }),
          Layer.succeed(ProjectFaviconResolver.ProjectFaviconResolver, {
            invalidate: () => Effect.void,
            resolvePath: () => Effect.succeed(null),
          }),
        ),
      ),
    ),
  ),
  Layer.provideMerge(ServerSettings.layerTest()),
  Layer.provideMerge(NodeCrypto.layerSecureRandom),
  Layer.provideMerge(SqlitePersistence.layerMemory),
  Layer.provideMerge(ServerConfig.layerTest(process.cwd(), { prefix: "pi-limit-kept-" })),
  Layer.provideMerge(NodeServices.layer),
);

/** The parts of a test about one server: its projects, the limits in its settings, real folders. */
const setup = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const service = yield* ProjectService.make;
  const settings = yield* ServerSettings.ServerSettingsService;
  const base = yield* fs.realPath(yield* fs.makeTempDirectoryScoped());
  const id = (name: string) => ProjectId.make(name);
  const command = (name: string) => CommandId.make(`command:${name}`);
  const folder = (name: string) => `${base}/${name}`;
  for (const name of ["app", "other", "third"]) yield* fs.makeDirectory(folder(name));
  yield* fs.symlink(folder("app"), folder("link"));
  return {
    fs,
    service,
    settings,
    folder,
    limitOf: (name: string) =>
      Effect.map(
        settings.getSettings,
        (all) => all.projectSettingsOverrides[id(name)]?.piFolderLimit,
      ),
    choose: (name: string, piFolderLimit: "ask" | "anywhere") =>
      settings.updateSettings({ projectSettingsOverrides: { [id(name)]: { piFolderLimit } } }),
    add: (name: string, at: string, tracked: ReadonlyArray<string> = []) =>
      service.create({
        commandId: command(`add-${name}`),
        projectId: id(name),
        title: name,
        workspaceRoot: folder(at),
        trackedFolders: tracked.map((path) => ({ name: path, path: folder(path) })),
      }),
    update: (name: string, change: object) =>
      service.update({ commandId: command(`update-${name}`), projectId: id(name), ...change }),
    remove: (name: string) =>
      TestClock.adjust("1 second").pipe(
        Effect.andThen(
          service.delete({ commandId: command(`remove-${name}`), projectId: id(name) }),
        ),
      ),
  };
});

it.effect("keeps a removed project's limit with its real folder, by any name and any way in", () =>
  Effect.gen(function* () {
    const { fs, settings, folder, limitOf, choose, add, update, remove } = yield* setup;
    yield* add("first", "app");
    yield* choose("first", "ask");
    yield* remove("first");
    yield* add("linked", "link");
    assert.equal(yield* limitOf("linked"), "ask");
    yield* add("moved", "other");
    assert.isUndefined(yield* limitOf("moved"));
    yield* update("moved", { title: "New name" });
    assert.isUndefined(yield* limitOf("moved"));
    yield* choose("moved", "anywhere");
    yield* update("moved", { workspaceRoot: folder("app"), commandId: CommandId.make("move") });
    assert.equal(yield* limitOf("moved"), "ask");
    yield* add("tracks", "third", ["link"]);
    assert.equal(yield* limitOf("tracks"), "ask");
    // A folder that is gone still has its spelling.
    yield* add("gone", "other");
    yield* choose("gone", "ask");
    yield* remove("gone");
    yield* fs.remove(folder("other"), { recursive: true });
    yield* add("back", "other");
    assert.equal(yield* limitOf("back"), "ask");
    assert.equal((yield* settings.getSettings).piFolderLimit, "anywhere");
  }).pipe(Effect.scoped, Effect.provide(layer)),
);

it.effect(
  "never brings Anywhere back, and takes the stricter of the kept limit and the default",
  () =>
    Effect.gen(function* () {
      const { settings, limitOf, choose, add, remove } = yield* setup;
      yield* add("open", "app");
      yield* choose("open", "anywhere");
      yield* remove("open");
      yield* settings.updateSettings({ piFolderLimit: "ask" });
      yield* add("again", "app");
      assert.isUndefined(yield* limitOf("again"));
      yield* choose("again", "ask");
      yield* remove("again");
      yield* settings.updateSettings({ piFolderLimit: "only" });
      yield* add("strict", "app");
      assert.isUndefined(yield* limitOf("strict"));
    }).pipe(Effect.scoped, Effect.provide(layer)),
);

const realSettings = ServerSettings.layer.pipe(
  Layer.provide(ServerSecretStore.layer),
  Layer.provide(ManagedPolicy.layerTest()),
);

it.effect.each(["damaged", "missing", "stopped"] as const)(
  "refuses a new folder while the settings are %s, and adds it after the repair",
  (state) =>
    Effect.gen(function* () {
      const { fs, settings, folder, limitOf, choose, add, update, remove } = yield* setup;
      const { settingsPath } = yield* ServerConfig.ServerConfig;
      // A first start has no settings file yet.
      yield* add("first", "app");
      yield* add("moving", "other");
      yield* settings.updateSettings({ piFolderLimit: "ask" });
      yield* choose("first", "ask");
      yield* remove("first");
      // Work for the clean-up of each start: a project that no longer exists.
      yield* choose("nobody", "ask");
      const good = yield* fs.readFileString(settingsPath);
      if (state === "missing") yield* fs.remove(settingsPath);
      if (state === "stopped") yield* fs.writeFileString(settingsPath, "{}");
      if (state === "damaged") {
        yield* fs.writeFileString(settingsPath, "{");
        // Without the record too, a file nobody can read answers nothing.
        yield* fs.remove(piLimitRecord(settingsPath));
      }
      const bad = yield* fs.readFileString(settingsPath).pipe(Effect.option);
      for (const attempt of [
        add("second", "app"),
        update("moving", { workspaceRoot: folder("app") }),
        update("moving", { trackFolders: [{ name: "app", path: folder("app") }] }),
      ])
        assert.equal((yield* Effect.flip(attempt)).message, PI_LIMITS_UNREADABLE);
      yield* ProjectSettingsOverrideSweep.sweep;
      assert.deepEqual(yield* fs.readFileString(settingsPath).pipe(Effect.option), bad);
      // Nor does the next start make a file in the place of the lost one. One that is there and can be
      // read gets its usual upgrade. An older install has no notes about its defaults yet.
      for (const marker of [defaultsMarker, friendDefaultsMarker, handsOnMarker, supervisedMarker])
        yield* fs.remove(marker(settingsPath), { force: true });
      yield* Effect.flatMap(ServerSettings.ServerSettingsService, (next) => next.getSettings).pipe(
        Effect.provide(Layer.fresh(realSettings)),
      );
      if (state !== "stopped")
        assert.deepEqual(yield* fs.readFileString(settingsPath).pipe(Effect.option), bad);
      yield* fs.writeFileString(settingsPath, good);
      yield* add("second", "app");
      assert.equal(yield* limitOf("second"), "ask");
    }).pipe(Effect.scoped, Effect.provide(realSettings.pipe(Layer.provideMerge(layer)))),
);

it.effect("gives a removed project its Pi folder limit back when its folder is added again", () =>
  Effect.gen(function* () {
    const service = yield* ProjectService.make;
    const settings = yield* ServerSettings.ServerSettingsService;
    const limitOf = (id: string) =>
      Effect.map(
        settings.getSettings,
        (all) => all.projectSettingsOverrides[ProjectId.make(id)]?.piFolderLimit,
      );
    const choose = (id: string, piFolderLimit: "ask" | "anywhere" | null) =>
      settings.updateSettings({
        projectSettingsOverrides: { [ProjectId.make(id)]: { piFolderLimit } },
      });
    const command = (name: string) => CommandId.make(`command:${name}`);
    const add = (id: string, workspaceRoot = "/work/app") =>
      service.create({
        commandId: command(`add-${id}`),
        projectId: ProjectId.make(id),
        title: id,
        workspaceRoot,
      });
    const remove = (id: string) =>
      TestClock.adjust("1 second").pipe(
        Effect.andThen(
          service.delete({ commandId: command(`remove-${id}`), projectId: ProjectId.make(id) }),
        ),
      );

    yield* add("first");
    yield* choose("first", "ask");
    yield* remove("first");
    // Also after a restart.
    yield* ProjectSettingsOverrideSweep.sweep;
    yield* add("elsewhere", "/work/other");
    assert.isUndefined(yield* limitOf("elsewhere"));
    yield* add("second", "/work/app/");
    assert.equal(yield* limitOf("second"), "ask");
    // A repeated command does not undo a later choice.
    yield* choose("second", "anywhere");
    yield* add("second", "/work/app/");
    assert.equal(yield* limitOf("second"), "anywhere");
    // The last removed project at the folder counts, also when it had no limit of its own.
    yield* choose("second", null);
    yield* remove("second");
    yield* add("third");
    assert.isUndefined(yield* limitOf("third"));
    // Without an answer there is no project, and so no Pi in it.
    yield* choose("third", "ask");
    yield* remove("third");
    const broken = yield* ProjectService.make.pipe(
      Effect.provideService(ServerSettings.ServerSettingsService, {
        ...settings,
        updateProjectSettingsOverrides: () => Effect.die("disk full"),
      }),
    );
    const create = {
      commandId: command("add-fourth"),
      projectId: ProjectId.make("fourth"),
      title: "fourth",
      workspaceRoot: "/work/app",
    };
    assert.isTrue(Exit.isFailure(yield* Effect.exit(broken.create(create))));
    assert.isTrue((yield* service.getById(create.projectId))._tag === "None");
    yield* service.create(create);
    assert.equal(yield* limitOf("fourth"), "ask");
  }).pipe(Effect.scoped, Effect.provide(layer)),
);
