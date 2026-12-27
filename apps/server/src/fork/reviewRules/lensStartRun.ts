/**
 * Fork: one `lens_start` call over what it reads (a world: GitHub, the base's files, the caller's checkout, the lens
 * children started earlier) and how it starts a child (the delegate_task path, role `review`). lensStart.ts plans or
 * refuses; this file reads what the plan needs, starts the children it names, stores each one, and with `afterCi`
 * hands the start to a wait on the head's CI checks instead. The world is injected, so the tests read no GitHub.
 */
import { type OrchestratorMcpDelegateTaskInput } from "@t3tools/contracts/orchestratorMcp";
import {
  type EffectiveReviewRules,
  REVIEW_SECOND_LENS,
  type ReviewRunner,
} from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import {
  confirmLensStart,
  planLensStart,
  type LensStartChild,
  type LensStartEarlierChild,
  type LensStartPlan,
  type LensStartPost,
} from "./lensStart.ts";
import type { PacingTie } from "../pacingExemption.ts";
import {
  changedPaths,
  covers,
  failedTestText,
  flakeIssues,
  type IssueState,
  judgeRedHead,
  KNOWN_FLAKES_PATH,
  parseKnownFlakes,
  type RedCheck,
  type RedHeadVerdict,
  redPartOf,
} from "./knownFlakes.ts";
import type { PlanChanges, ReviewBlock } from "./plan.ts";
import { type NoLensRepo, noLensRepoMessage } from "./lensRepo.ts";
import { reviewBlockProblems } from "./reviewConfig.ts";
import { parseReviewKitConfig, REVIEW_KIT_PATH, type ReviewKitConfig } from "./reviewKitConfig.ts";

/** One comment, review or inline review comment as GitHub gave it, in the gate's list order. */
export interface RawPost {
  readonly body: string;
  /** createdAt, or a review's submittedAt; "" when GitHub gave none. */
  readonly when: string;
  readonly url: string | null;
  readonly login: string | null;
  /** GitHub says its author is a Bot (`__typename`). */
  readonly bot: boolean;
  /** GitHub's authorAssociation. */
  readonly association: string | null;
  /** includesCreatedEdit; null: not read. */
  readonly edited: boolean | null;
  /** isMinimized; null: not read. */
  readonly hidden: boolean | null;
  /** The GraphQL node id (to hide it); absent or null: not read. */
  readonly nodeId?: string | null;
}

export interface PullRead {
  readonly number: number;
  readonly state: "open" | "closed" | "merged";
  readonly head: string;
  readonly base: string;
  readonly headBranch: string;
  /** isDraft; absent: not read (lens_arm reads that as a draft). */
  readonly draft?: boolean;
  readonly posts: ReadonlyArray<RawPost>;
}

/** The caller's checkout: its branch (null: detached), commit, uncommitted changes, commits the PR head lacks. */
export interface CheckoutState {
  readonly branch: string | null;
  readonly head: string;
  readonly dirty: boolean;
  /** True when it holds commits the pull request's head does not (not pushed). */
  readonly ahead: boolean;
}

/** A lens child as lens_start stores it: lensStart's `earlierChild` plus the task it is. */
export interface StoredChild {
  readonly requestId: string;
  readonly key: string;
  readonly prs: ReadonlyArray<{ readonly number: number; readonly head: string }>;
  readonly taskId: string;
  readonly childThreadId: string | null;
  readonly parentThreadId: string;
  readonly startedAt: string;
}

export type StartAnswer =
  | { readonly type: "started"; readonly taskId: string; readonly childThreadId: string | null }
  | { readonly type: "refused"; readonly code: string; readonly message: string };

export type WaitForCiAnswer =
  | { readonly type: "waiting"; readonly waitId: string }
  | { readonly type: "met"; readonly outcome: string; readonly detail: string }
  | { readonly type: "refused"; readonly message: string };

/** Why a lens waits instead of starting: its runner's provider cannot run it now, or is out of usage. */
export type LensWaitWhy = "provider_unavailable" | "out_of_usage";

/**
 * The delegate_task refusals that make a second reviewer wait: `provider_unavailable` (its provider is signed out,
 * disabled, not installed or has no adapter) and `usage_pacing_hold` (out of usage, with `usagePacingGate` on). Any
 * other refusal is a refusal. A waiting second reviewer is never started on another runner.
 */
const lensWaitWhyOf = (code: string): LensWaitWhy | null =>
  code === "provider_unavailable"
    ? "provider_unavailable"
    : code === "usage_pacing_hold"
      ? "out_of_usage"
      : null;

/** A lens lens_start did not start because its runner's provider cannot run it now. */
export interface LensStartWaiting {
  readonly lens: string;
  readonly requestId: string;
  readonly runner: ReviewRunner;
  readonly why: LensWaitWhy;
  /** delegate_task's own words. */
  readonly message: string;
}

/** A read that failed: lens_start starts nothing and says why. */
export class LensReadError extends Schema.TaggedError<LensReadError>()("LensReadError", {
  message: Schema.String,
}) {}

