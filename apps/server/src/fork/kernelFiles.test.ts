import { assert, it } from "@effect/vitest";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";

import * as KernelFiles from "./kernelFiles.ts";

const paths = [
  "/proc/self/stat",
  "/sys/fs/cgroup/no-such-file",
  "/proc/self/fd/0",
  "/proc/self/root/etc/hostname",
  "/sys/fs/cgroup/../../../etc/hostname",
  `/proc/${process.pid}/stat`,
  "/processes/list",
];

/** The first path's text, and the paths that reached the file system. */
const readAll = (platform: NodeJS.Platform) => {
  const asked: Array<string> = [];
  return Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const [first] = yield* Effect.forEach(paths, (path) => fs.readFileString(path));
    return { first: first!, asked };
  }).pipe(
    Effect.provide(
      KernelFiles.layer.pipe(
        Layer.provide([
          FileSystem.layerNoop({
            readFileString: (path) => Effect.sync(() => `async ${asked.push(path)}`),
          }),
          Layer.succeed(HostProcess.Platform, platform),
        ]),
      ),
    ),
  );
};

it.effect("leaves every read to the file system on other systems", () =>
  Effect.gen(function* () {
    assert.deepEqual((yield* readAll("darwin")).asked, paths);
    assert.deepEqual((yield* readAll("win32")).asked, paths);
  }),
);

it.effect.skipIf(HostProcess.Platform.defaultValue() !== "linux")(
  "reads the kernel's own files itself, and leaves missing and other paths to the file system",
  () =>
    Effect.gen(function* () {
      const { first, asked } = yield* readAll("linux");
      assert.match(first, new RegExp(`^${process.pid} `));
      assert.deepEqual(asked, paths.slice(1));
    }),
);
