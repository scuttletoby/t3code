/**
 * Fork: one `lens_arm` call (review rules T5, part 2) over the reads and writes its server gives it
 * (lensStartServer.ts). It reads the pull request, the config at its base and the login T3 posts as, and plans with
 * lensArm.ts. A planned override is posted once, the posts are read back and planned again, and auto-merge is turned
 * on only from that second plan, pinned to its head (`--match-head-commit`). It never arms from the gate's verdict.
 */
import type { EffectiveReviewRules } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import { planLensArm, type LensArmCode, type LensArmPlan, type MergeMethod } from "./lensArm.ts";
import { sameLogin } from "./lensStart.ts";
import {
  LensReadError,
  lensPosts,
  parseQueueConfig,
  type PullRead,
  type QueueConfig,
} from "./lensStartRun.ts";

export const LENS_ARM_TOOL = "lens_arm";

/** What turning on auto-merge answered: on, or GitHub's refusal. */
export type AutoMergeAnswer =
  | { readonly type: "on" }
  | { readonly type: "refused"; readonly reason: string };

export interface LensArmWorld {
  readonly rules: EffectiveReviewRules;
  /** owner/name of the calling thread's project; null: it has none. */
  readonly repo: string | null;
  readonly readPull: (number: number) => Effect.Effect<PullRead | null, LensReadError>;
  /** A file's text at a ref; null: there is no such file. */
  readonly readFile: (ref: string, path: string) => Effect.Effect<string | null, LensReadError>;
  readonly readChanges: (
    base: string,
    head: string,
  ) => Effect.Effect<ReadonlyArray<ReadonlyArray<string>>, LensReadError>;
  /** The calling thread is a lens child lens_start started: it never arms the pull request it reviews. */
  readonly callerIsLensChild: Effect.Effect<boolean>;
  /** The GitHub login T3's posts go up as (`gh api user`); null: not known. */
  readonly poster: Effect.Effect<string | null, LensReadError>;
  /** Posts one new issue comment; its URL, or null when GitHub gave none. */
  readonly postComment: (pr: number, body: string) => Effect.Effect<string | null, LensReadError>;
  /** `gh pr merge <pr> --auto --<method> --match-head-commit <head>`. */
  readonly autoMerge: (args: {
    readonly pr: number;
    readonly head: string;
    readonly method: MergeMethod;
  }) => Effect.Effect<AutoMergeAnswer, LensReadError>;
}

export interface LensArmRequest {
  readonly pr: number;
  /** The head the caller expects; another is refused. */
  readonly head?: string | undefined;
  /** Why an override may vouch for a head no lens read yet; absent: no override. */
  readonly why?: string | undefined;
}

/** Refusals of the run itself, on top of the plan's. */
export type LensArmRunCode =
  | LensArmCode
  /** The project has no GitHub repository. */
  | "repo"
  /** T3's own override is on the pull request, but the gate does not count it. */
  | "notCounted";

export interface LensArmResult {
  readonly pr: number;
  readonly head: string | null;
  /** armed: auto-merge is on for `head`; refused: nothing armed, try nothing again as is; failed: try again. */
  readonly state: "armed" | "refused" | "failed";
  readonly code: LensArmRunCode | null;
  /** The override T3 posted in this call or an earlier one; null: none was needed. */
  readonly override: { readonly url: string | null; readonly postedNow: boolean } | null;
  readonly mergeMethod: MergeMethod | null;
  readonly round: number | null;
  readonly notes: ReadonlyArray<string>;
  readonly next: string;
}

const short = (sha: string) => sha.slice(0, 7);

/** What one plan needs, read from GitHub and the base. */
interface ArmRead {
  readonly pull: PullRead | null;
  readonly config: QueueConfig | null;
  readonly changes: ReadonlyArray<ReadonlyArray<string>>;
  /** Why the base cannot be used; null: it can. */
  readonly baseProblem: string | null;
}

