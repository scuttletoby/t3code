/**
 * Fork: on Linux, the kernel's own small files are read on the event loop: an async read costs four
 * thread pool jobs and a wakeup for each. Another process's files can wait for it, so they stay async.
 */
// oxlint-disable-next-line effecttsgo/node-builtin-import -- the point of this file: a read without the thread pool.
import * as NodeFS from "node:fs";

import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";

// Named one by one: others under /proc/self can block (fd/0) or lead to any file (root/), as can `..`.
const KERNEL_FILE =
  /^(?!.*\/\.\.(?:\/|$))\/(?:proc\/(?:meminfo|stat|pressure\/(?:cpu|io|memory)|self\/(?:cgroup|mountinfo|stat|status))$|sys\/fs\/cgroup\/)/;

export const layer = Layer.effect(
  FileSystem.FileSystem,
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    if ((yield* HostProcess.Platform) !== "linux") return fs;
    return FileSystem.FileSystem.of({
      ...fs,
      readFileString: Effect.fnUntraced(function* (path, encoding) {
        if (!KERNEL_FILE.test(path)) return yield* fs.readFileString(path, encoding);
        return yield* Effect.try({
          try: () => NodeFS.readFileSync(path, "utf8"),
          catch: () => "unread" as const,
          // Gone or refused: read again the usual way, for the caller's usual typed error.
        }).pipe(Effect.catch(() => fs.readFileString(path, encoding)));
      }),
    });
  }),
);
