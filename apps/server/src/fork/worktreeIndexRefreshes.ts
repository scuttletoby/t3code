// Fork: a new worktree's background index refresh writes in its Git folder, which `git worktree
// remove` deletes, and a write meanwhile fails the remove ("Directory not empty"). The driver tracks
// each refresh here, and a removal stops it and waits for it (Git process and lock included) first.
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

export const make = (path: Path.Path): IndexRefreshes => {
  // By resolved worktree path: one refresh per worktree, the newest.
  const running = new Map<string, Fiber.Fiber<unknown, unknown>>();
  return {
    track: (worktreePath, fiber) =>
      Effect.sync(() => {
        const key = path.resolve(worktreePath);
        running.set(key, fiber);
        // Runs at once for a fiber that already ended.
        fiber.addObserver(() => {
          if (running.get(key) === fiber) running.delete(key);
        });
      }),
    stop: (worktreePath) =>
      Effect.suspend(() => {
        const fiber = running.get(path.resolve(worktreePath));
        return fiber === undefined ? Effect.void : Effect.asVoid(Fiber.interrupt(fiber));
      }),
  };
};