const readArm = Effect.fn("lensArm.read")(function* (world: LensArmWorld, pr: number) {
  const pull = yield* world.readPull(pr);
  if (pull === null || pull.state !== "open") {
    return { pull, config: null, changes: [], baseProblem: null } satisfies ArmRead;
  }
  const rules = world.rules;
  if (rules.preset === "off") {
    return {
      pull,
      config: null,
      changes: [],
      baseProblem: "review rules are off",
    } satisfies ArmRead;
  }
  const text = yield* world.readFile(pull.base, rules.configPath);
  if (text === null) {
    return {
      pull,
      config: null,
      changes: [],
      baseProblem: `the base ${pull.base} has no ${rules.configPath} (Settings: review rules, configPath)`,
    } satisfies ArmRead;
  }
  const config = parseQueueConfig(text);
  if (typeof config === "string") {
    return {
      pull,
      config: null,
      changes: [],
      baseProblem: `${rules.configPath} at ${pull.base} cannot be read: ${config}`,
    } satisfies ArmRead;
  }
  const changes = yield* world.readChanges(pull.base, pull.head.toLowerCase());
  return { pull, config, changes, baseProblem: null } satisfies ArmRead;
});

/** lensArm.ts's plan of what was read. */
function planOf(
  world: LensArmWorld,
  repo: string,
  request: LensArmRequest,
  read: ArmRead,
  poster: string | null,
): LensArmPlan {
  const { pull, config } = read;
  const enforce = config?.review?.mode === "enforce";
  return planLensArm({
    rules: world.rules,
    repo,
    // No config read: the plan refuses on the pull request or the base before it reads the prefix.
    overridePrefix: config?.overridePrefix ?? "override for head",
    poster,
    pr: {
      number: request.pr,
      ...(request.head === undefined ? {} : { head: request.head }),
      ...(request.why === undefined ? {} : { why: request.why }),
    },
    pull:
      pull === null
        ? undefined
        : {
            number: pull.number,
            state: pull.state,
            // Not read: read as a draft, which is never armed.
            draft: pull.draft !== false,
            head: pull.head.toLowerCase(),
            base: pull.base,
            changes: read.changes,
            posts: config === null ? [] : lensPosts(pull.posts, config),
          },
    base:
      config === null
        ? undefined
        : {
            review: config.review,
            prompts: {},
            // As lens_start: T3 does not read the gate caller's required-lenses input, so only in enforce (where the
            // config's path rules name the lenses) is it known to be empty; in shadow it is not read, and refused.
            requiredLenses: enforce ? [] : null,
            mergeMethod: config.mergeMethod,
          },
  });
}

/**
 * T3's own override for the head on the pull request (`<prefix> <head>:`, any why), if there is one: posted by an
 * earlier call, or by this one before its answer was lost.
 */
const ownOverride = (pull: PullRead, poster: string, lead: string) =>
  pull.posts.find(
    (post) => sameLogin(post.login ?? undefined, poster) && post.body.startsWith(lead),
  );

