/**
 * Fork: a save of `accountThreadRules` also drops the rule of every thread that no longer exists
 * (deleted, or never in this server's store), so rules of gone threads do not fill the cap.
 * Archived threads keep their rule. Nothing reads a gone thread's rule, so dropping it changes no
 * handoff. A save that leaves `accountThreadRules` out drops nothing.
 */
import type { ServerSettingsPatch, ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ServerSettings from "../serverSettings.ts";

/** The `null` entries that drop the rule of each thread in `rules` that is not live. */
function goneThreadRuleRemovals(
  rules: { readonly [threadId: string]: unknown },
  isLive: (threadId: string) => boolean,
): { readonly [threadId: string]: null } {
  return Object.fromEntries(
    Object.keys(rules)
      .filter((threadId) => !isLive(threadId))
      .map((threadId) => [threadId, null]),
  );
}

/**
 * `patch` with the rules of gone threads dropped. The patch's own entries win, so a rule saved for a
 * thread is never removed by this. When the thread lookup fails, the patch is saved as it was.
 */
export const withGoneThreadRulesDropped = Effect.fn("accountThreadRulesPrune.withGoneDropped")(
  function* <Patch extends Pick<ServerSettingsPatch, "accountThreadRules">>(patch: Patch) {
    const saved = patch.accountThreadRules;
    if (saved === undefined) return patch;
    const settings = yield* ServerSettings.ServerSettingsService;
    // The server's /ws route always has the store; a test harness without one prunes nothing.
    const store = yield* Effect.serviceOption(ProjectionStore.ProjectionStoreV2);
    if (Option.isNone(store)) return patch;
    const projections = store.value;
    const current = (yield* settings.getSettings).accountThreadRules;
    const others = Object.keys(current).filter((threadId) => !Object.hasOwn(saved, threadId));
    if (others.length === 0) return patch;
    const live = yield* projections
      .getThreadTitles(others as ReadonlyArray<ThreadId>)
      .pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning(
            "settings: could not look up threads to drop rules of deleted threads",
            cause,
          ).pipe(Effect.as(undefined)),
        ),
      );
    if (live === undefined) return patch;
    const removals = goneThreadRuleRemovals(
      Object.fromEntries(others.map((threadId) => [threadId, current[threadId]])),
      (threadId) => Object.hasOwn(live, threadId),
    );
    if (Object.keys(removals).length === 0) return patch;
    return { ...patch, accountThreadRules: { ...removals, ...saved } } as Patch;
  },
);
