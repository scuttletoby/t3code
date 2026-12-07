/**
 * Fork: whether a head's green `fork-ci-result` is from a full run. A pull request's own run may test only the tooling
 * its change reaches and still end green; the check's `tooling tests` notice says `all` only when the run tested the
 * head with every tooling test. The same rule as `full_run_problem` in fork-kit/review/lib/review_merge.py.
 */
import * as Effect from "effect/Effect";

import type { HeadCheckRun } from "./lensArmRerun.ts";
import type { LensReadError } from "./lensStartRun.ts";

/** A config that does not require this check asks for no full run. */
const FULL_RUN_CHECK = "fork-ci-result";
const WORKFLOW = "fork-tests.yml";
const NOTICE = "tooling tests";

/** An annotation of a check run, from `GET repos/<repo>/check-runs/<id>/annotations`. */
export interface CheckRunNote {
  readonly title: string | null;
  readonly message: string | null;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** null: not that answer's shape. */
export function parseCheckRunNotes(answer: unknown): ReadonlyArray<CheckRunNote> | null {
  if (!Array.isArray(answer) || !answer.every(isRecord)) return null;
  return answer.map((note) => ({
    title: typeof note.title === "string" ? note.title : null,
    message: typeof note.message === "string" ? note.message : null,
  }));
}

export interface FullRunWorld {
  readonly headCheckRuns: (
    sha: string,
    name: string,
  ) => Effect.Effect<ReadonlyArray<HeadCheckRun>, LensReadError>;
  readonly checkRunNotes: (id: number) => Effect.Effect<ReadonlyArray<CheckRunNote>, LensReadError>;
}

/**
 * null: the check is green on `head` and one of its runs had every tooling test, or the config does not require it;
 * else why not, with how to start a full run. Newest first: an older full run counts while every newer one is green
 * too (a partial run that ends later takes no proof away).
 */
export const fullRunProblem = Effect.fn("lensArm.fullRun")(function* (
  world: FullRunWorld,
  args: {
    readonly repo: string;
    readonly pr: number;
    readonly head: string;
    readonly requiredChecks: ReadonlyArray<string>;
  },
) {
  if (!args.requiredChecks.includes(FULL_RUN_CHECK)) return null;
  const { repo, pr, head } = args;
  const at = head.slice(0, 7);
  const start =
    `start a full run and call lens_arm again when it is green: gh workflow run ${WORKFLOW} --repo ${repo} --ref ` +
    `"$(gh pr view ${pr} --repo ${repo} --json headRefName -q .headRefName)" -f ref=${head} -f head=true`;
  const runs = [...(yield* world.headCheckRuns(head, FULL_RUN_CHECK))].sort((a, b) => b.id - a.id);
  let newest: string | null = null;
  for (const run of runs) {
    const state = run.status === "completed" ? run.conclusion : run.status;
    if (state !== "success") {
      return newest ?? `${FULL_RUN_CHECK} on ${at} is ${state}, not green: wait for it, or fix it`;
    }
    if (run.app !== "github-actions") {
      return newest ?? `${FULL_RUN_CHECK} on ${at} is not by GitHub Actions`;
    }
    const scopes = (yield* world.checkRunNotes(run.id))
      .filter((note) => note.title === NOTICE)
      .map((note) => note.message);
    if (scopes.length > 0 && scopes.every((scope) => scope === "all")) return null;
    newest ??=
      scopes.length > 0
        ? `the green ${FULL_RUN_CHECK} on ${at} ran only some tooling tests: ${start}`
        : `the green ${FULL_RUN_CHECK} on ${at} has no \`${NOTICE}\` notice (it is from before full runs were ` +
          `marked): merge the base branch into the pull request if its ${WORKFLOW} posts none, then ${start}`;
  }
  return newest ?? `${at} has no ${FULL_RUN_CHECK} run: ${start}`;
});