/** One `lens_arm` call. A read problem is `failed` (try again), never a partial arm. */
export const runLensArm = Effect.fn("lensArm.run")(function* (
  world: LensArmWorld,
  request: LensArmRequest,
) {
  const result = (
    state: LensArmResult["state"],
    rest: Partial<LensArmResult> & { readonly next: string },
  ): LensArmResult => ({
    pr: request.pr,
    head: null,
    state,
    code: null,
    override: null,
    mergeMethod: null,
    round: null,
    notes: [],
    ...rest,
  });
  const refusedPlan = (
    plan: Extract<LensArmPlan, { kind: "refused" }>,
    override: LensArmResult["override"],
    head: string | null,
  ) =>
    result("refused", {
      head,
      code: plan.code,
      override,
      next:
        `Nothing armed: ${plan.reason}.` +
        (override === null
          ? ""
          : ` T3's override is on the pull request (${override.url ?? "?"}).`),
    });

  if (world.rules.preset === "off") {
    return result("refused", {
      code: "off",
      next: "Nothing armed: review rules are off for this project (Settings: review rules).",
    });
  }
  if (world.repo === null) {
    return result("refused", {
      code: "repo",
      next: "Nothing armed: this thread's project has no GitHub repository lens_arm can read.",
    });
  }
  if (yield* world.callerIsLensChild) {
    return result("refused", {
      code: "call",
      next: "Nothing armed: a lens child never arms a pull request; report your findings with lens_report.",
    });
  }
  const repo = world.repo;
  return yield* Effect.gen(function* () {
    const poster = yield* world.poster;
    const read = yield* readArm(world, request.pr);
    if (read.baseProblem !== null) {
      return result("refused", {
        head: read.pull?.head.toLowerCase() ?? null,
        code: "base",
        next: `Nothing armed: ${read.baseProblem}.`,
      });
    }
    const first = planOf(world, repo, request, read, poster);
    if (first.kind === "refused") {
      return refusedPlan(first, null, read.pull?.head.toLowerCase() ?? null);
    }
    let override: LensArmResult["override"] = null;
    let plan = first;
    if (first.override !== null) {
      // poster is a login here: the plan refuses an unknown one.
      const login = poster!;
      const lead = `${read.config!.overridePrefix} ${first.head}:`;
      const earlier = ownOverride(read.pull!, login, lead);
      if (earlier !== undefined) {
        // Posted by an earlier call, and the gate still does not count it: a second one would not count either.
        return result("refused", {
          head: first.head,
          code: "notCounted",
          override: { url: earlier.url, postedNow: false },
          next:
            `Nothing armed: T3's override for ${short(first.head)} is on the pull request (${earlier.url ?? "?"}), ` +
            "but the gate does not count it (its author association is not the config's " +
            "`override.author_association`, or it was edited or hidden). Nothing new was posted: a person " +
            "writes the override, or the lenses read this head (lens_start).",
        });
      }
      const url = yield* world.postComment(request.pr, first.override);
      override = { url, postedNow: true };
      // Read back and planned again: armed only from what GitHub holds now, pinned to the head planned first.
      const again = yield* readArm(world, request.pr);
      if (again.pull !== null && ownOverride(again.pull, login, lead) === undefined) {
        return result("failed", {
          head: first.head,
          override,
          next:
            `T3 posted its override (${url ?? "?"}) but GitHub does not list it yet. Call lens_arm again with ` +
            "the same pr, head and why: the override is found, not posted twice.",
        });
      }
      if (again.baseProblem !== null) {
        return result("refused", {
          head: first.head,
          code: "base",
          override,
          next: `Nothing armed: ${again.baseProblem}. T3's override is on the pull request (${url ?? "?"}).`,
        });
      }
      const second = planOf(world, repo, { ...request, head: first.head }, again, poster);
      if (second.kind === "refused") return refusedPlan(second, override, first.head);
      if (second.override !== null) {
        return result("refused", {
          head: first.head,
          code: "notCounted",
          override,
          next:
            `Nothing armed: T3 posted its override (${url ?? "?"}), but the gate does not count it (its author ` +
            "association is not the config's `override.author_association`). Call lens_arm again only after a " +
            "person writes the override or the lenses read this head: nothing more is posted.",
        });
      }
      plan = second;
    }
    const answer = yield* world.autoMerge({
      pr: request.pr,
      head: plan.head,
      method: plan.mergeMethod,
    });
    if (answer.type === "refused") {
      return result("failed", {
        head: plan.head,
        override,
        mergeMethod: plan.mergeMethod,
        round: plan.round,
        notes: plan.notes,
        next:
          `GitHub did not turn on auto-merge for ${short(plan.head)}: ${answer.reason}. ` +
          (override === null
            ? ""
            : `T3's override is on the pull request (${override.url ?? "?"}). `) +
          "Call lens_arm again once that is fixed: an override already posted is not posted twice.",
      });
    }
    return result("armed", {
      head: plan.head,
      override,
      mergeMethod: plan.mergeMethod,
      round: plan.round,
      notes: plan.notes,
      next:
        `Auto-merge (${plan.mergeMethod}) is on for #${request.pr}, pinned to ${short(plan.head)}: GitHub merges ` +
        "it when the required checks pass, and a new push turns it off. Wait on the pull request, not on this call.",
    });
  }).pipe(
    Effect.catchTags({
      LensReadError: (error: LensReadError) =>
        Effect.succeed(
          result("failed", {
            next:
              `Nothing armed: ${error.message}. Call lens_arm again: an override already posted is found, ` +
              "not posted twice.",
          }),
        ),
    }),
  );
});
