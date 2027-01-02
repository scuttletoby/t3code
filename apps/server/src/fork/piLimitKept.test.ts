import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { CommandId, ProjectId } from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as TestClock from "effect/testing/TestClock";

import * as ServerConfig from "../config.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as EventStore from "../orchestration-v2/EventStore.ts";
import * as LegacyV1ThreadImporter from "../orchestration-v2/legacy/LegacyV1ThreadImporter.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProjectStore from "../orchestration-v2/ProjectStore.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ProjectEnrichmentService from "../project/ProjectEnrichmentService.ts";
import * as ProjectFaviconResolver from "../project/ProjectFaviconResolver.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as ProjectSettingsOverrideSweep from "../provider/ProjectSettingsOverrideSweep.ts";
import * as ServerSettings from "../serverSettings.ts";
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