export interface LensStartWorld {
  readonly rules: EffectiveReviewRules;
  /** owner/name of the calling thread's project; null: it has none lens_start can read. */
  readonly repo: string | null;
  /** With `repo` null: why (the lookup's answer, for the refusal). */
  readonly noRepo?: NoLensRepo;
  readonly readPull: (number: number) => Effect.Effect<PullRead | null, LensReadError>;
  /** A file's text at a ref; null: there is no such file. */
  readonly readFile: (ref: string, path: string) => Effect.Effect<string | null, LensReadError>;
  /** `[status, path]` or `[R|C<score>, old, new]` of base...head (the merge base, as the gate reads it). */
  readonly readChanges: (base: string, head: string) => Effect.Effect<PlanChanges, LensReadError>;
  /** The caller's checkout; null: none, or not a git checkout. */
  readonly checkout: (prHead: string) => Effect.Effect<CheckoutState | null>;
  readonly children: {
    readonly list: Effect.Effect<ReadonlyArray<StoredChild>>;
    readonly add: (child: StoredChild) => Effect.Effect<void>;
  };
  /** Read from the child's thread at each call: one that stopped unseen is then ended. */
  readonly childRunning: (child: StoredChild) => Effect.Effect<boolean>;
  /** Starts one child through the delegate_task path (role `review`). */
  readonly start: (child: LensStartChild) => Effect.Effect<StartAnswer>;
  /** The head's failed checks, each check's newest run (a red head's known-flake read); absent: never read. */
  readonly readRedChecks?: (head: string) => Effect.Effect<ReadonlyArray<RedCheck>, LensReadError>;
  /** One REST read of the pull request's state and commits (ci_rerun's check); null: GitHub does not know it. */
  readonly readPullRefs?: (
    number: number,
  ) => Effect.Effect<
    { readonly open: boolean; readonly base: string; readonly head: string } | null,
    LensReadError
  >;
  /** An issue's state; null: GitHub does not know the number. */
  readonly readIssue?: (number: number) => Effect.Effect<IssueState | null, LensReadError>;
  /** Registers the wait on the head's CI checks that starts the lenses (lens_start {afterCi}). */
  readonly waitForCi?: (args: {
    readonly number: number;
    readonly head: string;
    readonly checks: ReadonlyArray<string>;
    /**
     * The repo and its host when the project has no remote (`reviewRulesRepo`): the wait cannot read them from the
     * project. Absent: the project's remote gives both.
     */
    readonly repository?: string;
    readonly host?: string;
  }) => Effect.Effect<WaitForCiAnswer>;
  /**
   * Whether an earlier answer already gave the owner line of a waiting lens (key: repository, pull request, head,
   * lens, runner, why); it remembers this one. It only picks the words of `next`: an answer can be lost after it was
   * built, so the line is carried every time and never said to be told (ownerLineMemory). Absent: never given before.
   */
  readonly ownerLineGivenBefore?: (key: string) => Effect.Effect<boolean>;
  /** The thread that starts the children; stored with each one. */
  readonly parentThreadId?: string;
  readonly now?: Effect.Effect<string>;
}

export interface LensStartRequest {
  readonly pr: number;
  /** The head the caller expects; another head is refused. */
  readonly head?: string | undefined;
  readonly afterCi?: boolean | undefined;
  /**
   * The head's CI ended red (the after-CI wait's wake): start only when every red part is a known flake
   * (knownFlakes.ts). Merging still needs green.
   */
  readonly ciRed?: boolean | undefined;
}

export interface LensStartResult {
  readonly pr: number;
  readonly head: string | null;
  readonly state: "started" | "nothing" | "refused" | "waiting";
  readonly started: ReadonlyArray<{
    readonly lens: string;
    readonly requestId: string;
    readonly taskId: string;
    readonly attempt: number;
  }>;
  readonly running: ReadonlyArray<{
    readonly requestId: string;
    readonly taskId: string | null;
    readonly lens: string;
  }>;
  readonly alreadyRead: ReadonlyArray<string>;
  readonly refused: ReadonlyArray<string>;
  /** Second reviewers whose provider is signed out, cannot run or is out of usage: not started, never swapped. */
  readonly waiting: ReadonlyArray<LensStartWaiting>;
  /** What to tell the owner about `waiting`, on every answer with a wait; `next` says if an earlier one gave it. */
  readonly owner?: string;
  readonly notes: ReadonlyArray<string>;
  /** With `ciRed`: whether the head is red only on known flakes; absent: refused before that was read. */
  readonly red?: RedHeadVerdict;
  readonly waitId?: string;
  readonly next: string;
}

