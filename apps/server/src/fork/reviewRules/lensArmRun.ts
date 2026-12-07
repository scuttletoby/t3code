/**
 * Fork: one `lens_arm` call (review rules T5 part 2): plan, post T3's override once, read back, plan again, arm only
 * from that second plan, and only where a required head check binds T3's login. A plan that refuses a head, or a post
 * T3 cannot confirm, hides T3's own override for it; a failed hide is `failed`, retried by the next refusal. Once
 * armed, the head check's red runs on that head are re-run (T5 part 3, lensArmRerun.ts).
 */
import {
  isDelegatedAppThread,
  type EffectiveReviewRules,
  type OrchestrationV2ThreadShell,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";

import {
  planLensArm,
  type LensArmCode,
  type LensArmInput,
  type LensArmPlan,
  type MergeMethod,
} from "./lensArm.ts";
import { fullRunProblem, type FullRunWorld } from "./fullRun.ts";
import type { LensArmRecordError, PostedOverrides } from "./lensArmOverrides.ts";
import {
  ARM_CALL_BUDGET,
  headChecksSentence,
  rerunRedHeadChecks,
  type HeadCheckWorld,
  type HeadChecksDone,
} from "./lensArmRerun.ts";
import { type NoLensRepo, noLensRepoMessage } from "./lensRepo.ts";
import { sameLogin } from "./lensStart.ts";
import { planRoundStep, roundCiOf } from "./roundStep.ts";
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

export interface LensArmWorld extends HeadCheckWorld, FullRunWorld {
  readonly rules: EffectiveReviewRules;
  /** owner/name of the calling thread's project; null: it has none. */
  readonly repo: string | null;
  /** With `repo` null: why (the lookup's answer, for the refusal). */
  readonly noRepo?: NoLensRepo;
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
  /** The check names GitHub requires on a branch (its rulesets and branch protection), by whom they bind. */
  readonly requiredChecks: (branch: string) => Effect.Effect<RequiredChecks, LensReadError>;
  /** Posts one new issue comment. */
  readonly postComment: (pr: number, body: string) => Effect.Effect<PostedComment, LensReadError>;
  /**
   * An issue comment asked by its id, not from the listed posts: its GraphQL node id (null: GitHub gave none); null:
   * it is not on GitHub any more (deleted).
   */
  readonly readComment: (
    id: number,
  ) => Effect.Effect<{ readonly nodeId: string | null } | null, LensReadError>;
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
  /**
   * Runs the arm itself (every read, post and merge up to `armed`) one call at a time with lens_report's posts; the
   * re-run step after it holds nothing, so its waits never hold up a lens_report. Absent: as is.
   */
  readonly exclusive?: <A, E, R>(effect: Effect.Effect<A, E, R>) => Effect.Effect<A, E, R>;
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
  /** GitHub does not require the config's head check on the base, or T3's login may bypass it. */
  | "gate"
  /** The config requires fork-ci-result, and no green run of it on the head had every tooling test (fullRun.ts). */
  | "fullRun"
  /** T3 posted its override and could not read it back: hidden again, never armed from. */
  | "unconfirmed"
  /** The record of the overrides T3 posted cannot be read: a person moves it aside. */
  | "record";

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
  /** Armed: the head check's red runs on the head that T3 re-ran, and what it left; null: not armed. */
  readonly headChecks: HeadChecksDone | null;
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

/** The required checks of a branch: those that bind T3's login, and those it may bypass (so do not hold it). */
export interface RequiredChecks {
  readonly binding: ReadonlyArray<string>;
  readonly bypassable: ReadonlyArray<string>;
}

/**
 * Required checks from `rules/branches/<b>`, `rulesets/<id>` (by id) and `branches/<b>`. T3 arms as an admin login:
 * a ruleset check binds it only with `current_user_can_bypass: "never"`, a classic one only with `enforcement_level:
 * "everyone"`; any other or no answer is `bypassable`. Another shape names none.
 */
export function requiredCheckNames(
  rules: unknown,
  branch: unknown,
  rulesets: ReadonlyMap<number, unknown>,
): RequiredChecks {
  const binding = new Set<string>();
  const bypassable = new Set<string>();
  for (const rule of Array.isArray(rules) ? rules : []) {
    if (!isRecordOf(rule) || rule.type !== "required_status_checks") continue;
    const ruleset = typeof rule.ruleset_id === "number" ? rulesets.get(rule.ruleset_id) : undefined;
    const binds = isRecordOf(ruleset) && ruleset.current_user_can_bypass === "never";
    const parameters = isRecordOf(rule.parameters) ? rule.parameters : {};
    for (const check of Array.isArray(parameters.required_status_checks)
      ? parameters.required_status_checks
      : []) {
      if (isRecordOf(check) && typeof check.context === "string") {
        (binds ? binding : bypassable).add(check.context);
      }
    }
  }
  const protection = isRecordOf(branch) && isRecordOf(branch.protection) ? branch.protection : {};
  const classic = isRecordOf(protection.required_status_checks)
    ? protection.required_status_checks
    : {};
  if (classic.enforcement_level !== "off") {
    const into = classic.enforcement_level === "everyone" ? binding : bypassable;
    for (const context of Array.isArray(classic.contexts) ? classic.contexts : []) {
      if (typeof context === "string") into.add(context);
    }
    for (const check of Array.isArray(classic.checks) ? classic.checks : []) {
      if (isRecordOf(check) && typeof check.context === "string") into.add(check.context);
    }
  }
  return {
    binding: [...binding],
    bypassable: [...bypassable].filter((name) => !binding.has(name)),
  };
}

/** The ruleset ids `GET rules/branches/<branch>` names for required status checks, to ask each one who may bypass. */
export function requiredCheckRulesets(rules: unknown): ReadonlyArray<number> {
  const ids = new Set<number>();
  for (const rule of Array.isArray(rules) ? rules : []) {
    if (isRecordOf(rule) && rule.type === "required_status_checks") {
      if (typeof rule.ruleset_id === "number") ids.add(rule.ruleset_id);
    }
  }
  return [...ids];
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
  return planLensArm(armInputOf(world, repo, request, read, poster));
}

/** lensArm.ts's input from what was read: lens_arm's plan and the round step (roundRun.ts) judge the same input. */
function armInputOf(
  world: LensArmWorld,
  repo: string,
  request: LensArmRequest,
  read: ArmRead,
  poster: string | null,
): LensArmInput {
  const { pull, config } = read;
  const enforce = config?.review?.mode === "enforce";
  return {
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
  };
}

/**
 * The round step (roundStep.ts) for one pull request as it stands now, from lens_arm's own reads, and the CI result
 * of its head: the runs of the config's head check on that commit (roundCiOf), or unknown when the config names no
 * head check. Null: review rules are off, or the project has no GitHub repository.
 */
export const readRoundStep = Effect.fn("lensArm.readRoundStep")(function* (
  world: LensArmWorld,
  pr: number,
) {
  if (world.rules.preset === "off" || world.repo === null) return null;
  const poster = yield* world.poster;
  const read = yield* readArm(world, pr);
  const head = read.pull?.head.toLowerCase() ?? null;
  // An empty name is no head check (the parser takes any string).
  const check = read.config?.headCheck || null;
  // No head check in the config: CI is unknown, never pending forever (the orchestrator is told to arm).
  const ci =
    head === null
      ? null
      : check === null
        ? { sha: head, result: "unknown" as const }
        : { sha: head, result: roundCiOf(yield* world.headCheckRuns(head, check)) };
  const { pr: call, ...input } = armInputOf(world, world.repo, { pr }, read, poster);
  return planRoundStep({ ...input, pr: { number: call.number }, ci });
});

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
  if (required.binding.includes(config.headCheck)) return null;
  const why = required.bypassable.includes(config.headCheck)
    ? `GitHub requires \`${config.headCheck}\` (the config's \`head_check\`) on ${base} only by a rule T3's login ` +
      "may bypass (classic branch protection that does not include administrators, a ruleset whose bypass list " +
      "lets that login through, or one T3 could not ask), and T3 posts and arms as that login, so the check may " +
      "not hold T3's auto-merge"
    : `GitHub does not require \`${config.headCheck}\` (the config's \`head_check\`) on ${base}`;
  return (
    `${why}. GitHub keeps auto-merge on after a later push by anyone with write access, and only that required ` +
    "check holds a head no lens read, so T3 arms nothing until a rule of the base requires it that binds T3's " +
    "login too (a ruleset with no bypass for it, or classic protection that includes administrators)"
  );
});

