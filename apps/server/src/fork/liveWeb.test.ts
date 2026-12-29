import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import { ExecutionEnvironmentDescriptor } from "@t3tools/contracts/environment";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientRequest from "effect/http/HttpClientRequest";
import * as HttpRouter from "effect/http/HttpRouter";

import packageJson from "../../package.json" with { type: "json" };
import * as ServerConfig from "../config.ts";
import * as ServerHttp from "../http.ts";
import { ServerEnvironment } from "../environment/ServerEnvironment.ts";
import { findLiveWeb, layer } from "./liveWeb.ts";

// A server run from source has the manifest's version, so a "newer" build is one major above it.
const NEWER = `${Number(packageJson.version.split(".")[0]) + 1}.0.0-nightly.20261227.2.fork.10`;
const NEWEST = NEWER.replace(/10$/, "11");

const setup = Effect.gen(function* () {
  const config = yield* ServerConfig.ServerConfig;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const baseDir = yield* fs.realPath(yield* fs.makeTempDirectoryScoped({ prefix: "t3-live-web-" }));
  const link = path.join(baseDir, "runtime", "web-live");
  const build = Effect.fnUntraced(function* (version: string, name: string, stamp = "same") {
    const dir = path.join(baseDir, "runtime", "versions", version, "client");
    yield* fs.makeDirectory(path.join(dir, "assets"), { recursive: true });
    yield* fs.makeDirectory(path.join(dir, ".vite"), { recursive: true });
    yield* fs.writeFileString(path.join(dir, "index.html"), `<html>${name}</html>`);
    yield* fs.writeFileString(path.join(dir, "contracts.sha256"), `${stamp}\n`);
    yield* fs.writeFileString(path.join(dir, "assets", `main-${name}.js`), `// ${name}`);
    yield* fs.writeFileString(
      path.join(dir, ".vite", "manifest.json"),
      JSON.stringify({ main: { file: `assets/main-${name}.js` } }),
    );
    return dir;
  });
  const publish = Effect.fnUntraced(function* (dir: string) {
    yield* fs.remove(link).pipe(Effect.ignore);
    yield* fs.symlink(dir, link);
  });
  const staticDir = yield* build("0.0.1", "ownbuild");
  const services = yield* Layer.build(
    HttpRouter.serve(
      Layer.merge(ServerHttp.layerStaticAndDevRoute, ServerHttp.layerHttpCompression),
      { disableListenLog: true },
    ).pipe(
      Layer.provideMerge(ServerConfig.layer({ ...config, baseDir, staticDir })),
      Layer.provideMerge(NodeHttpServer.layerTest),
    ),
  );
  const client = Context.get(services, HttpClient.HttpClient);
  const get = Effect.fnUntraced(function* (url: string) {
    const response = yield* client.execute(HttpClientRequest.get(url));
    return { text: yield* response.text, cache: response.headers["cache-control"] };
  });
  return { baseDir, staticDir, link, build, publish, get, fs };
});