/** What lens_start reads from the queue config at the base (pr-queue README, Config). */
export interface QueueConfig {
  readonly requiredChecks: ReadonlyArray<string>;
  /** `label_run_checks`: required checks only the ready label's run posts, so no "CI before lenses" waits for them. */
  readonly labelRunChecks: ReadonlyArray<string>;
  /** `head_check`: the check that fails a head no lens read; null: the config names none, so there is no head gate. */
  readonly headCheck: string | null;
  readonly botLogins: ReadonlyArray<string>;
  readonly lensAssociations: ReadonlyArray<string>;
  readonly overridePrefix: string;
  readonly overrideAssociation: string;
  /** `merge_method` (lens_arm turns auto-merge on with it); null: missing or not one the queue takes. */
  readonly mergeMethod: "merge" | "squash" | "rebase" | null;
  readonly review: ReviewBlock | null;
}

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const isStrings = (value: unknown): value is ReadonlyArray<string> =>
  Array.isArray(value) && value.every((item) => typeof item === "string");
/** config.py `_text`: a check name the queue takes (not empty, no edge space, one line). */
const isName = (value: unknown): value is string =>
  typeof value === "string" && value !== "" && value.trim() === value && !value.includes("\n");

/**
 * The keys lens_start uses: a missing or wrong key is a refusal text. The `review` block is read by the gate's own
 * parser, ported once (reviewConfig.ts, held to the shared review_configs and round_configs vectors), so T3 takes a
 * block exactly when the gate does.
 */
export function parseQueueConfig(text: string): QueueConfig | string {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch (error) {
    return `it is not JSON (${error instanceof Error ? error.message : String(error)})`;
  }
  if (!isRecord(raw)) return "it is not a JSON object";
  const override = raw.override;
  if (!isStrings(raw.required_checks) || raw.required_checks.length === 0) {
    return "`required_checks` is not a list of check names";
  }
  // Optional, as config.py takes it: without it there is no head gate. The shared `queue_configs` vectors hold the
  // refusals below to config.parse's.
  const required = raw.required_checks;
  if (raw.head_check !== undefined && !isName(raw.head_check)) {
    return "`head_check` is not a check name";
  }
  const headCheck = isName(raw.head_check) ? raw.head_check : null;
  if (headCheck !== null && !required.includes(headCheck)) {
    return "`head_check` is not one of `required_checks`";
  }
  if (raw.head_check_app !== undefined && headCheck === null) {
    return "`head_check_app` without `head_check`: there is no check for the App to post";
  }
  if (raw.label_run_checks !== undefined && !isStrings(raw.label_run_checks)) {
    return "`label_run_checks` is not a list of check names";
  }
  const labelRunChecks = raw.label_run_checks ?? [];
  if (labelRunChecks.some((name) => name === headCheck || !required.includes(name))) {
    return "`label_run_checks` names a check that is not one of `required_checks`, or `head_check`";
  }
  if (!isStrings(raw.bot_logins)) return "`bot_logins` is not a list of logins";
  if (!isStrings(raw.lens_author_associations)) {
    return "`lens_author_associations` is not a list";
  }
  if (
    !isRecord(override) ||
    typeof override.prefix !== "string" ||
    typeof override.author_association !== "string"
  ) {
    return "`override` has no prefix and author_association";
  }
  const review = raw.review;
  if (review !== undefined) {
    // The gate's own parser, ported once (reviewConfig.ts): a block it refuses fails every head there.
    let problems: string[];
    try {
      problems = reviewBlockProblems(review);
    } catch {
      problems = ["it holds a code point this runtime and the gate's Python read differently"];
    }
    if (problems.length > 0) {
      return `its \`review\` block is not one the gate reads: ${problems.join("; ")}`;
    }
  }
  return {
    requiredChecks: raw.required_checks,
    labelRunChecks,
    headCheck,
    botLogins: raw.bot_logins,
    lensAssociations: raw.lens_author_associations,
    overridePrefix: override.prefix,
    overrideAssociation: override.author_association,
    mergeMethod:
      raw.merge_method === "merge" || raw.merge_method === "squash" || raw.merge_method === "rebase"
        ? raw.merge_method
        : null,
    review: review === undefined ? null : (review as unknown as ReviewBlock),
  };
}

/**
 * The checks CI must pass before the lenses start: the config's required checks but the gate's own and those only the
 * ready label's run posts (`label_run_checks`): a head gets those only after the label, and the label after the lenses.
 */
export const ciChecksOf = (config: QueueConfig): ReadonlyArray<string> =>
  config.requiredChecks.filter(
    (name) => name !== config.headCheck && !config.labelRunChecks.includes(name),
  );

const escapeRegExp = (text: string) => text.replaceAll(/[.*+?^${}()|[\]\\]/gu, "\\$&");

/**
 * The posts as the gate counts them (lens.Review: is_bot, counts, override_sha), in its order: a bot's post never
 * counts; a valid override (its author association, never edited, not hidden) is kept with its sha; any other post
 * counts only with a lens author association.
 */
