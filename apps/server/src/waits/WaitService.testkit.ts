/**
 * Fork (waits): an in-memory file system for wait service tests. Every call answers at once, so a
 * test that moves the test clock never races a real disk write.
 */
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";

/** The folder of the in-memory store and watched files: an absolute path on this host (a drive path on Windows). */
export const MEMORY_ROOT = HostProcess.Platform.defaultValue() === "win32" ? "C:/waits" : "/waits";

/** One entry per file: a save on Windows names it with "\\" where the test's own path has "/". */
class FilesByPath extends Map<string, string> {
  static readonly key = (path: string) => path.replaceAll("\\", "/");
  override has(path: string) {
    return super.has(FilesByPath.key(path));
  }
  override get(path: string) {
    return super.get(FilesByPath.key(path));
  }
  override set(path: string, contents: string) {
    return super.set(FilesByPath.key(path), contents);
  }
  override delete(path: string) {
    return super.delete(FilesByPath.key(path));
  }
}

/** Holds files by path; writes, renames and removes are immediate. */
export const memoryFileSystem = () => {
  const files = new FilesByPath();
  const missing = FileSystem.makeNoop({});
  const decoder = new TextDecoder();
  let temps = 0;
  // A handle opened to write starts the file empty; each write appends; sync has nothing to flush.
  const handle = (path: string, writable: boolean) => {
    if (writable) files.set(path, "");
    const append = (buffer: Uint8Array) =>
      Effect.sync(() => void files.set(path, (files.get(path) ?? "") + decoder.decode(buffer)));
    return {
      [FileSystem.FileTypeId]: FileSystem.FileTypeId,
      sync: Effect.void,
      writeAll: append,
      write: (buffer: Uint8Array) => Effect.as(append(buffer), buffer.length),
    } as unknown as FileSystem.File;
  };
  const fs = FileSystem.makeNoop({
    exists: (path) => Effect.succeed(files.has(path)),
    // Atomic saves write through one handle, keep the replaced file's mode and sync the directory.
    open: (path, options) => Effect.succeed(handle(path, options?.flag?.startsWith("w") ?? false)),
    chmod: () => Effect.void,
    // On Windows an atomic save also reads the replaced file's version (ino, size, mtime).
    stat: (path) => {
      const contents = files.get(path);
      if (contents === undefined) return missing.stat(path);
      return Effect.succeed({
        type: "File",
        mode: 0o600,
        size: BigInt(contents.length),
        ino: Option.none(),
        mtime: Option.none(),
      } as FileSystem.File.Info);
    },
    readFileString: (path) => {
      const contents = files.get(path);
      return contents === undefined ? missing.readFileString(path) : Effect.succeed(contents);
    },
    writeFileString: (path, contents) => Effect.sync(() => void files.set(path, contents)),
    makeDirectory: () => Effect.void,
    makeTempDirectory: (options) =>
      Effect.sync(() => `${options?.directory ?? "/tmp"}/${options?.prefix ?? ""}${(temps += 1)}`),
    remove: (path) =>
      Effect.sync(() => {
        const removed = FilesByPath.key(path);
        for (const name of files.keys()) {
          if (name === removed || name.startsWith(`${removed}/`)) files.delete(name);
        }
      }),
    rename: (from, to) => {
      const contents = files.get(from);
      if (contents === undefined) return missing.rename(from, to);
      return Effect.sync(() => {
        files.delete(from);
        files.set(to, contents);
      });
    },
  });
  return { fs, files };
};
