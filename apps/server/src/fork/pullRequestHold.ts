/**
 * Fork (issue 3058): keeps each project's pull request hold rule (`projectSettingsOverrides.<id>.pullRequestHold`)
 * available to upstream's pull request watch evaluator without adding seam lines to upstream files,
 * and suppresses failed-check wakes while a pull request is on hold on purpose.
 */
import {
  effectivePullRequestHold,
  isPullRequestHeldOnPurpose,
  type EffectivePullRequestHold,
  type ServerSettings,
} from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import {
  PULL_REQUEST_WATCH_WAKE_LIMIT,
  type evaluatePullRequestWatch,
} from "../orchestration-v2/pullRequestWatch.ts";
import { ServerSettingsService } from "../serverSettings.ts";

/** Map of project id to active pull request hold rule, from server settings. */
export function holdsFromSettings(
  settings: Pick<ServerSettings, "projectSettingsOverrides">,
): Map<string, EffectivePullRequestHold> {
  const holds = new Map<string, EffectivePullRequestHold>();
  for (const [projectId, overrides] of Object.entries(settings.projectSettingsOverrides)) {
    const hold = effectivePullRequestHold(overrides?.pullRequestHold);
    if (hold !== undefined) holds.set(projectId, hold);
  }
  return holds;
}

let currentHolds: ReadonlyMap<string, EffectivePullRequestHold> = new Map();

export function currentPullRequestHoldOf(
  projectId: string | undefined,
): EffectivePullRequestHold | undefined {
  return projectId === undefined ? undefined : currentHolds.get(projectId);
}

function setPullRequestHolds(holds: ReadonlyMap<string, EffectivePullRequestHold>): void {
  currentHolds = holds;
}

type WatchDetailWithHold = Parameters<typeof evaluatePullRequestWatch>[1] & {
  readonly state?: "open" | "closed" | "merged" | undefined;
  readonly projectId?: string | undefined;
  readonly labels?: ReadonlyArray<{ readonly name: string }> | undefined;
};

/**
 * Wraps `evaluatePullRequestWatch`: while an open pull request carries one of its project's skip
 * labels and its only failed check is the project's hold check (cancelled checks do not count as
 * failures here), suppress `checks-failed` / `checks-finished` wakes and do not record those
 * checks as already-reported failures so removing the label wakes on the next look.
 */
export const withPullRequestHold =
  (
    evaluate: typeof evaluatePullRequestWatch,
    holdOf: (projectId: string | undefined) => EffectivePullRequestHold | undefined,
  ): typeof evaluatePullRequestWatch =>
  (watch, detail, remarks, now) => {
    const full = detail as WatchDetailWithHold;
    if (full.state !== undefined && full.state !== "open") {
      return evaluate(watch, detail, remarks, now);
    }
    const hold = holdOf(full.projectId);
    const failedChecks = detail.checks
      .filter((check) => check.placeholder !== true && check.status === "failure")
      .map((check) => check.name);
    const prLabels = full.labels?.map((label) => label.name);
    if (!isPullRequestHeldOnPurpose({ hold, prLabels, failedChecks })) {
      return evaluate(watch, detail, remarks, now);
    }
    const report = evaluate(watch, detail, remarks, now);
    const changes = report.changes.filter(
      (change) => change.kind !== "checks-failed" && change.kind !== "checks-finished",
    );
    const headSha = detail.headSha ?? watch.headSha;
    const headMoved = watch.headSha !== null && headSha !== watch.headSha;
    const commentsOnly = changes.length > 0 && changes.every((change) => change.kind === "remarks");
    const progress = headMoved || (changes.length > 0 && !commentsOnly);
    const wakes = (progress ? 0 : watch.wakes) + (commentsOnly ? 1 : 0);
    return {
      changes,
      currentFailures: [],
      next: {
        ...report.next,
        failedChecks: [],
        owedChecks: [],
        wakes,
      },
      exhausted: commentsOnly && wakes >= PULL_REQUEST_WATCH_WAKE_LIMIT,
    };
  };

/** Mirrors `projectSettingsOverrides.<id>.pullRequestHold` from ServerSettingsService for watch evaluation. */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    const settings = yield* ServerSettingsService;
    const initial = yield* settings.getSettings.pipe(Effect.orElseSucceed(() => undefined));
    if (initial !== undefined) setPullRequestHolds(holdsFromSettings(initial));
    yield* Effect.addFinalizer(() => Effect.sync(() => setPullRequestHolds(new Map())));
    yield* settings.subscribeChanges.pipe(
      Effect.flatMap(
        Stream.runForEach((current) =>
          Effect.sync(() => setPullRequestHolds(holdsFromSettings(current))),
        ),
      ),
      Effect.forkScoped,
    );
  }),
);