export function lensPosts(raw: ReadonlyArray<RawPost>, config: QueueConfig): LensStartPost[] {
  const bots = config.botLogins.map((login) => login.toLowerCase());
  const overrideRe = new RegExp(`^${escapeRegExp(config.overridePrefix)} ([0-9a-f]{40}):`, "u");
  const posts: LensStartPost[] = [];
  for (const post of raw) {
    const login = (post.login ?? "").toLowerCase();
    if (post.bot || bots.includes(login) || login.endsWith("[bot]")) continue;
    const where = post.url ?? `by ${post.login ?? "?"} at ${post.when || "?"}`;
    const base: LensStartPost = {
      body: post.body,
      edited: post.edited !== false,
      hidden: post.hidden === true,
      where,
      when: post.when,
      ...(post.edited === null || post.hidden === null ? { unread: true } : {}),
    };
    const sha =
      post.association === config.overrideAssociation &&
      post.edited === false &&
      post.hidden === false
        ? overrideRe.exec(post.body)?.[1]
        : undefined;
    const lensAuthor =
      post.association !== null && config.lensAssociations.includes(post.association);
    if (sha !== undefined) {
      posts.push({
        ...base,
        override: sha,
        ...(post.login === null ? {} : { author: post.login }),
        ...(lensAuthor ? {} : { overrideOnly: true }),
      });
    } else if (lensAuthor) {
      posts.push(base);
    }
  }
  return posts;
}

/** The delegate_task call of one lens child: read-only review child, the server's prompt, its lens's runner. */
export function delegateInputOf(child: LensStartChild): OrchestratorMcpDelegateTaskInput {
  return {
    task: child.prompt,
    title: child.title,
    role: "review",
    mode: "async",
    clientRequestId: child.requestId,
    target: {
      driverKind: child.runner.driver,
      model: child.runner.model,
      options: [{ id: child.runner.effortOption ?? "effort", value: child.runner.effort }],
    },
  } as OrchestratorMcpDelegateTaskInput;
}

/**
 * Fork: what a lens child is for, as the usage pacing gate reads it (`usagePacingExempt.lenses`): a reviewer
 * of the pull request heads lens_start confirmed open just before the start. Set by the server, never by the agent.
 */
export const pacingTieOf = (child: LensStartChild): PacingTie => ({
  kind: "lens",
  prs: child.prs.map(({ number, head }) => ({ number, head })),
});

/**
 * The delegate_task request namespace of lens_start's children: one per orchestrator thread, not per provider session,
 * so the same lens id gives the same task after a new session or a restart (and from the after-CI wait).
 */
export const lensStartNamespace = (threadId: string) => `lens_start:${threadId}`;

const short = (sha: string) => sha.slice(0, 7);

const runnerText = (runner: ReviewRunner) =>
  `${runner.driver} ${runner.model}, ${runner.effortOption ?? "effort"} ${runner.effort}`;

const runnerKeyOf = (runner: ReviewRunner) =>
  `${runner.driver}\u0000${runner.model}\u0000${runner.effortOption ?? "effort"}\u0000${runner.effort}`;

const waitText = (waiting: LensStartWaiting) =>
  waiting.why === "out_of_usage"
    ? `its provider is out of usage (${waiting.message})`
    : `its provider cannot run it now, for example signed out (${waiting.message})`;

/** The owner's line for the waits of one call: what waits, why, and that nothing stands in for it. */
const ownerLineOf = (pr: number, head: string, waiting: ReadonlyArray<LensStartWaiting>) =>
  `Review of #${pr} at ${short(head)}: ${waiting
    .map((w) => `the second reviewer (${runnerText(w.runner)}) waits: ${waitText(w)}`)
    .join(
      "; ",
    )}. T3 does not swap it for another model; the pull request is not armed until it has read the head or a person overrides it. Sign that provider in, or wait for its usage, then lens_start starts it.`;

const refusedResult = (
  pr: number,
  head: string | null,
  reasons: ReadonlyArray<string>,
): LensStartResult => ({
  pr,
  head,
  state: "refused",
  started: [],
  running: [],
  alreadyRead: [],
  refused: reasons,
  waiting: [],
  notes: [],
  next: `Nothing started. ${reasons.join(" ")}`,
});

/** What the plan needs, read from GitHub and the base; a string: why nothing can start. */
const readPlan = Effect.fn("lensStart.readPlan")(function* (
  world: LensStartWorld,
  request: LensStartRequest,
  repo: string,
) {
  const pull = yield* world.readPull(request.pr);
  if (pull === null) return { refused: `${repo} has no pull request #${request.pr}` } as const;
  const head = pull.head.toLowerCase();
  // A head that is not pushed is not the one a lens would read.
  if (pull.state === "open") {
    const local = yield* world.checkout(head);
    if (local !== null && local.branch === pull.headBranch) {
      if (local.dirty) {
        return {
          refused: `your checkout of ${pull.headBranch} has uncommitted changes: commit and push them, then call lens_start again (a lens reads the pushed head ${short(head)})`,
        } as const;
      }
      if (local.ahead) {
        return {
          refused: `your checkout of ${pull.headBranch} is at ${short(local.head)}, with commits not pushed (the pull request's head is ${short(head)}): push first, then call lens_start again`,
        } as const;
      }
    }
  }
  const rules = world.rules;
  if (rules.preset === "off") return { refused: "review rules are off" } as const;
  const configText = yield* world.readFile(pull.base, rules.configPath);
  if (configText === null) {
    return {
      refused: `the base ${pull.base} has no ${rules.configPath} (Settings: review rules, configPath): no lens is started rather than too few`,
    } as const;
  }
  const config = parseQueueConfig(configText);
  if (typeof config === "string") {
    return {
      refused: `${rules.configPath} at ${pull.base} cannot be read: ${config}; no lens is started rather than too few`,
    } as const;
  }
  const kitText = yield* world.readFile(pull.base, REVIEW_KIT_PATH);
  let reviewKit: ReviewKitConfig | null = null;
  if (kitText !== null) {
    const parsedKit = parseReviewKitConfig(kitText, REVIEW_KIT_PATH);
    if (typeof parsedKit === "string") {
      return {
        refused: `${REVIEW_KIT_PATH} at ${pull.base} cannot be read: ${parsedKit}; no lens is started rather than using wrong runners`,
      } as const;
    }
    reviewKit = parsedKit;
  }
  const prompts: Record<string, string> = {};
  for (const { prompt } of Object.values(config.review?.lenses ?? {})) {
    if (Object.hasOwn(prompts, prompt)) continue;
    const text = yield* world.readFile(pull.base, prompt);
    if (text !== null) prompts[prompt] = text;
  }
  const changes = yield* world.readChanges(pull.base, head);
  return { pull, head, config, reviewKit, prompts, changes } as const;
});

