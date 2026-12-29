/**
 * Fork: serves a newer staged release's web files beside the running server, through one link that is also the switch.
 * A link that does not fit this server (left by an update, a rollback or a prune) is ignored, never followed.
 */
import { compareSemverVersions, parseSemver } from "@t3tools/shared/semver";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as HttpServerRequest from "effect/http/HttpServerRequest";

import packageJson from "../../package.json" with { type: "json" };
import * as ServerConfig from "../config.ts";
import { ServerEnvironment } from "../environment/ServerEnvironment.ts";
import { requestUrl } from "../requestUrl.ts";

/** Written into every released web build by .github/scripts/fork-contracts-stamp.cjs. */
const CONTRACTS_STAMP = "contracts.sha256";

const liveWebLink = (path: Path.Path, baseDir: string) => path.join(baseDir, "runtime", "web-live");

/** The web folder to serve instead of `ownDir`, or why there is none. */
export const findLiveWeb = Effect.fn("fork.findLiveWeb")(function* (input: {
  readonly baseDir: string;
  readonly ownDir: string;
  readonly serverVersion: string;
  readonly requireSameServer?: boolean;
}) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const read = (dir: string, name: string) =>
    fs.readFileString(path.join(dir, name)).pipe(Effect.orElseSucceed(() => ""));
  const dir = yield* fs
    .realPath(liveWebLink(path, input.baseDir))
    .pipe(Effect.orElseSucceed(() => undefined));
  if (dir === undefined) return { dir: undefined, why: "no link" } as const;
  const versions = yield* fs
    .realPath(path.join(input.baseDir, "runtime", "versions"))
    .pipe(Effect.orElseSucceed(() => undefined));
  const version = path.basename(path.dirname(dir));
  if (versions === undefined || dir !== path.join(versions, version, "client")) {
    return { dir: undefined, why: "not the web folder of a staged version" } as const;
  }
  if (parseSemver(version) === null || compareSemverVersions(version, input.serverVersion) <= 0) {
    return { dir: undefined, why: `${version} is not newer than this server` } as const;
  }
  const [stamp, ownStamp, page] = yield* Effect.all([
    read(dir, CONTRACTS_STAMP),
    read(input.ownDir, CONTRACTS_STAMP),
    read(dir, "index.html"),
  ]);
  if (page.trim() === "") return { dir: undefined, why: `${version} has no page` } as const;
  if (stamp.trim() === "" || stamp.trim() !== ownStamp.trim()) {
    return { dir: undefined, why: `${version} talks to servers in another way` } as const;
  }
  // Serving needs compatible contracts. Skipping an update also needs the exact stamps golive checks.
  if (input.requireSameServer) {
    const [server, ownServer] = yield* Effect.all([
      read(dir, "server.sha256"),
      read(input.ownDir, "server.sha256"),
    ]);
    const matching = (a: string, b: string) => /^[0-9a-f]{64}\n$/.test(a) && a === b;
    if (!matching(stamp, ownStamp) || !matching(server, ownServer)) {
      return { dir: undefined, why: `${version} has no matching server build` } as const;
    }
  }
  return { dir, version, why: version } as const;
});

/** Report the live release alongside the actual server version in this machine's socket config. */
export const layer = Layer.effect(
  ServerEnvironment,
  Effect.gen(function* () {
    const environment = yield* ServerEnvironment;
    const { staticDir, baseDir, devUrl } = yield* ServerConfig.ServerConfig;
    if (staticDir === undefined || devUrl !== undefined) return environment;
    const context = yield* Effect.context<FileSystem.FileSystem | Path.Path>();
    return ServerEnvironment.of({
      ...environment,
      getDescriptor: Effect.gen(function* () {
        const descriptor = yield* environment.getDescriptor;
        const found = yield* findLiveWeb({
          baseDir,
          ownDir: staticDir,
          serverVersion: descriptor.serverVersion,
          requireSameServer: true,
        }).pipe(Effect.provideContext(context), Effect.timeoutOption("1 second"));
        return Option.isSome(found) && found.value.dir !== undefined
          ? { ...descriptor, liveWebVersion: found.value.version }
          : descriptor;
      }),
    });
  }),
);

interface Served {
  current: string | undefined;
  why: string | undefined;
  readonly folders: Set<string>;
}

/**
 * Wraps upstream's static file handler: it reads its folder from ServerConfig on each request, so this hands it the
 * live web folder there, or leaves the server's own. The handler's two arguments belong to one running server, so
 * what that server served so far is kept per `encoded` map.
 */
export const serveLiveWeb = <E2, R2>(
  loadAssets: Effect.Effect<ReadonlySet<string>, E2, R2>,
  serverVersion: string = packageJson.version,
) => {
  const servers = new WeakMap<object, Served>();
  return <A, E, R>(
    handled: Effect.Effect<A, E, R>,
    immutableAssets: ReadonlySet<string>,
    encoded: Map<string, unknown>,
  ) =>
    Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const ownDir = config.staticDir;
      if (ownDir === undefined || config.devUrl !== undefined) return yield* handled;
      const from = (staticDir: string) =>
        handled.pipe(Effect.provideService(ServerConfig.ServerConfig, { ...config, staticDir }));
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const served: Served = servers.get(encoded) ?? {
        current: undefined,
        why: undefined,
        folders: new Set(),
      };
      servers.set(encoded, served);
      const pathname = Option.match(requestUrl(yield* HttpServerRequest.HttpServerRequest), {
        onNone: () => "",
        onSome: (url) => url.pathname,
      });
      const isAsset = /^\/assets\/[\w.@-]+$/.test(pathname);
      // A page load decides, its assets follow: one page never mixes two builds.
      if (!isAsset || served.why === undefined) {
        const found = yield* findLiveWeb({ baseDir: config.baseDir, ownDir, serverVersion });
        if (found.dir !== undefined && !served.folders.has(found.dir)) {
          const names = yield* loadAssets.pipe(
            Effect.provideService(ServerConfig.ServerConfig, { ...config, staticDir: found.dir }),
          );
          // Names hold a hash of the content, so what is immutable in one build is in every build.
          for (const name of names) (immutableAssets as Set<string>).add(name);
          served.folders.add(found.dir);
        }
        if (found.why !== served.why) {
          yield* Effect.logInfo("fork.live-web", { serving: found.dir ?? "own", why: found.why });
        }
        served.why = found.why;
        served.current = found.dir;
      }
      const first = served.current ?? ownDir;
      if (isAsset) {
        // A page that is still open keeps loading the parts of the build it came from.
        for (const dir of [first, ownDir, ...served.folders]) {
          const there = yield* fs
            .exists(path.join(dir, pathname))
            .pipe(Effect.orElseSucceed(() => false));
          if (there) return yield* from(dir);
        }
      }
      return yield* from(first);
    });
};
