/**
 * Fork: the shadow homes ForkCodexHome.config set up, by path. Every materialize of one (the
 * driver's and the adapter's, each from its own layout) keeps the files Codex wrote there.
 */
import type { CodexHomeLayout } from "../provider/Drivers/CodexHomeLayout.ts";

const kept = new Set<string>();

export const keep = (effectiveHomePath: string): void => {
  kept.add(effectiveHomePath);
};

/** `materializeCodexShadowHome`'s default: whether this shadow home keeps its local entries. */
export const keepsLocalEntries = (layout: CodexHomeLayout): boolean =>
  layout.mode === "authOverlay" &&
  layout.effectiveHomePath !== undefined &&
  kept.has(layout.effectiveHomePath);
