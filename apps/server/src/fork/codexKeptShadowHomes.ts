/**
 * Fork: the shadow homes ForkCodexHome.config set up, kept (their local files too, by every
 * materialize) only while an instance that set one up runs, so a later materialize of the same
 * folder behaves the same before and after a restart.
 */
import * as Effect from "effect/Effect";

import type { CodexHomeLayout } from "../provider/Drivers/CodexHomeLayout.ts";

/** Path -> how many running instances keep it (an instance's next copy starts before the old closes). */
const kept = new Map<string, number>();

/** Keep the shadow home at `effectiveHomePath` for the life of the current scope. */
export const keep = (effectiveHomePath: string) =>
  Effect.acquireRelease(
    Effect.sync(() => {
      kept.set(effectiveHomePath, (kept.get(effectiveHomePath) ?? 0) + 1);
    }),
    () =>
      Effect.sync(() => {
        const count = (kept.get(effectiveHomePath) ?? 0) - 1;
        if (count > 0) kept.set(effectiveHomePath, count);
        else kept.delete(effectiveHomePath);
      }),
  );

/** `materializeCodexShadowHome`'s default: whether this shadow home keeps its local entries. */
export const keepsLocalEntries = (layout: CodexHomeLayout): boolean =>
  layout.mode === "authOverlay" &&
  layout.effectiveHomePath !== undefined &&
  (kept.get(layout.effectiveHomePath) ?? 0) > 0;
