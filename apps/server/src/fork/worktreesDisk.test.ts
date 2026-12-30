import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as TestClock from "effect/testing/TestClock";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import * as ServerConfig from "../config.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as NativeTelemetryClient from "../resourceTelemetry/NativeTelemetryClient.ts";
import * as Settings from "../serverSettings.ts";
import * as WorktreesDisk from "./worktreesDisk.ts";

const root = "48 1 252:0 / / rw,relatime - ext4 /dev/mapper/vg-root rw";
const work = "67 48 252:4 / /work rw,noatime - xfs /dev/mapper/vg-work rw";
const snap = "60 48 7:0 / /mnt/snap rw,nodev - ext4 /dev/loop0 rw";
const image = "70 48 7:7 / /srv/fast rw,relatime - ext4 /dev/loop7 rw";

it.effect(
  "the host report names the disk that holds the worktrees folder, also a loop mount",
  () => {
    let mounts = [root, work, snap];
    // Mounts the image right after the free-space read that follows a sample's first mount list.
    let lateMount: "off" | "armed" | "listed" = "off";
    const layerHost = HostResources.layer.pipe(
      Layer.provide(WorktreesDisk.layer),
      Layer.provide(
        Layer.mergeAll(
          Layer.succeed(HostProcess.Platform, "linux"),
          Layer.succeed(HostResources.HostSystemProbes, {
            ...HostResources.HostSystemProbes.defaultValue(),
            realpath: (path) => Promise.resolve(path),
            statfs: (path) => {
              const onImage = path.startsWith("/srv/fast") && mounts.includes(image);
              if (path === "/srv/fast" && lateMount === "listed") {
                lateMount = "off";
                mounts = [root, work, snap, image];
              }
              return Promise.resolve({ blocks: 10, bsize: 1, bavail: onImage ? 3 : 9 });
            },
          }),
          FileSystem.layerNoop({
            readFileString: (path) =>
              Effect.sync(() => {
                if (path !== "/proc/self/mountinfo") return "";
                if (lateMount === "armed") lateMount = "listed";
                return mounts.join("\n");
              }),
          }),
          Layer.succeed(
            ChildProcessSpawner.ChildProcessSpawner,
            ChildProcessSpawner.make(() => Effect.die("the host report spawned on linux")),
          ),
          NativeTelemetryClient.layerTest(),
          ServerConfig.layerTest(process.cwd(), { prefix: "worktrees-disk-" }).pipe(
            Layer.provide(NodeServices.layer),
          ),
          Path.layer,
        ),
      ),
      // The worktrees folder is the mount point itself, whose free space is read first of all.
      Layer.provideMerge(Settings.layerTest({ worktreesDirectory: "/srv/fast" })),
    );
    return Effect.gen(function* () {
      const host = yield* HostResources.HostResources;
      const settings = yield* Settings.ServerSettingsService;
      const disks = Effect.gen(function* () {
        yield* TestClock.adjust("6 seconds"); // past the report's cache
        const sample = yield* Effect.forkChild(host.read);
        yield* TestClock.adjust("200 millis"); // its two CPU readings
        const report = yield* Fiber.join(sample);
        return Object.fromEntries((report.disks ?? []).map((disk) => [disk.mount, disk]));
      });

      // Not mounted at start: no entry for it, never its parent's free space.
      expect(Object.keys(yield* disks).toSorted()).toEqual(["/", "/work"]);

      // Mounted while its free space is read: the number is the parent's, so still no entry.
      lateMount = "armed";
      expect(Object.keys(yield* disks).toSorted()).toEqual(["/", "/work"]);
      expect(mounts).toContain(image);

      // Mounted: its own numbers. The other loop mount stays hidden.
      const mounted = yield* disks;
      expect(Object.keys(mounted).toSorted()).toEqual(["/", "/srv/fast", "/work"]);
      expect(mounted["/srv/fast"]).toMatchObject({ freeBytes: 3, isT3Storage: true });

      // The setting changes while T3 runs.
      yield* settings.updateSettings({ worktreesDirectory: "/work/trees" });
      const moved = yield* disks;
      expect(Object.keys(moved).toSorted()).toEqual(["/", "/work"]);
      expect(moved["/work"]).toMatchObject({ isT3Storage: true });
    }).pipe(Effect.provide(layerHost));
  },
);
