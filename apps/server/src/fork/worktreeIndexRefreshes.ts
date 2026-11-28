// Fork: a new worktree's background index refresh writes in its Git folder and swaps the index in
// through index.lock. A removal (Git deletes that folder) or a T3 index write (a checkpoint restore)
// meanwhile fails, so they stop the refresh and wait for it (Git process and lock included) first.
// The refresh only speeds up later Git calls, so a stopped one loses nothing.
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import type * as Path from "effect/Path";

export interface IndexRefreshes {
  /** Records the refresh of the worktree at `worktreePath`; it is dropped when the fiber ends. */
  readonly track: (
    worktreePath: string,
    fiber: Fiber.Fiber<unknown, unknown>,
  ) => Effect.Effect<void>;
  /** Stops the worktree's refresh, if one runs, and waits for it to end. */
  readonly stop: (worktreePath: string) => Effect.Effect<void>;
}

interface Refresh {
  readonly fiber: Fiber.Fiber<unknown, unknown>;
  // The tracking driver's Path, which `stopWithin` resolves a cwd with.
  readonly path: Path.Path;
}

// By resolved worktree path, one refresh per worktree (the newest), shared by every driver in the
// process: the checkpoint driver is a service of its own, apart from the driver core that refreshes.
const running = new Map<string, Refresh>();

const interrupt = (refresh: Refresh | undefined) =>
  refresh === undefined ? Effect.void : Effect.asVoid(Fiber.interrupt(refresh.fiber));

export const make = (path: Path.Path): IndexRefreshes => ({
  track: (worktreePath, fiber) =>
    Effect.sync(() => {
      const key = path.resolve(worktreePath);
      const refresh = { fiber, path };
      running.set(key, refresh);
      // Runs at once for a fiber that already ended.
      fiber.addObserver(() => {
        if (running.get(key) === refresh) running.delete(key);
      });
    }),
  stop: (worktreePath) => Effect.suspend(() => interrupt(running.get(path.resolve(worktreePath)))),
});

/** Stops the refresh of the worktree `cwd` is in, if one runs, and waits for it to end. */
export const stopWithin = (cwd: string): Effect.Effect<void> =>
  Effect.suspend(() => {
    const within = [...running].flatMap(([worktreePath, refresh]) => {
      const target = refresh.path.resolve(cwd);
      return target === worktreePath || target.startsWith(worktreePath + refresh.path.sep)
        ? [refresh]
        : [];
    });
    return Effect.forEach(within, interrupt, { concurrency: "unbounded", discard: true });
  });