/** What hiding T3's own override for a head did. */
interface TakenBack {
  /** The overrides hidden now. */
  readonly hidden: ReadonlyArray<string>;
  /** The overrides T3 could not hide (or not ask GitHub for). */
  readonly notHidden: ReadonlyArray<string>;
  /** Why the record could not be read (so an override GitHub does not list may be missed); null: it was read. */
  readonly recordProblem: string | null;
}

/**
 * Hides T3's own override for `head`: the one just posted, any listed unhidden `<prefix> <head>:` by T3's login, and
 * the recorded one (found among the posts by URL, also when edited, else asked by id). A failed hide is reported.
 */
const takeBack = Effect.fn("lensArm.takeBack")(function* (
  world: LensArmWorld,
  args: {
    readonly repo: string;
    readonly pr: number;
    readonly head: string;
    readonly pull: PullRead | null;
    readonly poster: string | null;
    readonly prefix: string | null;
    readonly posted: PostedComment | null;
  },
) {
  const toHide = new Map<string, string>();
  const notHidden: string[] = [];
  const add = (nodeId: string | null | undefined, url: string | null) => {
    if (typeof nodeId === "string" && nodeId !== "") toHide.set(nodeId, url ?? "?");
    else notHidden.push(url ?? "?");
  };
  const posts = args.pull?.posts ?? [];
  const mine = (post: PullRead["posts"][number]) =>
    args.poster !== null && sameLogin(post.login ?? undefined, args.poster);
  if (args.posted !== null) add(args.posted.nodeId, args.posted.url);
  if (args.prefix !== null) {
    const lead = `${args.prefix} ${args.head}:`;
    for (const post of posts) {
      if (mine(post) && post.body.startsWith(lead) && post.hidden !== true)
        add(post.nodeId, post.url);
    }
  }
  let recordProblem: string | null = null;
  const stored = yield* world.postedOverrides
    .find({ repo: args.repo, pr: args.pr, head: args.head })
    .pipe(
      Effect.catchTags({
        LensArmRecordError: (error: LensArmRecordError) => {
          recordProblem = error.message;
          return Effect.succeed(null);
        },
      }),
    );
  if (stored !== null && stored.commentId !== args.posted?.id) {
    const listed = stored.url === null ? undefined : posts.find((post) => post.url === stored.url);
    if (listed !== undefined) {
      if (listed.hidden !== true) add(listed.nodeId, listed.url);
    } else {
      const comment = yield* world.readComment(stored.commentId).pipe(
        Effect.catchTags({
          LensReadError: () => {
            notHidden.push(stored.url ?? "?");
            return Effect.succeed(null);
          },
        }),
      );
      if (comment !== null) add(comment.nodeId, stored.url);
    }
  }
  const hidden: string[] = [];
  for (const [nodeId, url] of toHide) {
    const ok = yield* world.hideComment(nodeId).pipe(
      Effect.as(true),
      Effect.orElseSucceed(() => false),
    );
    (ok ? hidden : notHidden).push(url);
  }
  return { hidden, notHidden, recordProblem } satisfies TakenBack;
});