it.layer(
  ServerConfig.layerTest(process.cwd(), { prefix: "t3-live-web-config-" }).pipe(
    Layer.provideMerge(NodeServices.layer),
  ),
)("live web files", (it) => {
  it.effect("serves a newer build's page beside a running server, and goes back", () =>
    Effect.gen(function* () {
      const { build, publish, get, link, fs } = yield* setup;
      expect((yield* get("/")).text).toContain("ownbuild");

      yield* publish(yield* build(NEWER, "newbuild"));
      expect((yield* get("/some/thread")).text).toContain("newbuild");
      const asset = yield* get("/assets/main-newbuild.js");
      expect(asset.text).toBe("// newbuild");
      expect(asset.cache).toContain("immutable");

      // A page opened before each swap keeps loading the parts of its own build.
      yield* publish(yield* build(NEWEST, "newerone"));
      expect((yield* get("/")).text).toContain("newerone");
      expect((yield* get("/assets/main-newbuild.js")).text).toBe("// newbuild");
      expect((yield* get("/assets/main-ownbuild.js")).text).toBe("// ownbuild");

      yield* fs.remove(link);
      expect((yield* get("/")).text).toContain("ownbuild");
    }).pipe(Effect.scoped),
  );

  it.effect("reports only a live web release built with this server and its contracts", () =>
    Effect.gen(function* () {
      const { baseDir, staticDir, build, publish, link, fs } = yield* setup;
      const config = yield* ServerConfig.ServerConfig;
      const decode = Schema.decodeUnknownEffect(ExecutionEnvironmentDescriptor);
      const descriptor = yield* decode({
        environmentId: "test",
        label: "Server",
        serverVersion: "0.0.1",
        platform: { os: "linux", arch: "x64" },
        capabilities: { repositoryIdentity: true },
        liveWebVersion: 42,
      });
      expect(descriptor.liveWebVersion).toBeUndefined();
      const original = Layer.succeed(
        ServerEnvironment,
        ServerEnvironment.of({
          getEnvironmentId: Effect.succeed(descriptor.environmentId),
          getDescriptor: Effect.succeed(descriptor),
        }),
      );
      const environment = yield* ServerEnvironment.pipe(
        Effect.provide(
          layer.pipe(
            Layer.provide([original, ServerConfig.layer({ ...config, baseDir, staticDir })]),
          ),
        ),
      );
      const read = environment.getDescriptor.pipe(
        Effect.flatMap(Schema.encodeEffect(ExecutionEnvironmentDescriptor)),
        Effect.flatMap(decode),
      );
      const contracts = "a".repeat(64);
      const server = "b".repeat(64);
      const dir = yield* build(NEWER, "newbuild", contracts);
      yield* fs.writeFileString(`${staticDir}/contracts.sha256`, `${contracts}\n`);
      yield* publish(dir);
      expect(yield* read).toEqual(descriptor);
      for (const [own, linked, expected] of [
        ["none", "none", undefined],
        [server, contracts, undefined],
        [server, server, NEWER],
      ] as const) {
        yield* fs.writeFileString(`${staticDir}/server.sha256`, `${own}\n`);
        yield* fs.writeFileString(`${dir}/server.sha256`, `${linked}\n`);
        expect((yield* read).liveWebVersion).toBe(expected);
      }
      yield* fs.writeFileString(`${dir}/contracts.sha256`, `${server}\n`);
      expect(yield* read).toEqual(descriptor);
      yield* fs.remove(link);
      expect(yield* read).toEqual(descriptor);
    }).pipe(Effect.scoped),
  );

  it.effect("ignores a link that does not fit this server", () =>
    Effect.gen(function* () {
      const { baseDir, staticDir, build, publish, get, link, fs } = yield* setup;
      const why = (serverVersion: string) =>
        findLiveWeb({ baseDir, ownDir: staticDir, serverVersion }).pipe(
          Effect.map((found) => found.why),
        );
      const other = yield* build(NEWER, "othertalk", "another");
      yield* publish(other);
      expect((yield* get("/")).text).toContain("ownbuild");
      expect(yield* why("0.0.1")).toContain("in another way");

      // Left behind by an update: the server is now as new, or newer.
      yield* publish(yield* build(NEWER, "leftover"));
      expect(yield* why("0.0.1")).toBe(NEWER);
      expect(yield* why(NEWER)).toContain("not newer");
      expect(yield* why(NEWEST)).toContain("not newer");

      // Stopped half-way or pruned: no page, or nothing there.
      yield* fs.remove(`${other}/index.html`);
      expect(yield* why("0.0.1")).toContain("no page");
      yield* fs.remove(other, { recursive: true });
      expect((yield* get("/")).text).toContain("ownbuild");

      // Only a staged version's own web folder is ever served.
      yield* fs.remove(link).pipe(Effect.ignore);
      yield* fs.symlink(baseDir, link);
      expect(yield* why("0.0.1")).toContain("not the web folder");
    }).pipe(Effect.scoped),
  );
});
