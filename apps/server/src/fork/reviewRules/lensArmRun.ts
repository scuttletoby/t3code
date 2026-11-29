/**
 * Fork: one `lens_arm` call (review rules T5, part 2) over its server's reads and writes (lensStartServer.ts): plan
 * (lensArm.ts), post T3's override once, read back, plan again, and arm only from that second plan. A later push leaves
 * auto-merge on, so it arms only where the base requires the gate check: that check holds a later head. Threads another
 * agent drives, and posters the gate reads as a person or a bot, are refused.
 */
import {
  isDelegatedAppThread,
  type EffectiveReviewRules,
  type OrchestrationV2ThreadShell,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import { planLensArm, type LensArmCode, type LensArmPlan, type MergeMethod } from "./lensArm.ts";
import type { PostedOverrides } from "./lensArmOverrides.ts";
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

/** The comment T3 posted: its REST id and GraphQL node id (to hide it), and its URL; null: GitHub gave none. */
export interface PostedComment {
  readonly id: number | null;
  readonly nodeId: string | null;
  readonly url: string | null;
}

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
  /**
   * The calling thread is one another agent drives (a sub-agent, a lens, a task delegated from a linked environment,
   * a workflow step), read from that thread's own record: it never arms a pull request.
   */
  readonly callerDelegated: Effect.Effect<boolean>;
  /** The GitHub login T3's posts go up as (`gh api user`); null: not known. */
  readonly poster: Effect.Effect<string | null, LensReadError>;
  /** The check names GitHub requires on a branch (its rulesets and branch protection). */
  readonly requiredChecks: (branch: string) => Effect.Effect<ReadonlyArray<string>, LensReadError>;
  /** Posts one new issue comment. */
  readonly postComment: (pr: number, body: string) => Effect.Effect<PostedComment, LensReadError>;
  /** Whether an issue comment is still on GitHub (asked by its id, not from the listed posts). */
  readonly commentExists: (id: number) => Effect.Effect<boolean, LensReadError>;
  /** Hides (minimizes, as outdated) a comment: the gate counts no hidden post. */
  readonly hideComment: (nodeId: string) => Effect.Effect<void, LensReadError>;
  /** The overrides T3 posted (lensArmOverrides.ts). */
  readonly postedOverrides: PostedOverrides;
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
  | "notCounted"
  /** T3's own override for the head was deleted: taken back, never posted again. */
  | "withdrawn"
  /** T3 posts as a login whose override the gate would read as a person's, or never reads (bot_logins). */
  | "poster"
  /** GitHub does not require the config's head check on the base: nothing would hold a later push. */
  | "gate";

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

/**
 * Whether another agent drives a thread, read from its own record: a sub-agent (delegate_task's or a provider's, a
 * lens's own too), a task delegated from a linked environment, or a workflow run's agent step. Such a thread never
 * arms a pull request: a lens could otherwise vouch for the head it reviews.
 */
export const drivenByAnotherAgent = (
  shell: Pick<OrchestrationV2ThreadShell, "lineage" | "delegatedFrom">,
): boolean => isDelegatedAppThread(shell) || shell.lineage.workflowStep === true;

const isRecordOf = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/**
 * The check names GitHub requires on a branch, from `GET rules/branches/<branch>` (the rulesets' required status
 * checks) and `GET branches/<branch>` (classic protection's contexts and checks). An answer of another shape names
 * none, so nothing is armed on it.
 */
export function requiredCheckNames(rules: unknown, branch: unknown): ReadonlyArray<string> {
  const names = new Set<string>();
  for (const rule of Array.isArray(rules) ? rules : []) {
    if (!isRecordOf(rule) || rule.type !== "required_status_checks") continue;
    const parameters = isRecordOf(rule.parameters) ? rule.parameters : {};
    for (const check of Array.isArray(parameters.required_status_checks)
      ? parameters.required_status_checks
      : []) {
      if (isRecordOf(check) && typeof check.context === "string") names.add(check.context);
    }
  }
  const protection = isRecordOf(branch) && isRecordOf(branch.protection) ? branch.protection : {};
  const classic = isRecordOf(protection.required_status_checks)
    ? protection.required_status_checks
    : {};
  if (classic.enforcement_level !== "off") {
    for (const context of Array.isArray(classic.contexts) ? classic.contexts : []) {
      if (typeof context === "string") names.add(context);
    }
    for (const check of Array.isArray(classic.checks) ? classic.checks : []) {
      if (isRecordOf(check) && typeof check.context === "string") names.add(check.context);
    }
  }
  return [...names];
}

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
 * T3's own override for the head on the pull request (`<prefix> <head>:`, any why), if GitHub lists it: posted by an
 * earlier call, or by this one before its answer was lost.
 */
const ownOverride = (pull: PullRead, poster: string, lead: string) =>
  pull.posts.find(
    (post) => sameLogin(post.login ?? undefined, poster) && post.body.startsWith(lead),
  );

/**
 * Why T3 may not post an override as `poster`; null: it may. T3 never authors a person's override: one by a login
 * `review.override_authors` lists clears findings and carries to later heads of the same change (head_check), and a
 * login of `bot_logins` is never read, so its override would be a comment that counts for nothing.
 */
function posterProblem(config: QueueConfig, poster: string): string | null {
  if (config.botLogins.some((login) => sameLogin(login, poster))) {
    return (
      `T3 posts as ${poster}, which the config's \`bot_logins\` lists, and the gate reads no post of it: an ` +
      "override T3 posted would never count"
    );
  }
  if ((config.review?.override_authors ?? []).some((login) => sameLogin(login, poster))) {
    return (
      `T3 posts as ${poster}, which \`review.override_authors\` lists, so the gate would read T3's override as ` +
      "that person's and clear findings no person cleared. T3 never posts a person's override: that person " +
      "writes it, or the lenses read this head (lens_start)"
    );
  }
  return null;
}

/**
 * Why the base's rules would not hold a later head; null: they do. GitHub keeps auto-merge on after a push by anyone
 * with write access, also when it was armed with `--match-head-commit` (pr-queue README, issue 924), so once armed,
 * only the head check GitHub requires keeps a later head no lens read from merging.
 */
const gateProblem = Effect.fn("lensArm.gate")(function* (
  world: LensArmWorld,
  config: QueueConfig,
  base: string,
) {
  const required = yield* world.requiredChecks(base);
  return required.includes(config.headCheck)
    ? null
    : `GitHub does not require \`${config.headCheck}\` (the config's \`head_check\`) on ${base}. GitHub keeps ` +
        "auto-merge on after a later push by anyone with write access, and only that required check holds a " +
        "head no lens read, so T3 arms nothing until a ruleset of the base requires it";
});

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
      next: `Nothing armed: ${plan.reason}.`,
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
  if (yield* world.callerDelegated) {
    return result("refused", {
      code: "call",
      next:
        "Nothing armed: another agent drives this thread (a sub-agent, a lens, a task delegated from a linked " +
        "environment or a workflow step), and such a thread never arms a pull request or posts an override. " +
        "Report to the thread that started you (a lens: lens_report).",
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
    // The plan arms only an open pull request it read with its config.
    const config = read.config!;
    const gate = yield* gateProblem(world, config, read.pull!.base);
    if (gate !== null) {
      return result("refused", { head: first.head, code: "gate", next: `Nothing armed: ${gate}.` });
    }
    let override: LensArmResult["override"] = null;
    let plan = first;
    if (first.override !== null) {
      // poster is a login here: the plan refuses an unknown one.
      const login = poster!;
      const problem = posterProblem(config, login);
      if (problem !== null) {
        return result("refused", {
          head: first.head,
          code: "poster",
          next: `Nothing armed and nothing posted: ${problem}.`,
        });
      }
      const lead = `${config.overridePrefix} ${first.head}:`;
      const earlier = ownOverride(read.pull!, login, lead);
      if (earlier !== undefined) {
        // Posted by an earlier call, and the gate still does not count it: a second one would not count either.
        return result("refused", {
          head: first.head,
          code: "notCounted",
          override: { url: earlier.url, postedNow: false },
          next:
            `Nothing armed: T3's override for ${short(first.head)} is on the pull request (${earlier.url ?? "?"}), ` +
            "but it does not let this head through: its author association is not the config's " +
            "`override.author_association`, it was edited or hidden, or a lens posted after it. Nothing new was " +
            "posted: a person writes the override, or the lenses read this head (lens_start).",
        });
      }
      const key = { repo, pr: request.pr, head: first.head };
      const stored = yield* world.postedOverrides.find(key);
      if (stored !== null) {
        // T3 posted it, and GitHub does not list it: asked by its id, it was deleted, or it is not listed yet.
        if (!(yield* world.commentExists(stored.commentId))) {
          return result("refused", {
            head: first.head,
            code: "withdrawn",
            override: { url: stored.url, postedNow: false },
            next:
              `Nothing armed: T3's override for ${short(first.head)} (${stored.url ?? "?"}) was deleted, which ` +
              "takes it back as hiding or editing it does. T3 posts none again for this head: a person writes the " +
              "override, or the lenses read this head (lens_start).",
          });
        }
        return result("failed", {
          head: first.head,
          override: { url: stored.url, postedNow: false },
          next:
            `T3's override (${stored.url ?? "?"}) is on GitHub, which does not list it yet. Call lens_arm again ` +
            "with the same pr, head and why: it is not posted twice.",
        });
      }
      const posted = yield* world.postComment(request.pr, first.override);
      if (posted.id !== null) {
        yield* world.postedOverrides.add({
          ...key,
          commentId: posted.id,
          url: posted.url,
          postedAt: DateTime.formatIso(yield* DateTime.now),
        });
      }
      override = { url: posted.url, postedNow: true };
      /**
       * Posted, then not armed from it: hidden again, since the gate counts no hidden post, so it can never let
       * through the head this call refused (a lens may have posted in between). A repeat finds it, hidden, and
       * posts none again.
       */
      const withdraw = (code: LensArmRunCode, reason: string) =>
        (posted.nodeId === null
          ? Effect.succeed(false)
          : world.hideComment(posted.nodeId).pipe(
              Effect.as(true),
              Effect.orElseSucceed(() => false),
            )
        ).pipe(
          Effect.map((hidden) =>
            hidden
              ? result("refused", {
                  head: first.head,
                  code,
                  override,
                  next: `Nothing armed: ${reason}. T3 hid the override it had just posted (${posted.url ?? "?"}).`,
                })
              : result("failed", {
                  head: first.head,
                  code,
                  override,
                  next:
                    `Nothing armed: ${reason}. T3 posted its override (${posted.url ?? "?"}) and could not hide it ` +
                    "again: hide it on GitHub (Hide, Outdated) so the gate never counts it.",
                }),
          ),
        );
      // Read back and planned again: armed only from what GitHub holds now, pinned to the head planned first.
      const again = yield* readArm(world, request.pr);
      if (again.pull !== null && ownOverride(again.pull, login, lead) === undefined) {
        return result("failed", {
          head: first.head,
          override,
          next:
            `T3 posted its override (${posted.url ?? "?"}) but GitHub does not list it yet. Call lens_arm again ` +
            "with the same pr, head and why: it is not posted twice.",
        });
      }
      if (again.baseProblem !== null) return yield* withdraw("base", again.baseProblem);
      const second = planOf(world, repo, { ...request, head: first.head }, again, poster);
      if (second.kind === "refused") return yield* withdraw(second.code, second.reason);
      if (second.override !== null) {
        return yield* withdraw(
          "notCounted",
          "the gate does not count T3's override (its author association is not the config's " +
            "`override.author_association`); a person writes the override, or the lenses read this head",
        );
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
        `Auto-merge (${plan.mergeMethod}) is on for #${request.pr}, armed at ${short(plan.head)}: GitHub merges ` +
        `it when the required checks pass. A later push leaves auto-merge on; the required ${config.headCheck} ` +
        "holds that head until its lenses read it. Wait on the pull request, not on this call.",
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