/** One `lens_arm` call. A read problem is `failed` (try again), never a partial arm. */
export const runLensArm = Effect.fn("lensArm.run")(function* (
  world: LensArmWorld,
  request: LensArmRequest,
) {
  const startedAt = yield* Clock.currentTimeMillis;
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
    headChecks: null,
    ...rest,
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
      next: `Nothing armed: ${noLensRepoMessage("lens_arm", "read", world.noRepo)}.`,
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
  /** Set once armed: the config's head check, whose red runs on the armed head are re-run after the arm. */
  const armedWith: { check: string | null } = { check: null };
  const exclusive = world.exclusive ?? (<A, E, R>(effect: Effect.Effect<A, E, R>) => effect);
  const arm = Effect.gen(function* () {
    const poster = yield* world.poster;
    const read = yield* readArm(world, request.pr);
    const readHead = read.pull?.head.toLowerCase() ?? null;
    /**
     * Refused for `head`: T3's own override for it is hidden first (takeBack), so it never vouches for a head this
     * call refused. A hide that fails is `failed` with a "hide it" step, never success: the next call that refuses
     * the head tries it again.
     */
    const refuse = Effect.fn("lensArm.refuse")(function* (args: {
      readonly code: LensArmRunCode;
      readonly next: string;
      readonly head: string;
      readonly pull: PullRead | null;
      readonly prefix: string | null;
      readonly posted?: PostedComment | null;
      readonly override?: LensArmResult["override"];
    }) {
      const back = yield* takeBack(world, {
        repo,
        pr: request.pr,
        head: args.head,
        pull: args.pull,
        poster,
        prefix: args.prefix,
        posted: args.posted ?? null,
      });
      const hidden =
        back.hidden.length === 0
          ? ""
          : ` T3 hid the override it posted for ${short(args.head)} (${back.hidden.join(", ")}): the gate counts ` +
            "no hidden post.";
      const notHidden =
        back.notHidden.length === 0
          ? ""
          : ` T3 posted an override for ${short(args.head)} (${back.notHidden.join(", ")}) and could not hide it: ` +
            "hide it on GitHub (Hide, Outdated) so the gate never counts it; the next lens_arm call that refuses " +
            "this head tries again.";
      const record = back.recordProblem === null ? "" : ` ${back.recordProblem}.`;
      return result(back.notHidden.length === 0 ? "refused" : "failed", {
        head: args.head,
        code: args.code,
        override: args.override ?? null,
        next: `${args.next}${hidden}${notHidden}${record}`,
      });
    });
    /** No head is planned (no pull request, the call names another head, or the call is not valid): nothing hidden. */
    const aboutTheCall = (code: LensArmRunCode) =>
      read.pull === null ||
      code === "moved" ||
      code === "call" ||
      code === "noPull" ||
      code === "notOpen";

    if (read.baseProblem !== null) {
      // The config was not read: only the record names T3's override for this head.
      return yield* refuse({
        code: "base",
        next: `Nothing armed: ${read.baseProblem}.`,
        head: readHead!,
        pull: read.pull,
        prefix: null,
      });
    }
    const prefix = read.config?.overridePrefix ?? null;
    const first = planOf(world, repo, request, read, poster);
    if (first.kind === "refused") {
      if (aboutTheCall(first.code)) {
        return result("refused", {
          head: readHead,
          code: first.code,
          next: `Nothing armed: ${first.reason}.`,
        });
      }
      return yield* refuse({
        code: first.code,
        next: `Nothing armed: ${first.reason}.`,
        head: readHead!,
        pull: read.pull,
        prefix,
      });
    }
    // The plan arms only an open pull request it read with its config.
    const config = read.config!;
    const gate = yield* gateProblem(world, config, read.pull!.base);
    if (gate !== null) {
      return yield* refuse({
        code: "gate",
        next: `Nothing armed: ${gate}.`,
        head: first.head,
        pull: read.pull,
        prefix,
      });
    }
    const partial = yield* fullRunProblem(world, {
      repo,
      pr: request.pr,
      head: first.head,
      requiredChecks: config.requiredChecks,
    });
    if (partial !== null) {
      // Only CI is missing, so T3's override stays: one it hides is never posted again for this head.
      return result("refused", {
        head: first.head,
        code: "fullRun",
        next: `Nothing armed: ${partial}.`,
      });
    }
    let override: LensArmResult["override"] = null;
    let plan = first;
    if (first.override !== null) {
      // poster is a login here: the plan refuses an unknown one.
      const login = poster!;
      const problem = posterProblem(config, login);
      if (problem !== null) {
        return yield* refuse({
          code: "poster",
          next: `Nothing armed and nothing posted: ${problem}.`,
          head: first.head,
          pull: read.pull,
          prefix,
        });
      }
      const lead = `${config.overridePrefix} ${first.head}:`;
      const notCounted = (url: string | null, why: string) =>
        refuse({
          code: "notCounted",
          next:
            `Nothing armed: T3's override for ${short(first.head)} is on the pull request (${url ?? "?"}), but ` +
            `${why}. Nothing new was posted: a person writes the override, or the lenses read this head (lens_start).`,
          head: first.head,
          pull: read.pull,
          prefix,
          override: { url, postedNow: false },
        });
      const earlier = ownOverride(read.pull!, login, lead);
      if (earlier !== undefined) {
        // Posted by an earlier call, and the gate still does not count it: a second one would not count either.
        return yield* notCounted(
          earlier.url,
          "it does not let this head through: its author association is not the config's " +
            "`override.author_association`, it was edited or hidden, or a lens posted after it",
        );
      }
      const key = { repo, pr: request.pr, head: first.head };
      const stored = yield* world.postedOverrides.find(key).pipe(
        Effect.catchTags({
          LensArmRecordError: (error: LensArmRecordError) =>
            Effect.succeed({ recordProblem: error.message } as const),
        }),
      );
      if (stored !== null && "recordProblem" in stored) {
        return result("refused", {
          head: first.head,
          code: "record",
          next: `Nothing armed and nothing posted: ${stored.recordProblem}; then call lens_arm.`,
        });
      }
      if (stored !== null) {
        // T3 posted it, and GitHub does not list it as an override for this head: asked by its id, it was deleted,
        // or it is there, edited or not listed yet. Neither clears by itself, so it is hidden, and refused.
        if ((yield* world.readComment(stored.commentId)) === null) {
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
        return yield* notCounted(
          stored.url,
          "GitHub does not list it as an override for this head (a person edited its first words, or GitHub " +
            "does not list it yet), so the gate may not count it",
        );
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
       * through the head this call refused (a lens may have posted in between, with plain gh). A repeat finds it,
       * hidden, and posts none again.
       */
      const withdraw = (code: LensArmRunCode, reason: string, pull: PullRead | null) =>
        refuse({
          code,
          next: `Nothing armed: ${reason}.`,
          head: first.head,
          pull,
          prefix,
          posted,
          override,
        });
      // Read back and planned again: armed only from what GitHub holds now, pinned to the head planned first.
      const again = yield* readArm(world, request.pr).pipe(
        Effect.catchTags({
          LensReadError: (error: LensReadError) =>
            Effect.succeed({ readError: error.message } as const),
        }),
      );
      if ("readError" in again) {
        return yield* withdraw(
          "unconfirmed",
          `T3 posted its override and could not read the pull request back (${again.readError}), so nothing ` +
            "confirms what GitHub holds next to it (a lens may have posted in between). T3 posts none again for " +
            "this head: a person writes the override, or the lenses read this head (lens_start)",
          read.pull,
        );
      }
      if (again.pull !== null && ownOverride(again.pull, login, lead) === undefined) {
        return yield* withdraw(
          "unconfirmed",
          "T3 posted its override and GitHub does not list it yet, so nothing confirms what GitHub holds next to " +
            "it (a lens may have posted in between). T3 posts none again for this head: a person writes the " +
            "override, or the lenses read this head (lens_start)",
          again.pull,
        );
      }
      if (again.baseProblem !== null) return yield* withdraw("base", again.baseProblem, again.pull);
      const second = planOf(world, repo, { ...request, head: first.head }, again, poster);
      if (second.kind === "refused") return yield* withdraw(second.code, second.reason, again.pull);
      if (second.override !== null) {
        return yield* withdraw(
          "notCounted",
          "the gate does not count T3's override (its author association is not the config's " +
            "`override.author_association`); a person writes the override, or the lenses read this head",
          again.pull,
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
    armedWith.check = config.headCheck;
    return result("armed", {
      head: plan.head,
      override,
      mergeMethod: plan.mergeMethod,
      round: plan.round,
      notes: plan.notes,
      next:
        `Auto-merge (${plan.mergeMethod}) is on for #${request.pr}, armed at ${short(plan.head)}: GitHub merges ` +
        `it when the required checks pass. A later push leaves auto-merge on; the required ${config.headCheck} ` +
        "holds that head until its lenses read it.",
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
  const armed = yield* exclusive(arm);
  const armedCheck = armedWith.check;
  if (armed.state !== "armed" || armed.head === null || armedCheck === null) return armed;
  // A head check that read the posts before the override or the last lens stays red until it runs again.
  const headChecks = yield* rerunRedHeadChecks(world, {
    pr: request.pr,
    head: armed.head,
    check: armedCheck,
    deadline: startedAt + Duration.toMillis(ARM_CALL_BUDGET),
  });
  return {
    ...armed,
    headChecks,
    next:
      armed.next +
      headChecksSentence(headChecks, armedCheck) +
      " Wait on the pull request, not on this call.",
  } satisfies LensArmResult;
});
