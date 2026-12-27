// Pins what a chat link to a file on another environment relies on: upstream's `assets.createUrl`
// serves an absolute file without looking up the thread, so the fork's fixed placeholder thread id
// works on any environment. The RPC layer is no longer exported (upstream split the ws layers), so
// the handler's branch is pinned in its source and the URL it issues runs for real.
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import { ENVIRONMENT_FILE_LINK_THREAD_ID } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import { ASSET_ROUTE_PREFIX, issueAssetUrl, resolveAsset } from "../assets/AssetAccess.ts";
import * as AssetSigner from "../assets/AssetSigner.ts";
import * as NativeAppIconResolver from "../assets/NativeAppIconResolver.ts";
import * as WorkspacePreviewRevisions from "../assets/WorkspacePreviewRevisions.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfigModule from "../config.ts";
import * as Keybindings from "../keybindings.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ProjectFaviconResolver from "../project/ProjectFaviconResolver.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as BuiltInDrivers from "../sourceControl/builtInDrivers.ts";
import * as WorkspacePaths from "../workspace/WorkspacePaths.ts";

const layerRealAssetServices = Layer.mergeAll(
  Keybindings.layer,
  AssetSigner.layer.pipe(Layer.provide(ServerSecretStore.layer)),
  WorkspacePreviewRevisions.layer,
  ServerSettings.layer.pipe(
    Layer.provide(Layer.merge(ServerSecretStore.layer, ManagedPolicy.layerTest())),
  ),
).pipe(
  Layer.provideMerge(SqlitePersistence.layerMemory),
  Layer.provideMerge(
    ServerConfigModule.layerTest(process.cwd(), { prefix: "t3-environment-file-link-test-" }),
  ),
  Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer, FetchHttpClient.layer)),
);

it.effect(
  "assets.createUrl hands an absolute, non-network media file to issueAssetUrl with no thread lookup",
  () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const source = yield* fs.readFileString(path.join(import.meta.dirname, "..", "ws.ts"));
      const handler = source.slice(source.indexOf("[WS_METHODS.assetsCreateUrl]"));
      assert.isAbove(source.indexOf("[WS_METHODS.assetsCreateUrl]"), -1);
      const branch =
        /\(input\.resource\._tag === "media-file" &&\s*path\.isAbsolute\(input\.resource\.path\) &&\s*!isNetworkPath\(input\.resource\.path\)\)\s*\)\s*\{\s*return yield\* issueAssetUrl\(\{ resource: input\.resource \}\);/;
      const match = branch.exec(handler);
      assert.isNotNull(match);
      // The branch comes before anything in the handler that reads the thread.
      const threadLookup = handler.search(/input\.resource\.threadId/);
      assert.isTrue(threadLookup === -1 || threadLookup > (match?.index ?? Infinity));
    }).pipe(Effect.provide(NodeServices.layer)),
);

it.effect("an absolute file under the placeholder thread id gets a URL that serves the file", () =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const directory = yield* fs.makeTempDirectoryScoped({ prefix: "t3-environment-file-link-" });
    const filePath = path.join(directory, "app.log");
    yield* fs.writeFileString(filePath, "log lines");

    const { relativeUrl } = yield* issueAssetUrl({
      resource: {
        _tag: "media-file",
        threadId: ENVIRONMENT_FILE_LINK_THREAD_ID,
        path: filePath,
        disposition: "attachment",
      },
    });
    assert.isTrue(relativeUrl.startsWith(`${ASSET_ROUTE_PREFIX}/`));
    const suffix = relativeUrl.slice(`${ASSET_ROUTE_PREFIX}/`.length);
    const separator = suffix.indexOf("/");
    const asset = yield* resolveAsset(suffix.slice(0, separator), suffix.slice(separator + 1));
    assert.deepInclude(asset, { kind: "file", download: true, fileName: "app.log" });
  }).pipe(
    Effect.scoped,
    Effect.provide(
      Layer.mergeAll(
        // A file asset never uses these; resolving other kinds of asset needs them.
        Layer.mock(NativeAppIconResolver.NativeAppIconResolver)({}),
        Layer.mock(Orchestrator.OrchestratorV2)({}),
        Layer.mock(WorkspacePaths.WorkspacePaths)({}),
        Layer.mock(ProjectFaviconResolver.ProjectFaviconResolver)({}),
        Layer.succeed(BuiltInDrivers.SourceControlDrivers, BuiltInDrivers.fromInstances([])),
        layerRealAssetServices,
      ),
    ),
  ),
);