/**
 * lens_start's `ownerLineGivenBefore` held in memory: the newest `max` keys, a key moved to the newest on each touch,
 * so a wait that still holds is never the first one forgotten.
 */
export const ownerLineMemory = (max: number) => {
  const given = new Set<string>();
  return (key: string) =>
    Effect.sync(() => {
      const before = given.delete(key);
      given.add(key);
      if (given.size > max) {
        const oldest = given.values().next().value;
        if (oldest !== undefined) given.delete(oldest);
      }
      return before;
    });
};

/** What a start past known flakes read past; a long list is cut, since the wait's message is (WaitService). */
const knownFlakesNote = (
  head: string,
  past: Extract<RedHeadVerdict, { readonly readable: true }>["past"],
) =>
  `CI at ${short(head)} is red only on known flakes, so the lenses read it (merging still needs green): ${past
    .slice(0, 3)
    .map((failed) => `${failedTestText(failed)} (#${failed.issue})`)
    .join(", ")}${past.length > 3 ? ` and ${past.length - 3} more` : ""}`;

/** A red nobody judged: told as such, never as a real red. */
const unjudged = (reason: string): RedHeadVerdict => ({
  readable: false,
  reasons: [reason],
  unjudged: true,
});

/**
 * Whether a head whose CI ended red is red only on known flakes: the list at the base (a pull request cannot list
 * its own red), the head's failed checks but the gate's own, and the listed issues those name. A read that fails
 * leaves it red.
 */
const readRedHead = Effect.fn("lensStart.readRedHead")(
  function* (
    world: LensStartWorld,
    base: string,
    head: string,
    headCheck: string | null,
    changes: ReadonlyArray<ReadonlyArray<string>>,
  ) {
    if (world.readRedChecks === undefined || world.readIssue === undefined) {
      return unjudged("this server cannot read a red head's failed tests");
    }
    const list = parseKnownFlakes(yield* world.readFile(base, KNOWN_FLAKES_PATH));
    if (typeof list === "string") {
      return unjudged(`${KNOWN_FLAKES_PATH} at ${base} is refused: ${list}`);
    }
    if (list.flakes.length === 0) {
      const none: RedHeadVerdict = {
        readable: false,
        reasons: [`${KNOWN_FLAKES_PATH} at ${base} lists no test`],
      };
      return none;
    }
    const failures = (yield* world.readRedChecks(head))
      .filter((check) => check.name !== headCheck)
      .map((check) => redPartOf(check, list.oneProcess));
    const named = failures.flatMap((part) => part.tests ?? []);
    const issues = new Map<number, IssueState>();
    for (const issue of flakeIssues(
      list.flakes.filter((flake) => named.some((failed) => covers(flake, failed))),
    )) {
      const state = yield* world.readIssue(issue);
      if (state !== null) issues.set(issue, state);
    }
    return judgeRedHead({
      flakes: list.flakes,
      rollups: list.rollups,
      failures,
      changed: changedPaths(changes),
      issues,
    });
  },
  Effect.catch((error: LensReadError) => Effect.succeed(unjudged(error.message))),
);

/**
 * What the after-CI start tells its thread when the wait ended red: null only when the red was judged real and no
 * lens runs, for the wake already says to fix and push. The action runs again after a restart, a timeout or a failed
 * send, and only the delivered run's text reaches the thread, so lenses an earlier run started are told too.
 */
export const afterRedCiReport = (
  pr: number,
  head: string,
  result: LensStartResult,
): string | null => {
  const { red } = result;
  const did = [
    ...(result.started.length > 0
      ? [`started ${result.started.map(({ lens }) => lens).join(", ")}`]
      : []),
    ...(result.running.length > 0
      ? [`has ${result.running.map(({ lens }) => lens).join(", ")} running already`]
      : []),
    ...(result.alreadyRead.length > 0
      ? [`found this head already read by ${result.alreadyRead.join(", ")}`]
      : []),
  ];
  const missed = missedText(pr, head, result);
  const text = (why: string) =>
    `lens_start for #${pr} at ${short(head)} ${did.join(" and ") || "started nothing"}. ${why}${missed === null ? "" : `. Not started: ${missed}`}`;
  if (red?.readable === true) return text(knownFlakesNote(head, red.past));
  if (red === undefined) {
    return text("It did not check whether the red is only known flakes; a real red: fix and push");
  }
  const reasons = red.reasons.slice(0, 3).join("; ");
  if (red.unjudged === true) {
    return text(
      `Whether the red is only known flakes could not be told: ${reasons}. Call lens_start {afterCi: true} again to check, or fix a real red and push`,
    );
  }
  return result.running.length === 0
    ? null
    : text(`The red is not only on known flakes: ${reasons}. Fix and push`);
};

