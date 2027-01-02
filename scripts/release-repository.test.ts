import * as NodeServices from "@effect/platform-node/NodeServices";
import { createPackageWithOptions, extractFile, listPackage } from "@electron/asar";
import { it as effectIt } from "@effect/vitest";
import * as ConfigProvider from "effect/ConfigProvider";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import { describe, expect, it, vi } from "vite-plus/test";

import {
  createBuildConfig,
  packWindowsServerAsar,
  resolveGitHubPublishConfig,
} from "./build-desktop-artifact.ts";
import { releaseRepositoryDefine, resolveReleaseRepository } from "./lib/release-repository.ts";

const desktopFeedRepository = (env: Record<string, string>) =>
  resolveGitHubPublishConfig("latest").pipe(
    Effect.map((config) => (config ? `${config.owner}/${config.repo}` : "")),
    Effect.provide(ConfigProvider.layer(ConfigProvider.fromEnv({ env }))),
  );

describe("release repository build setting", () => {
  effectIt.effect("Linux fork feeds advertise only the AppImage the fork publishes", () =>
    Effect.gen(function* () {
      for (const version of ["0.1.9-fork.2", "0.1.9-nightly.20261222.6600.fork.2", "0.1.9"]) {
        const config = yield* createBuildConfig(
          "linux",
          "AppImage",
          version,
          false,
          false,
          undefined,
          undefined,
        );
        expect(config.linux).toMatchObject({
          target: version === "0.1.9" ? ["AppImage", "deb"] : ["AppImage"],
        });
      }
    }).pipe(Effect.provide(NodeServices.layer)),
  );

  effectIt.effect(
    "packs patched code without patch inputs and ships helpers only in resources",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const root = yield* fs.makeTempDirectoryScoped();
        const sourceDir = path.join(root, "stage");
        const resources = path.join(root, "resources");
        const write = Effect.fnUntraced(function* (file: string, contents: string) {
          const target = path.join(sourceDir, file);
          yield* fs.makeDirectory(path.dirname(target), { recursive: true });
          yield* fs.writeFileString(target, contents);
        });
        const sdk = "node_modules/@cursor/sdk/dist/bundled/index.js";
        const nested = "node_modules/example/patches/data";
        yield* write("patches/sdk.patch", "build input");
        yield* write(nested, "runtime data");
        yield* write("node_modules/example/addon.node", "MZ");
        yield* write(
          sdk,
          yield* fs.readFileString(path.join(import.meta.dirname, "../apps/server", sdk)),
        );

        const server = path.join(root, "server.asar");
        yield* packWindowsServerAsar({ sourceDir, asarPath: server, arch: "x64" });

        const config = yield* createBuildConfig(
          "linux",
          "AppImage",
          "0.1.9-fork.2",
          false,
          false,
          undefined,
          undefined,
        );
        const prod = "apps/desktop/prod-resources";
        const helpers = ["kde-capture", "hyprland-capture", "resource-monitor"];
        yield* write(`${prod}/icon.png`, "icon");
        for (const helper of helpers) yield* write(`${prod}/${helper}/binary`, helper);
        yield* fs.makeDirectory(resources);
        for (const { from, to } of config.extraResources as Array<{ from: string; to: string }>) {
          if (helpers.includes(to))
            yield* fs.copy(path.join(sourceDir, from), path.join(resources, to));
        }
        const app = path.join(resources, "app.asar");
        const ignore = (config.files as string[])
          .filter((glob) => glob.startsWith("!"))
          .map((glob) => glob.slice(1));
        yield* Effect.promise(() =>
          createPackageWithOptions(sourceDir, app, { globOptions: { cwd: sourceDir, ignore } }),
        );
        for (const archive of [app, server]) {
          expect(listPackage(archive, { isPack: false })).not.toContain(path.join("/", "patches"));
          expect(extractFile(archive, nested).toString()).toBe("runtime data");
          expect(extractFile(archive, sdk).toString()).toContain("__t3ParentRules");
        }
        const packed = listPackage(app, { isPack: false });
        expect(extractFile(app, `${prod}/icon.png`).toString()).toBe("icon");
        for (const helper of helpers) {
          expect(packed).not.toContain(path.join("/", prod, helper));
          expect(yield* fs.readFileString(path.join(resources, helper, "binary"))).toBe(helper);
        }
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it("is empty (the upstream default) when unset or blank", () => {
    expect(resolveReleaseRepository({})).toBe("");
    expect(resolveReleaseRepository({ T3CODE_DESKTOP_UPDATE_REPOSITORY: "  " })).toBe("");
  });

  it("is upstream's desktop update setting, so the server follows the desktop feed", () => {
    const env = { T3CODE_DESKTOP_UPDATE_REPOSITORY: " some-owner/t3code " };
    expect(resolveReleaseRepository(env)).toBe("some-owner/t3code");
    expect(releaseRepositoryDefine(env)).toEqual({
      __T3CODE_RELEASE_REPOSITORY__: JSON.stringify("some-owner/t3code"),
    });
  });

  it("names the repository a GitHub Actions build runs in, unless the setting overrides it", () => {
    const actions = { GITHUB_ACTIONS: "true", GITHUB_REPOSITORY: "fork-owner/t3code" };
    expect(resolveReleaseRepository(actions)).toBe("fork-owner/t3code");
    expect(
      resolveReleaseRepository({ ...actions, T3CODE_DESKTOP_UPDATE_REPOSITORY: "other/t3code" }),
    ).toBe("other/t3code");
  });

  effectIt.effect("names the same repository as the desktop updater feed for every setting", () =>
    Effect.gen(function* () {
      const cases: Array<Record<string, string>> = [
        {},
        { T3CODE_DESKTOP_UPDATE_REPOSITORY: "fork-owner/t3code" },
        { GITHUB_REPOSITORY: "fork-owner/t3code" },
        { T3CODE_DESKTOP_UPDATE_REPOSITORY: "a/t3code", GITHUB_REPOSITORY: "b/t3code" },
        { T3CODE_RELEASE_REPOSITORY: "b/t3code", GITHUB_REPOSITORY: "b/t3code" },
      ];
      for (const env of cases) {
        const feed = yield* desktopFeedRepository(env);
        expect(resolveReleaseRepository(env), JSON.stringify(env)).toBe(feed);
      }
    }),
  );

  it("is in every desktop bundle that takes upstream's public settings", async () => {
    vi.stubEnv("T3CODE_RELEASE_REPOSITORY", "");
    vi.stubEnv("T3CODE_DESKTOP_UPDATE_REPOSITORY", "fork-owner/t3code");
    try {
      const { default: config } = await import("../apps/desktop/vite.config.ts");
      const packs = (config as { pack: Array<{ entry: string[]; define?: object }> }).pack;
      const named = packs.filter((pack) => pack.define !== undefined);
      expect(named.flatMap((pack) => pack.entry)).toContain("src/main.ts");
      for (const pack of named) {
        expect(pack.define, pack.entry.join()).toMatchObject({
          __T3CODE_RELEASE_REPOSITORY__: JSON.stringify("fork-owner/t3code"),
        });
      }
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it("fails the build when the former setting disagrees with the desktop updater's", () => {
    for (const env of [
      { T3CODE_RELEASE_REPOSITORY: "fork-owner/t3code" },
      { T3CODE_RELEASE_REPOSITORY: "b/t3code", T3CODE_DESKTOP_UPDATE_REPOSITORY: "a/t3code" },
      { T3CODE_RELEASE_REPOSITORY: "b/t3code", GITHUB_REPOSITORY: "a/t3code" },
    ]) {
      expect(() => resolveReleaseRepository(env), JSON.stringify(env)).toThrow(
        /T3CODE_RELEASE_REPOSITORY=".+" disagrees.*Set T3CODE_DESKTOP_UPDATE_REPOSITORY/,
      );
    }
  });

  it("fails the build on a malformed value instead of falling back to upstream", () => {
    for (const value of ["owner", "owner/repo/extra", "owner/..", "https://github.com/o/r"]) {
      expect(() => resolveReleaseRepository({ T3CODE_DESKTOP_UPDATE_REPOSITORY: value })).toThrow(
        /T3CODE_DESKTOP_UPDATE_REPOSITORY/,
      );
    }
  });
});