/** What did not start and why, with the owner's line for a wait; null: nothing was missed. */
const missedText = (pr: number, head: string, result: LensStartResult): string | null => {
  if (result.refused.length === 0 && result.waiting.length === 0) return null;
  const missed = [
    ...result.refused,
    ...result.waiting.map(
      (w) => `lens ${w.lens} waits on its runner (${runnerText(w.runner)}): ${waitText(w)}`,
    ),
  ];
  return `${missed.join("; ")}${result.waiting.length === 0 ? "" : `. Tell the owner: ${ownerLineOf(pr, head, result.waiting)}`}`;
};

/**
 * What the after-CI start tells its thread (the wait's wake): null when every lens started; else what was refused and
 * what waits, and always the owner's line. The wait's action runs again after a restart, a timeout or a failed send,
 * and only the delivered run's text reaches the thread, so the line is never left to an earlier run.
 */
export const afterCiReport = (pr: number, head: string, result: LensStartResult): string | null => {
  const missed = missedText(pr, head, result);
  return missed === null
    ? null
    : `lens_start for #${pr} at ${short(head)} ${result.started.length > 0 ? `started ${result.started.map((s) => s.lens).join(", ")}, but` : "started nothing:"} ${missed}`;
};

/** One `lens_start` call. Every read problem is a refusal, never a partial start. */
export const runLensStart = Effect.fn("lensStart.run")(function* (
  world: LensStartWorld,
  request: LensStartRequest,
) {
  const { rules } = world;
  if (rules.preset === "off") {
    return refusedResult(request.pr, null, [
      "review rules are off for this project (Settings: review rules); lens_start starts nothing",
    ]);
  }
  if (world.repo === null) {
    return refusedResult(request.pr, null, [noLensRepoMessage("lens_start", "read", world.noRepo)]);
  }
  const repo = world.repo;
  const read = yield* readPlan(world, request, repo).pipe(
    Effect.catch((error: LensReadError) => Effect.succeed({ refused: error.message } as const)),
  );
  if ("refused" in read) return refusedResult(request.pr, null, [read.refused]);
  const { pull, head, config, reviewKit, prompts, changes } = read;

  // Earlier children of this pull request, read before the plan (lensStart.ts: a child that posts and ends between
  // the two reads is then seen running or its read is seen, never neither).
  const stored = (yield* world.children.list).filter((child) =>
    child.prs.some((pr) => pr.number === request.pr),
  );
  const children: LensStartEarlierChild[] = [];
  for (const child of stored) {
    children.push({
      requestId: child.requestId,
      key: child.key,
      prs: child.prs,
      running: yield* world.childRunning(child),
    });
  }
  const enforce = config.review?.mode === "enforce";
  const notes: string[] = [];
  if (enforce) {
    notes.push(
      `T3 does not read the gate caller's required-lenses input; in enforce the config's path rules at ${pull.base} name the lenses, so lens_start starts those`,
    );
  }
  const plan: LensStartPlan = planLensStart({
    rules,
    repo,
    bases: new Map([
      [
        pull.base,
        { review: config.review, prompts, requiredLenses: enforce ? [] : null, reviewKit },
      ],
    ]),
    overridePrefix: config.overridePrefix,
    prs: [{ number: request.pr, ...(request.head === undefined ? {} : { head: request.head }) }],
    pulls: new Map([
      [
        request.pr,
        {
          number: pull.number,
          state: pull.state,
          head,
          base: pull.base,
          changes,
          posts: lensPosts(pull.posts, config),
        },
      ],
    ]),
    children,
  });
  const byId = new Map(stored.map((child) => [child.requestId, child]));
  const running = plan.running.map(({ requestId }) => ({
    requestId,
    taskId: byId.get(requestId)?.taskId ?? null,
    lens: byId.get(requestId)?.key ?? "a lens",
  }));
  const alreadyRead = plan.alreadyRead.map(({ lens }) => lens);
  const refused = plan.refused.map(({ reason }) => reason);
  notes.push(...plan.notes);
  const waitingNone: ReadonlyArray<LensStartWaiting> = [];
  // Read before any answer below: the wait's report needs it also when nothing new starts. The head asked for only;
  // the plan refuses a moved one.
  const red =
    request.ciRed === true && (request.head ?? head).toLowerCase() === head
      ? yield* readRedHead(world, pull.base, head, config.headCheck, changes)
      : undefined;
  if (red?.readable === true) notes.push(knownFlakesNote(head, red.past));
  const base = {
    pr: request.pr,
    head,
    running,
    alreadyRead,
    notes,
    waiting: waitingNone,
    ...(red === undefined ? {} : { red }),
  };

  if (refused.length > 0 && plan.starts.length === 0) {
    return { ...refusedResult(request.pr, head, refused), ...base, refused };
  }
  if (plan.starts.length === 0) {
    return {
      ...base,
      state: "nothing",
      started: [],
      refused,
      next:
        running.length > 0
          ? "Lens children for this head are still running; their results wake this thread. Nothing new started."
          : `Every lens the gate needs already read ${short(head)}. Nothing started.`,
    } satisfies LensStartResult;
  }

  if (request.ciRed === true && red?.readable !== true) {
    return {
      ...base,
      state: "nothing",
      started: [],
      refused,
      next: `CI at ${short(head)} is red, not known to be only on known flakes: ${(red?.reasons ?? []).slice(0, 3).join("; ")}. No lens started.`,
    } satisfies LensStartResult;
  }

  const checks = ciChecksOf(config);
  if (request.afterCi === true && checks.length === 0) {
    // The gate requires no check but its own: no CI to wait for, so the head is as ready as a green one.
    notes.push(
      `${rules.configPath} at ${pull.base} requires no check ${config.headCheck === null ? "before the ready label" : `but ${config.headCheck}`}, so there is no CI to wait for: the lenses start now`,
    );
  } else if (request.afterCi === true) {
    if (world.waitForCi === undefined) {
      return {
        ...refusedResult(request.pr, head, [
          "this server cannot wait for CI (waits are not available)",
        ]),
        ...base,
      };
    }
    const waited = yield* world.waitForCi({ number: request.pr, head, checks });
    if (waited.type === "refused") {
      return {
        ...refusedResult(request.pr, head, [`the wait for CI was refused: ${waited.message}`]),
        ...base,
      };
    }
    if (waited.type === "waiting") {
      return {
        ...base,
        state: "waiting",
        started: [],
        refused,
        waitId: waited.waitId,
        next: `Wait ${waited.waitId} watches ${checks.join(", ")} at ${short(head)}. End your turn: when they pass, the server starts the lenses (${plan.starts.map((c) => c.lens).join(", ")}), also when they end red only on known flakes (${KNOWN_FLAKES_PATH}); any other red, a new head or the deadline start nothing, and the wake says why.`,
      } satisfies LensStartResult;
    }
    const ended =
      waited.outcome === "failed"
        ? yield* readRedHead(world, pull.base, head, config.headCheck, changes)
        : null;
    if (ended !== null && ended.readable) {
      notes.push(knownFlakesNote(head, ended.past));
    } else if (waited.outcome !== "passed") {
      return {
        ...base,
        state: "nothing",
        started: [],
        refused,
        next: `CI at ${short(head)} ended ${waited.outcome}: ${waited.detail} No lens started${ended === null ? "" : ended.unjudged === true ? `; whether the red is only known flakes could not be told: ${ended.reasons.join("; ")}` : `; the red is not only on known flakes: ${ended.reasons.slice(0, 3).join("; ")}`}. Fix and push, then call lens_start {afterCi: true} for the new head.`,
      } satisfies LensStartResult;
    }
    // Already green, or red only on known flakes: start now, below.
  }

  // Just before the start: the head GitHub names now; a moved head starts nothing.
  const again = yield* world.readPull(request.pr).pipe(Effect.orElseSucceed(() => undefined));
  const confirmed =
    again === undefined
      ? {
          ...plan,
          starts: [],
          refused: [
            ...plan.refused,
            {
              pr: request.pr,
              reason:
                "its head could not be read again just before the start: call lens_start again",
            },
          ],
        }
      : confirmLensStart(
          plan,
          new Map([[request.pr, again === null || again.state !== "open" ? null : again.head]]),
        );
  const allRefused = confirmed.refused.map(({ reason }) => reason);
  const started: Array<LensStartResult["started"][number]> = [];
  const waiting: LensStartWaiting[] = [];
  /** Runners the model policy refused: their other children are not started either. */
  const forbidden = new Map<string, string>();
  for (const child of confirmed.starts) {
    const runnerKey = runnerKeyOf(child.runner);
    const said = forbidden.get(runnerKey);
    if (said !== undefined) {
      allRefused.push(
        `lens ${child.lens} is not started: its runner (${child.runner.model}, ${child.runner.effortOption ?? "effort"} ${child.runner.effort}) was refused: ${said}`,
      );
      continue;
    }
    let activeChild = child;
    let answer = yield* world.start(activeChild);
    if (answer.type === "refused") {
      const why = lensWaitWhyOf(answer.code);
      if (why !== null && child.fallback !== undefined) {
        const fallbackKey = runnerKeyOf(child.fallback);
        const fallbackSaid = forbidden.get(fallbackKey);
        if (fallbackSaid !== undefined) {
          allRefused.push(
            `lens ${child.lens} is not started: primary runner (${runnerText(child.runner)}) unavailable (${why}: ${answer.message}), and fallback (${runnerText(child.fallback)}) was refused: ${fallbackSaid}`,
          );
          continue;
        }
        const fallbackChild: LensStartChild = {
          ...child,
          runner: child.fallback,
          fallback: undefined,
        };
        const fallbackAnswer = yield* world.start(fallbackChild);
        if (fallbackAnswer.type === "refused") {
          if (fallbackAnswer.code === "model_unavailable") {
            forbidden.set(fallbackKey, fallbackAnswer.message);
          }
          allRefused.push(
            `lens ${child.lens} is not started: primary runner (${runnerText(child.runner)}) unavailable (${why}: ${answer.message}), and fallback (${runnerText(child.fallback)}) also refused: ${fallbackAnswer.message}`,
          );
          continue;
        }
        notes.push(
          `lens ${child.lens}: primary runner (${runnerText(child.runner)}) unavailable (${why}: ${answer.message}); started on fallback runner (${runnerText(child.fallback)})`,
        );
        activeChild = fallbackChild;
        answer = fallbackAnswer;
      } else {
        // A second reviewer without a fallback whose provider cannot run it now waits: no other runner stands in for it.
        if (child.lens === REVIEW_SECOND_LENS && why !== null) {
          waiting.push({
            lens: child.lens,
            requestId: child.requestId,
            runner: child.runner,
            why,
            message: answer.message,
          });
          continue;
        }
        if (answer.code === "model_unavailable") forbidden.set(runnerKey, answer.message);
        allRefused.push(`lens ${child.lens} is not started: ${answer.message}`);
        continue;
      }
    }
    yield* world.children.add({
      requestId: activeChild.requestId,
      key: activeChild.key,
      prs: activeChild.prs.map(({ number, head: at }) => ({ number, head: at })),
      taskId: answer.taskId,
      childThreadId: answer.childThreadId,
      parentThreadId: world.parentThreadId ?? "",
      startedAt: world.now === undefined ? "" : yield* world.now,
    });
    started.push({
      lens: activeChild.lens,
      requestId: activeChild.requestId,
      taskId: answer.taskId,
      attempt: activeChild.attempt,
    });
  }
  // The owner hears of a wait once per pull request head, lens, runner and why. Only the caller knows whether an
  // earlier answer reached it, so the line is in every answer, and a repeat asks it not to tell twice.
  let newWait = false;
  for (const w of waiting) {
    const key = `${repo}#${request.pr}/${head}/${w.lens}/${w.runner.driver}\u0000${w.runner.model}\u0000${w.runner.effort}/${w.why}`;
    if (world.ownerLineGivenBefore === undefined || !(yield* world.ownerLineGivenBefore(key)))
      newWait = true;
  }
  const owner = waiting.length > 0 ? ownerLineOf(request.pr, head, waiting) : undefined;
  const waitNext =
    owner === undefined
      ? ""
      : ` Waiting, not started: ${waiting.map((w) => `lens ${w.lens} on its runner (${runnerText(w.runner)}): ${waitText(w)}`).join("; ")}. It is not swapped for another model, and it holds the head (lens_arm arms nothing it has not read): call lens_start again once that provider is signed in or has usage again.` +
        (newWait
          ? ` Tell the owner now, in these words: "${owner}"`
          : ` An earlier lens_start answer gave this wait's owner line: if you told the owner then, do not tell them again; if that answer did not reach you, tell the owner now, in these words: "${owner}"`);
  const told = { waiting, ...(owner === undefined ? {} : { owner }) };
  if (started.length === 0 && allRefused.length === 0) {
    return {
      ...base,
      ...told,
      state: "nothing",
      started: [],
      refused: [],
      next: `Nothing started.${waitNext}`,
    } satisfies LensStartResult;
  }
  if (started.length === 0) {
    const refusedNow = refusedResult(request.pr, head, allRefused);
    return {
      ...refusedNow,
      ...base,
      ...told,
      refused: allRefused,
      next: `${refusedNow.next}${waitNext}`,
    };
  }
  return {
    ...base,
    ...told,
    state: "started",
    started,
    refused: allRefused,
    next:
      `Started ${started.map((s) => `lens ${s.lens}`).join(", ")} for #${request.pr} at ${short(head)}. Their results wake this thread; do not wait on them or poll them.` +
      // A lens refused here (a second reviewer with no runner, say) still holds the head: lens_arm arms nothing it misses.
      (allRefused.length === 0
        ? ""
        : ` Not started: ${allRefused.join("; ")}. A required lens or a second reviewer among them holds the head (lens_arm arms nothing it has not read): fix what refused them, then call lens_start again.`) +
      waitNext,
  } satisfies LensStartResult;
});
