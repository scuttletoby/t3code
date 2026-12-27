/**
 * Fork: `lens_start` on a server: its reads (gh, git, the stored children), built with the wait service, and its
 * starts through the MCP server's own `delegate_task` (installed by fork/mcpT3ToolRule.ts), so every delegate check
 * applies. Until installed, an after-CI start is held, never lost.
 */
import { type EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  linkOriginIsFenced,
  type OrchestrationV2ThreadShell,
} from "@t3tools/contracts/orchestrationV2";
import { OrchestratorMcpDelegateTaskInput } from "@t3tools/contracts/orchestratorMcp";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { effectiveReviewRules } from "@t3tools/contracts/settings";
import type { WaitRecord } from "@t3tools/contracts/waitFor";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as Scope from "effect/Scope";
import * as Semaphore from "effect/Semaphore";
import * as McpSchema from "effect/ai/McpSchema";

import { ServerConfig } from "../../config.ts";
import * as McpInvocationContext from "../../mcp/McpInvocationContext.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import * as ProcessRunner from "../../processRunner.ts";
import * as ProjectEnrichmentService from "../../project/ProjectEnrichmentService.ts";
import * as ProjectService from "../../project/ProjectService.ts";
import { ServerSettingsService } from "../../serverSettings.ts";
import type { WaitDelivery } from "../../waits/WaitDelivery.ts";
import type { WaitAction } from "../../waits/WaitService.ts";
import * as PacingExemption from "../pacingExemption.ts";
import * as LensArmOverrides from "./lensArmOverrides.ts";
import { knownFailingRerun } from "./ciRerunKnownFailing.ts";
import type { RedCheck } from "./knownFlakes.ts";
import {
  drivenByAnotherAgent,
  requiredCheckNames,
  requiredCheckRulesets,
  readRoundStep,
  runLensArm,
  type LensArmRequest,
  type LensArmWorld,
} from "./lensArmRun.ts";
import {
  JOB_URL,
  parseHeadCheckRuns,
  parseLatestJobs,
  parseWorkflowRuns,
  READING_PAUSE,
} from "./lensArmRerun.ts";
import { planLensReport } from "./lensReport.ts";
import {
  lensRepoOf,
  lensRepoValue,
  lensRepoWarning,
  noLensRepoMessage,
  noLensRepoOf,
} from "./lensRepo.ts";
import {
  makeRoundRunner,
  type RoundArmAnswer,
  type RoundArmRequest,
  type RoundPullWorld,
} from "./roundRun.ts";
import type { PlanChanges } from "./plan.ts";
import * as RoundSends from "./roundSends.ts";
import type { LensStartChild } from "./lensStart.ts";
import * as LensChildren from "./lensStartChildren.ts";
import {
  delegateInputOf,
  LensReadError,
  afterCiReport,
  afterRedCiReport,
  lensStartNamespace,
  pacingTieOf,
  ownerLineMemory,
  runLensStart,
  type CheckoutState,
  type LensStartWorld,
  type PullRead,
  type RawPost,
  type StartAnswer,
  type StoredChild,
} from "./lensStartRun.ts";

/** Where the lens tools read and post: `gh` with no `--hostname`, so a repo named by `reviewRulesRepo` is on it. */
const GITHUB_HOST = "github.com";

/** What lens_start needs of the MCP server: its own `tools/call`. */
export interface LensStartMcp {
  readonly callTool: (request: {
    readonly name: string;
    readonly arguments: Record<string, unknown>;
  }) => Effect.Effect<
    McpSchema.CallToolResult,
    McpSchema.McpErrorBase | McpSchema.InternalError | McpSchema.InvalidParams,
    McpSchema.McpServerClient
  >;
}

/** The MCP server the children start through; set once the MCP layer is built. */
let server: LensStartMcp | undefined;
let environmentId: EnvironmentId | undefined;

/** Installed by the MCP layer for its life (fork/mcpT3ToolRule.ts). */
export const installLensStartServer = (mcp: LensStartMcp, here: EnvironmentId | undefined) =>
  Effect.acquireRelease(
    Effect.sync(() => {
      server = mcp;
      environmentId = here;
    }),
    () =>
      Effect.sync(() => {
        if (server === mcp) server = undefined;
      }),
  );

/** The server's own `delegate_task` stands in for no MCP client: the after-CI start has none. */
const serverClient = McpSchema.McpServerClient.of({
  clientId: 0,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "t3-lens-start", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "t3-lens-start", version: "1" },
  },
  getClient: Effect.die("lens_start's own delegate_task call has no MCP client"),
});

const encodeDelegate = Schema.encodeSync(OrchestratorMcpDelegateTaskInput);
const decodeJson = Schema.decodeUnknownEffect(Schema.fromJsonString(Schema.Unknown));
/** gh's `--input -` for a new issue comment. */
const encodeComment = Schema.encodeEffect(
  Schema.fromJsonString(Schema.Struct({ body: Schema.String })),
);
const encodeCommentBody = (value: { readonly body: string }) =>
  encodeComment(value).pipe(
    Effect.mapError(
      // oxlint-disable-next-line t3code/require-error-cause -- the message is all the reader may see; the fork kept it so before this rule.
      () => new LensReadError({ message: "the report could not be written as JSON" }),
    ),
  );
/** The most waits lens_start remembers giving the owner line of; the least recently asked go first. */
const MAX_TOLD_OWNER = 500;

/** How long the after-CI start waits for the thread's run (the wake starts it): 20 tries, 2 s apart. */
const PARENT_RUN_TRIES = 20;

/** One `delegate_task` call's answer, read from its tool result. */
function startAnswerOf(result: McpSchema.CallToolResult): StartAnswer {
  const content = result.structuredContent as Record<string, unknown> | undefined;
  if (result.isError === true || content === undefined) {
    const text = result.content
      .flatMap((part) => (part.type === "text" ? [part.text] : []))
      .join(" ");
    return {
      type: "refused",
      code: typeof content?.code === "string" ? content.code : "orchestration_error",
      message:
        typeof content?.message === "string" ? content.message : text || "delegate_task refused",
    };
  }
  return {
    type: "started",
    taskId: String(content.taskId),
    childThreadId: typeof content.childThreadId === "string" ? content.childThreadId : null,
  };
}

/** Starts one child through `delegate_task` in the context it is given (the caller's request, or the wait's). */
const delegate = (mcp: LensStartMcp, child: LensStartChild) =>
  mcp
    .callTool({
      name: "delegate_task",
      arguments: encodeDelegate(delegateInputOf(child)) as Record<string, unknown>,
    })
    .pipe(
      Effect.map(startAnswerOf),
      Effect.catch((error) =>
        Effect.succeed<StartAnswer>({
          type: "refused",
          code: "orchestration_error",
          message: `delegate_task failed: ${String((error as { message?: unknown }).message ?? error)}`,
        }),
      ),
      // The usage pacing gate reads what this reviewer is for (usagePacingExempt.lenses).
      Effect.provideService(PacingExemption.CurrentPacingTie, pacingTieOf(child)),
    );

const GH_TIMEOUT = Duration.seconds(60);
/** lens_arm's re-run step: its gh calls end soon, so the call answers within a client's tool timeout. */
const RERUN_GH_TIMEOUT = Duration.seconds(15);
const MAX_PAGES = 20;
const POST_FIELDS =
  "id body url authorAssociation includesCreatedEdit isMinimized author { login __typename }";

/** What one GraphQL read says of the pull request itself; two reads that differ here are not one read. */
const pullFacts = (pr: Record<string, unknown>) =>
  JSON.stringify([pr.state, pr.isDraft, pr.headRefOid, pr.baseRefName, pr.headRefName]);

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const postOf = (node: Record<string, unknown>, when: unknown): RawPost => {
  const author = isRecord(node.author) ? node.author : {};
  return {
    body: typeof node.body === "string" ? node.body : "",
    when: typeof when === "string" ? when : "",
    url: typeof node.url === "string" ? node.url : null,
    login: typeof author.login === "string" ? author.login : null,
    bot: author.__typename === "Bot",
    association: typeof node.authorAssociation === "string" ? node.authorAssociation : null,
    edited: typeof node.includesCreatedEdit === "boolean" ? node.includesCreatedEdit : null,
    hidden: typeof node.isMinimized === "boolean" ? node.isMinimized : null,
    nodeId: typeof node.id === "string" ? node.id : null,
  };
};

/** The `git diff --name-status -M` letter of one compare-API file. */
function changeOf(file: Record<string, unknown>): ReadonlyArray<string> | null {
  const path = typeof file.filename === "string" ? file.filename : null;
  if (path === null) return null;
  const old = typeof file.previous_filename === "string" ? file.previous_filename : path;
  switch (file.status) {
    case "added":
      return ["A", path];
    case "removed":
      return ["D", path];
    case "renamed":
      return ["R100", old, path];
    case "copied":
      return ["C100", old, path];
    case "unchanged":
      return null;
    default:
      return ["M", path];
  }
}

/**
 * Added plus deleted lines of the compare API's files, for the small class; null (unknown, never small) when a file
 * has no patch (binary or too large: GitHub counts those 0), moved (the gate counts a moved file in full, GitHub only
 * its edits) or is a submodule: never small here where the gate (head_check.changed_lines) says it is not.
 */
function changedLines(files: ReadonlyArray<unknown>): number | null {
  let total = 0;
  for (const file of files) {
    if (!isRecord(file) || typeof file.patch !== "string") return null;
    if (file.status === "renamed" || file.status === "copied") return null;
    if (/^[-+]Subproject commit [0-9a-f]{40}/mu.test(file.patch)) return null;
    if (typeof file.additions !== "number" || typeof file.deletions !== "number") return null;
    total += file.additions + file.deletions;
  }
  return total;
}

/** The compare API lists at most this many files: at this many lens_start cannot know it read them all. */
const COMPARE_FILES_MAX = 300;

/** What the server needs to take a review round's next step after a lens report (roundRun.ts). */
export interface LensStartRounds {
  /** The waits' delivery (waits/WaitDelivery.ts): each message at most once, waiting for a slot. */
  readonly deliver: WaitDelivery["deliver"];
}

/** The pause between two tries of a round message whose receiver waits for a slot. */
const ROUND_SEND_PAUSE = Duration.seconds(5);
/** How often a waiting round message reads its pull request's head from GitHub (the shared 5000-an-hour budget). */
const ROUND_HEAD_READ_GAP = Duration.minutes(1);

/**
 * Why T3 may not run lens_arm for this orchestrator thread by itself (the tool's own rules: full access and default
 * mode, not fenced by a link); null: it may.
 */
function parentArmProblem(
  shell: Pick<
    OrchestrationV2ThreadShell,
    "runtimeMode" | "interactionMode" | "linkOrigin" | "deletedAt" | "archivedAt"
  > | null,
): string | null {
  if (shell === null || shell.deletedAt !== null || shell.archivedAt !== null) {
    return "the orchestrator's thread cannot be read, or is archived or deleted";
  }
  if (shell.linkOrigin !== undefined && linkOriginIsFenced(shell.linkOrigin)) {
    return `the orchestrator's thread was started through ${shell.linkOrigin.label}, a link below full access`;
  }
  if (shell.runtimeMode !== "full-access" || shell.interactionMode !== "default") {
    return `the orchestrator's thread runs in ${shell.runtimeMode}/${shell.interactionMode}, and lens_arm needs full-access/default`;
  }
  return null;
}

/** `rounds` absent: a lens report takes no round step (lens_arm and lens_start as before). */
export const makeLensStartServer = Effect.fn("LensStartServer.make")(function* (
  rounds?: LensStartRounds,
) {
  const threads = yield* ThreadManagement.ThreadManagementService;
  const projects = yield* ProjectService.ProjectService;
  const enrichment = yield* ProjectEnrichmentService.ProjectEnrichmentService;
  const settingsService = yield* ServerSettingsService;
  // The server's own life: its background steps run in it and stop with it, never past a shutdown.
  const scope = yield* Scope.Scope;
  const runner = yield* ProcessRunner.ProcessRunner;
  const config = yield* ServerConfig;
  const children = yield* LensChildren.make(config.stateDir);
  /**
   * The waits whose owner line an earlier answer gave (lens_start's `ownerLineGivenBefore`), the newest kept. Held in
   * memory: after a restart a wait that still holds is told as new once more.
   */
  const ownerLineGivenBefore = ownerLineMemory(MAX_TOLD_OWNER);
  const postedOverrides = yield* LensArmOverrides.make(config.stateDir);

  const run = (
    cwd: string,
    command: string,
    args: ReadonlyArray<string>,
    stdin?: string,
    timeout: Duration.Duration = GH_TIMEOUT,
  ) =>
    runner
      .run({
        command,
        args,
        cwd,
        timeout,
        timeoutBehavior: "timedOutResult",
        ...(stdin === undefined ? {} : { stdin }),
      })
      .pipe(
        Effect.mapError(
          (error) => new LensReadError({ message: `${command} could not run: ${error.message}` }),
        ),
      );

  const gh = Effect.fnUntraced(function* (
    cwd: string,
    args: ReadonlyArray<string>,
    stdin?: string,
    timeout?: Duration.Duration,
  ) {
    const out = yield* run(cwd, "gh", args, stdin, timeout);
    if (out.timedOut) return yield* new LensReadError({ message: "gh timed out" });
    return out;
  });

  const ghJson = Effect.fnUntraced(function* (
    cwd: string,
    args: ReadonlyArray<string>,
    stdin?: string,
    timeout?: Duration.Duration,
  ) {
    const out = yield* gh(cwd, args, stdin, timeout);
    if (out.code !== 0) {
      return yield* new LensReadError({
        message: `gh ${args[0] ?? ""} failed: ${out.stderr.trim().slice(0, 300)}`,
      });
    }
    return yield* decodeJson(out.stdout).pipe(
      // oxlint-disable-next-line t3code/require-error-cause -- the message is all the reader may see; the fork kept it so before this rule.
      Effect.mapError(() => new LensReadError({ message: `gh ${args[0] ?? ""} gave no JSON` })),
    );
  });

  /**
   * One connection of the pull request, every page, via GraphQL. A pull request GitHub does not know: `pull` null. A
   * page that fails or is not the shape asked for, or more than MAX_PAGES pages: refused, never a partial list.
   */
  const pages = Effect.fnUntraced(function* (
    cwd: string,
    repo: string,
    number: number,
    connection: string,
  ) {
    const [owner, name] = repo.split("/") as [string, string];
    const key = connection.split("(")[0]!;
    const nodes: Array<Record<string, unknown>> = [];
    let pull: Record<string, unknown> | null = null;
    let after: string | null = null;
    for (let page = 0; ; page += 1) {
      if (page === MAX_PAGES) {
        return yield* new LensReadError({
          message: `#${number} has more than ${MAX_PAGES * 100} ${key}: not all read`,
        });
      }
      const query = `query($owner:String!,$name:String!,$number:Int!,$after:String){repository(owner:$owner,name:$name){pullRequest(number:$number){state isDraft headRefOid baseRefName headRefName ${connection.replace("$AFTER", "after:$after")}}}}`;
      const out: ProcessRunner.ProcessRunOutput = yield* gh(cwd, [
        "api",
        "graphql",
        "-f",
        `query=${query}`,
        "-f",
        `owner=${owner}`,
        "-f",
        `name=${name}`,
        "-F",
        `number=${number}`,
        ...(after === null ? [] : ["-f", `after=${after}`]),
      ]);
      if (out.code !== 0) {
        if (page === 0 && /Could not resolve to a PullRequest/u.test(out.stderr)) {
          return { pull: null, nodes };
        }
        return yield* new LensReadError({
          message: `page ${page + 1} of #${number}'s ${key} could not be read: ${out.stderr.trim().slice(0, 300)}`,
        });
      }
      const data: unknown = yield* decodeJson(out.stdout).pipe(
        Effect.mapError(
          () =>
            // oxlint-disable-next-line t3code/require-error-cause -- the message is all the reader may see; the fork kept it so before this rule.
            new LensReadError({ message: `page ${page + 1} of #${number}'s ${key} gave no JSON` }),
        ),
      );
      const repository: unknown =
        isRecord(data) && isRecord(data.data) ? data.data.repository : null;
      const pr: Record<string, unknown> | null =
        isRecord(repository) && isRecord(repository.pullRequest) ? repository.pullRequest : null;
      const conn: Record<string, unknown> | null =
        pr !== null && isRecord(pr[key]) ? pr[key] : null;
      if (pr === null || conn === null || !Array.isArray(conn.nodes)) {
        return yield* new LensReadError({
          message: `page ${page + 1} of #${number}'s ${key} is missing from GitHub's answer: not all read`,
        });
      }
      if (pull !== null && pullFacts(pull) !== pullFacts(pr)) {
        return yield* new LensReadError({
          message: `#${number} changed while its ${key} were read (state, draft, head or base): not one read`,
        });
      }
      pull = pr;
      for (const node of conn.nodes) {
        if (isRecord(node)) nodes.push(node);
      }
      const info: Record<string, unknown> = isRecord(conn.pageInfo) ? conn.pageInfo : {};
      if (info.hasNextPage !== true) break;
      if (typeof info.endCursor !== "string") {
        return yield* new LensReadError({
          message: `#${number}'s ${key} has a next page GitHub gave no cursor for: not all read`,
        });
      }
      after = info.endCursor;
    }
    return { pull, nodes };
  });

  /** The world of one call, for the thread that makes it. */
  const worldFor = Effect.fn("LensStartServer.worldFor")(function* (args: {
    readonly threadId: ThreadId;
    readonly projectId: ProjectId;
    /** Starts one child in the right context (the caller's request, or the after-CI wait's). */
    readonly start: (child: LensStartChild) => Effect.Effect<StartAnswer>;
    readonly waitForCi?: LensStartWorld["waitForCi"];
  }) {
    const settings = yield* settingsService.getSettings.pipe(Effect.option);
    const resolved = Option.isSome(settings)
      ? resolveProjectSettings(settings.value, args.projectId)
      : undefined;
    const value = resolved?.settings.reviewRules;
    const rules = effectiveReviewRules(value ?? undefined);
    const project = Option.flatten(yield* projects.getShell(args.projectId).pipe(Effect.option));
    const shell = yield* threads
      .getThreadShell(args.threadId)
      .pipe(Effect.orElseSucceed(() => null));
    const root = Option.isSome(project) ? project.value.workspaceRoot : null;
    const identity = Option.isSome(project)
      ? (project.value.repositoryIdentity ??
        (root === null ? null : yield* enrichment.readRepositoryIdentity(root)))
      : null;
    const remote =
      identity?.provider === "github" && identity.owner !== undefined && identity.name !== undefined
        ? `${identity.owner}/${identity.name}`
        : null;
    // One lookup for lens_start, lens_report and lens_arm (lensRepo.ts).
    const found = lensRepoOf(remote, resolved?.overrides.reviewRulesRepo);
    const repo = lensRepoValue(found);
    const noRepo = noLensRepoOf(found, args.projectId);
    const warning = noRepo === undefined ? null : lensRepoWarning(noRepo);
    if (warning !== null) yield* Effect.logWarning(warning);
    const cwd = root ?? ".";
    // A repo named by the setting is not the workspace's: the workspace is no checkout of it.
    const checkoutDir = found.kind === "setting" ? null : (shell?.worktreePath ?? root);

    const readPull = Effect.fn("LensStartServer.readPull")(function* (number: number) {
      if (repo === null) return null;
      const comments = yield* pages(
        cwd,
        repo,
        number,
        `comments(first:100,$AFTER){pageInfo{hasNextPage endCursor} nodes{createdAt ${POST_FIELDS}}}`,
      );
      if (comments.pull === null) return null;
      // Reviews with their inline comments, as the gate reads them (pr_queue.review_flags, inline_post): a review or
      // comment not submitted yet (PENDING: only its author sees it) is no post; a comment's time is when it was
      // published.
      const reviews = yield* pages(
        cwd,
        repo,
        number,
        `reviews(first:100,$AFTER){pageInfo{hasNextPage endCursor} nodes{state submittedAt ${POST_FIELDS} comments(first:100){totalCount nodes{state createdAt publishedAt ${POST_FIELDS}}}}}`,
      );
      // Two queries: both must read the same pull request, or the posts are not of one moment (a review read
      // after a push, a draft flag of before), and the read fails rather than plan on part of it.
      if (reviews.pull === null) {
        return yield* new LensReadError({
          message: `#${number}'s reviews could not be read: GitHub no longer finds the pull request`,
        });
      }
      if (pullFacts(reviews.pull) !== pullFacts(comments.pull)) {
        return yield* new LensReadError({
          message: `#${number} changed between reading its comments and its reviews (state, draft, head or base): read it again`,
        });
      }
      const reviewPosts: RawPost[] = [];
      const inlinePosts: RawPost[] = [];
      for (const review of reviews.nodes) {
        if (review.state === "PENDING") continue;
        reviewPosts.push(postOf(review, review.submittedAt));
        const conn = isRecord(review.comments) ? review.comments : {};
        if (typeof conn.totalCount === "number" && conn.totalCount > 100) {
          return yield* new LensReadError({
            message: `#${number} has a review of more than 100 inline comments: not all read`,
          });
        }
        for (const node of Array.isArray(conn.nodes) ? conn.nodes : []) {
          if (!isRecord(node) || node.state === "PENDING") continue;
          const published =
            typeof node.publishedAt === "string" && node.publishedAt !== ""
              ? node.publishedAt
              : node.createdAt;
          inlinePosts.push(postOf(node, published));
        }
      }
      const pr = comments.pull;
      const state = pr.state === "OPEN" ? "open" : pr.state === "MERGED" ? "merged" : "closed";
      return {
        number,
        state,
        head: String(pr.headRefOid ?? ""),
        base: String(pr.baseRefName ?? ""),
        headBranch: String(pr.headRefName ?? ""),
        ...(typeof pr.isDraft === "boolean" ? { draft: pr.isDraft } : {}),
        posts: [
          ...comments.nodes.map((node) => postOf(node, node.createdAt)),
          ...reviewPosts,
          ...inlinePosts,
        ],
      } satisfies PullRead;
    });

    const readFile = Effect.fn("LensStartServer.readFile")(function* (ref: string, path: string) {
      if (repo === null) return null;
      const encoded = path.split("/").map(encodeURIComponent).join("/");
      const out = yield* gh(cwd, [
        "api",
        "-H",
        "Accept: application/vnd.github.raw+json",
        `repos/${repo}/contents/${encoded}?ref=${encodeURIComponent(ref)}`,
      ]);
      if (out.code === 0) return out.stdout;
      if (/HTTP 404|Not Found/u.test(out.stderr)) return null;
      return yield* new LensReadError({
        message: `${path} at ${ref} could not be read: ${out.stderr.trim().slice(0, 300)}`,
      });
    });

    const readChanges = Effect.fn("LensStartServer.readChanges")(function* (
      base: string,
      head: string,
    ) {
      if (repo === null) return [] as PlanChanges;
      const data = yield* ghJson(cwd, [
        "api",
        `repos/${repo}/compare/${encodeURIComponent(base)}...${head}`,
      ]);
      if (!isRecord(data) || !Array.isArray(data.files)) {
        return yield* new LensReadError({
          message: `GitHub's compare of ${base}...${head} lists no files: no lens is started rather than too few`,
        });
      }
      const files: ReadonlyArray<unknown> = data.files;
      if (files.some((file) => !isRecord(file) || typeof file.filename !== "string")) {
        return yield* new LensReadError({
          message: `GitHub's compare of ${base}...${head} lists a file without a name: no lens is started rather than too few`,
        });
      }
      if (files.length >= COMPARE_FILES_MAX) {
        return yield* new LensReadError({
          message: `the change lists ${files.length} files or more, the most GitHub's compare lists: lens_start cannot know it read every path, so no lens is started rather than too few`,
        });
      }
      const changes = files.flatMap((file) => {
        const change = isRecord(file) ? changeOf(file) : null;
        return change === null ? [] : [change];
      });
      return Object.assign(changes, { lines: changedLines(files) }) satisfies PlanChanges;
    });

    /**
     * The head's failed checks, with a GitHub Actions job's steps and annotations. Each check counts by its newest
     * ended run: `filter=latest` is per check suite and every workflow run has its own, so a red run stays listed
     * beside a newer green one. Grouped by workflow too, since two workflows may name a check alike.
     */
    const readRedChecks = Effect.fn("LensStartServer.readRedChecks")(function* (head: string) {
      if (repo === null) return [];
      const data = yield* ghJson(cwd, [
        "api",
        `repos/${repo}/commits/${head}/check-runs?filter=latest&per_page=100`,
      ]);
      if (
        !isRecord(data) ||
        !Array.isArray(data.check_runs) ||
        typeof data.total_count !== "number"
      ) {
        return yield* new LensReadError({ message: `GitHub lists no check runs at ${head}` });
      }
      const runs: ReadonlyArray<unknown> = data.check_runs;
      if (data.total_count > runs.length) {
        return yield* new LensReadError({
          message: `${head} has ${data.total_count} check runs, more than one page: not all read`,
        });
      }
      const ended = runs.flatMap((run) => {
        if (!isRecord(run) || run.status !== "completed") return [];
        const conclusion = typeof run.conclusion === "string" ? run.conclusion : "unknown";
        const actions = isRecord(run.app) && run.app.slug === "github-actions";
        const job =
          actions && typeof run.details_url === "string" ? JOB_URL.exec(run.details_url) : null;
        return [
          {
            run,
            conclusion,
            actions,
            name: typeof run.name === "string" ? run.name : "a check with no name",
            workflowRun: job === null ? null : Number(job[1]),
            failed: !["success", "neutral", "skipped"].includes(conclusion),
          },
        ];
      });
      const workflows = new Map<number, number>();
      if (ended.some((check) => check.failed && check.workflowRun !== null)) {
        const listed = parseWorkflowRuns(
          yield* ghJson(cwd, ["api", `repos/${repo}/actions/runs?head_sha=${head}&per_page=100`]),
        );
        if (listed === null) {
          return yield* new LensReadError({
            message: `GitHub's list of the workflow runs at ${head} was not one whole page`,
          });
        }
        for (const run of listed) workflows.set(run.id, run.workflow);
      }
      const red: RedCheck[] = [];
      for (const { run, conclusion, actions, name, workflowRun, failed } of ended) {
        if (!failed) continue;
        const workflow = workflowRun === null ? undefined : workflows.get(workflowRun);
        const superseded =
          workflow !== undefined &&
          ended.some(
            (other) =>
              other.name === name &&
              other.workflowRun !== null &&
              other.workflowRun > workflowRun! &&
              workflows.get(other.workflowRun) === workflow,
          );
        if (superseded) continue;
        if (!actions || conclusion !== "failure" || typeof run.id !== "number") {
          red.push({ name, conclusion, steps: null, annotations: [] });
          continue;
        }
        // An Actions check run's id is its job's.
        const job = yield* ghJson(cwd, ["api", `repos/${repo}/actions/jobs/${run.id}`]);
        const steps =
          isRecord(job) && Array.isArray(job.steps)
            ? (job.steps as ReadonlyArray<unknown>).map((step) =>
                isRecord(step) && typeof step.conclusion === "string" ? step.conclusion : null,
              )
            : null;
        const listed = yield* ghJson(cwd, [
          "api",
          `repos/${repo}/check-runs/${run.id}/annotations?per_page=100`,
        ]);
        const annotations = (Array.isArray(listed) ? (listed as ReadonlyArray<unknown>) : [])
          .filter(isRecord)
          .map((note) => ({
            level: String(note.annotation_level ?? ""),
            path: String(note.path ?? ""),
            title: typeof note.title === "string" ? note.title : null,
            message: String(note.message ?? ""),
          }));
        red.push({ name, conclusion, steps, annotations });
      }
      return red;
    });

    const readPullRefs = Effect.fn("LensStartServer.readPullRefs")(function* (number: number) {
      if (repo === null) return null;
      const answer = yield* ghJson(cwd, ["api", `repos/${repo}/pulls/${number}`]);
      if (!isRecord(answer) || !isRecord(answer.base) || !isRecord(answer.head)) return null;
      const { sha: base } = answer.base;
      const { sha: head } = answer.head;
      if (typeof base !== "string" || typeof head !== "string") return null;
      return { open: answer.state === "open", base, head };
    });

    /** An issue's state; "pull" for a pull request's number, null for a number GitHub does not know. */
    const readIssue = Effect.fn("LensStartServer.readIssue")(function* (number: number) {
      if (repo === null) return null;
      const out = yield* gh(cwd, ["api", `repos/${repo}/issues/${number}`]);
      if (out.code !== 0) {
        if (/HTTP 404|Not Found/u.test(out.stderr)) return null;
        return yield* new LensReadError({
          message: `#${number} could not be read: ${out.stderr.trim().slice(0, 300)}`,
        });
      }
      const issue = yield* decodeJson(out.stdout).pipe(Effect.orElseSucceed(() => null));
      if (!isRecord(issue)) return null;
      if (issue.pull_request !== undefined && issue.pull_request !== null) return "pull" as const;
      return issue.state === "open" || issue.state === "closed" ? issue.state : null;
    });

    const git = (dir: string, gitArgs: ReadonlyArray<string>) =>
      runner
        .run({
          command: "git",
          args: ["-C", dir, ...gitArgs],
          cwd: dir,
          timeout: Duration.seconds(20),
        })
        .pipe(Effect.option);

    const checkout = Effect.fn("LensStartServer.checkout")(function* (prHead: string) {
      if (checkoutDir === null) return null;
      const head = yield* git(checkoutDir, ["rev-parse", "HEAD"]);
      if (Option.isNone(head) || head.value.code !== 0) return null;
      const branch = yield* git(checkoutDir, ["rev-parse", "--abbrev-ref", "HEAD"]);
      const status = yield* git(checkoutDir, ["status", "--porcelain", "--untracked-files=no"]);
      // Commits the PR head lacks; with the PR head not fetched here, commits its upstream lacks.
      const vsHead = yield* git(checkoutDir, ["rev-list", "--count", `${prHead}..HEAD`]);
      const ahead =
        Option.isSome(vsHead) && vsHead.value.code === 0
          ? vsHead
          : yield* git(checkoutDir, ["rev-list", "--count", "@{upstream}..HEAD"]);
      const name = Option.isSome(branch) ? branch.value.stdout.trim() : "";
      return {
        branch: name === "" || name === "HEAD" ? null : name,
        head: head.value.stdout.trim(),
        dirty: Option.isSome(status) && status.value.stdout.trim() !== "",
        // Neither known (no upstream): not refused; the gate reads the pushed head anyway.
        ahead:
          Option.isSome(ahead) && ahead.value.code === 0 && Number(ahead.value.stdout.trim()) > 0,
      } satisfies CheckoutState;
    });

    const childRunning = Effect.fn("LensStartServer.childRunning")(function* (child: StoredChild) {
      // Just started: its run may not show yet.
      const now = yield* Clock.currentTimeMillis;
      if (now - Date.parse(child.startedAt) < 120_000) return true;
      if (child.childThreadId === null) return false;
      const shell = yield* threads
        .getThreadShell(ThreadId.make(child.childThreadId))
        .pipe(Effect.orElseSucceed(() => null));
      if (shell === null || shell.deletedAt !== null || shell.archivedAt !== null) return false;
      return shell.activeRunId !== null;
    });

    // A repo named by the setting has no remote to give the CI wait its host: the lens tools read it on GitHub.
    type WaitForCi = NonNullable<LensStartWorld["waitForCi"]>;
    const ciWaitOf =
      (waitForCi: WaitForCi): WaitForCi =>
      (ask) =>
        waitForCi(
          found.kind === "setting" ? { ...ask, repository: found.repo, host: GITHUB_HOST } : ask,
        );
    const world = {
      rules,
      repo,
      ...(noRepo === undefined ? {} : { noRepo }),
      readPull,
      readFile,
      readChanges,
      readRedChecks,
      readPullRefs,
      readIssue,
      checkout,
      children,
      childRunning,
      start: args.start,
      ownerLineGivenBefore,
      ...(args.waitForCi === undefined ? {} : { waitForCi: ciWaitOf(args.waitForCi) }),
      parentThreadId: args.threadId,
      now: Clock.currentTimeMillis.pipe(
        Effect.map((ms) => DateTime.formatIso(DateTime.makeUnsafe(ms))),
      ),
    } satisfies LensStartWorld;
    /** `cwd`: where gh runs for this project (lens_report posts from there). */
    return { ...world, cwd };
  });

  /** The start in the caller's own MCP request: `delegate_task` as that caller (its own scope). */
  const startInRequest =
    (scope: McpInvocationContext.McpInvocationScope) => (child: LensStartChild) =>
      server === undefined
        ? Effect.succeed<StartAnswer>({
            type: "refused",
            code: "orchestration_error",
            message: "this server's MCP tools are not ready yet; call lens_start again in a moment",
          })
        : delegate(server, child).pipe(
            // One namespace per thread, not per session: after a crash before the child was stored, a
            // new session's repeat is the same delegate_task command, so it returns that child.
            Effect.provideService(McpInvocationContext.McpInvocationContext, {
              ...scope,
              requestNamespace: lensStartNamespace(
                scope.thread?.threadId ?? scope.requestNamespace,
              ),
            }),
            Effect.provideService(McpSchema.McpServerClient, serverClient),
          );

  /**
   * The after-CI start, as the thread that registered the wait (the wake starts its run): `delegate_task` refuses a
   * child while that thread has no run, so it is asked again for up to 40 s, once per action.
   */
  const startForWait = (wait: WaitRecord) => {
    /** Waited once for the thread's run: the next child does not wait again. */
    let waited = false;
    return (child: LensStartChild) =>
      Effect.gen(function* () {
        const mcp = server;
        if (mcp === undefined) {
          return {
            type: "refused",
            code: "orchestration_error",
            message: "not ready",
          } as StartAnswer;
        }
        let answer: StartAnswer = { type: "refused", code: "parent_not_active", message: "no run" };
        const tries = waited ? 1 : PARENT_RUN_TRIES;
        waited = true;
        for (let attempt = 0; attempt < tries; attempt += 1) {
          const shell = yield* threads
            .getThreadShell(wait.threadId)
            .pipe(Effect.orElseSucceed(() => null));
          if (shell !== null) {
            const scope: McpInvocationContext.McpInvocationScope = {
              environmentId: (environmentId ?? "local") as EnvironmentId,
              requestNamespace: lensStartNamespace(wait.threadId),
              thread: {
                threadId: wait.threadId,
                providerSessionId: lensStartNamespace(wait.threadId),
                providerInstanceId: ProviderInstanceId.make(shell.providerInstanceId),
              },
              client: undefined,
              capabilities: new Set(["orchestration"]),
              issuedAt: yield* Clock.currentTimeMillis,
            };
            answer = yield* delegate(mcp, child).pipe(
              Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
              Effect.provideService(McpSchema.McpServerClient, serverClient),
            );
            if (answer.type === "started" || answer.code !== "parent_not_active") return answer;
          }
          if (attempt + 1 < tries) yield* Effect.sleep(Duration.seconds(2));
        }
        return answer;
      });
  };

  /** The wait's action: lens_start for the wait's head, as its thread. Null: done; a text: why not. */
  const action: WaitAction = {
    ready: Effect.sync(() => server !== undefined),
    run: Effect.fn("LensStartServer.action")(
      function* (wait: WaitRecord) {
        if (wait.kind !== "pr" || wait.spec.head === undefined) {
          return "lens_start: this wait names no pull request head; nothing started";
        }
        const world = yield* worldFor({
          threadId: wait.threadId,
          projectId: wait.projectId,
          start: startForWait(wait),
        });
        // A red end starts the lenses only when every red is a known flake (knownFlakes.ts).
        const red = wait.result?.outcome === "failed";
        const result = yield* runLensStart(world, {
          pr: wait.spec.number,
          head: wait.spec.head,
          ...(red ? { ciRed: true } : {}),
        });
        return (red ? afterRedCiReport : afterCiReport)(wait.spec.number, wait.spec.head, result);
      },
      Effect.catchCause((cause) =>
        Effect.succeed(
          `lens_start could not run after CI: ${String(cause).slice(0, 300)}; call lens_start again`,
        ),
      ),
    ),
  };

  type LensWorld = Effect.Success<ReturnType<typeof worldFor>>;

  /**
   * One post at a time, lens_report's and lens_arm's alike: a repeat sent while the first is posting finds that
   * post, never posts twice, and no lens report goes up between lens_arm's read and its override.
   */
  const reportLock = yield* Semaphore.make(1);
  const noStart = () =>
    Effect.succeed<StartAnswer>({ type: "refused", code: "orchestration_error", message: "none" });

  /**
   * ci_rerun's known-failing check (ciRerunKnownFailing.ts) for the calling thread: the pull request it names, else
   * its branch's. Another repository than the project's: not judged here.
   */
  const ciRerun = Effect.fn("LensStartServer.ciRerun")(function* (
    threadId: ThreadId,
    request: {
      readonly number?: number | undefined;
      readonly repository?: string | undefined;
      readonly check?: string | undefined;
    },
  ) {
    const shell = yield* threads.getThreadShell(threadId).pipe(Effect.orElseSucceed(() => null));
    const branch = shell?.branchPullRequest ?? null;
    const pr = request.number ?? branch?.number;
    if (shell === null || pr === undefined) return null;
    const world = yield* worldFor({ threadId, projectId: shell.projectId, start: noStart });
    const repository =
      request.repository ?? (request.number === undefined ? branch?.repository : undefined);
    if (repository !== undefined && repository.toLowerCase() !== world.repo?.toLowerCase())
      return null;
    return yield* knownFailingRerun(world, { pr, check: request.check });
  });

  /**
   * lens_report for a lens child (lensReport.ts): its stored record names the lens and head, GitHub the pull
   * request's head and posts now; the comment goes up as a new issue comment through gh. A post whose answer is lost
   * (gh failed or timed out after GitHub took it) is found by the repeat, so it is not posted twice.
   */
  const report = Effect.fn("LensStartServer.report")(function* (args: {
    readonly threadId: ThreadId;
    readonly projectId: ProjectId;
    readonly reviewer: string;
    readonly pr: number;
    readonly body: string;
  }) {
    const world = yield* worldFor({
      threadId: args.threadId,
      projectId: args.projectId,
      start: noStart,
    });
    const refused = (head: string | null, reason: string): LensReportAnswer => ({
      type: "refused",
      head,
      lens: null,
      reason,
    });
    if (world.repo === null) {
      return refused(null, noLensRepoMessage("lens_report", "post to", world.noRepo));
    }
    const repo = world.repo;
    /** The stored children as the report read them: the reporter's parent, and the lens children to leave out. */
    let stored: ReadonlyArray<StoredChild> = [];
    const answer = yield* reportLock
      .withPermits(1)(
        Effect.gen(function* () {
          const children = yield* world.children.list;
          stored = children;
          const pull = yield* world.readPull(args.pr);
          const plan = planLensReport({
            rules: world.rules,
            caller: args.threadId,
            reviewer: args.reviewer,
            pr: args.pr,
            body: args.body,
            children,
            pull,
          });
          if (plan.type === "refused") return refused(plan.head, plan.reason);
          if (plan.type === "posted") {
            return { type: "already", head: plan.head, lens: plan.lens, url: plan.url } as const;
          }
          const posted = yield* ghJson(
            world.cwd,
            ["api", "--method", "POST", `repos/${repo}/issues/${args.pr}/comments`, "--input", "-"],
            yield* encodeCommentBody({ body: plan.comment }),
          );
          const url =
            isRecord(posted) && typeof posted.html_url === "string" ? posted.html_url : null;
          return { type: "posted", head: plan.head, lens: plan.lens, url } as const;
        }),
      )
      .pipe(
        Effect.catchTags({
          LensReadError: (error) =>
            Effect.succeed<LensReportAnswer>({
              type: "failed",
              head: null,
              lens: null,
              reason: error.message,
            }),
        }),
      );
    const parent = stored.find((child) => child.childThreadId === args.threadId)?.parentThreadId;
    if (
      roundRunner !== null &&
      parent !== undefined &&
      (answer.type === "posted" || answer.type === "already")
    ) {
      // After the report's answer, never holding it up: a step that fails is logged, and the next report runs it.
      // One pull request's steps take turns in the runner (roundRun.ts); other pull requests never wait on them.
      // In the server's scope, not the request's: the step outlives the report, never the server.
      yield* Effect.forkIn(
        roundRunner
          .afterReport({
            projectId: args.projectId,
            pr: args.pr,
            reporter: args.threadId,
            parent: ThreadId.make(parent),
            pull: roundPullOf(world, {
              pr: args.pr,
              projectId: args.projectId,
              reporter: args.threadId,
              parent: ThreadId.make(parent),
              children: stored,
            }),
          })
          .pipe(
            Effect.catchCause((cause) =>
              Effect.logWarning(
                `review rounds: #${args.pr} after a lens report: ${String(cause).slice(0, 300)}`,
              ),
            ),
          ),
        scope,
      );
    }
    return answer;
  });

  /**
   * One report's view of its pull request for the round step (roundRun.ts), read as the reporter. The writer is an
   * open direct child of the parent, no lens child, that linked the pull request before the round's first lens
   * started (a plain delegate_task lens links it later). Threads the parent did not start are never sent the fix.
   */
  const roundPullOf = (
    world: LensWorld,
    args: {
      readonly pr: number;
      readonly projectId: ProjectId;
      readonly reporter: ThreadId;
      readonly parent: ThreadId;
      readonly children: ReadonlyArray<StoredChild>;
    },
  ): RoundPullWorld => {
    const lenses = new Set<string>(
      args.children.flatMap((child) => (child.childThreadId === null ? [] : [child.childThreadId])),
    );
    const repo = world.repo?.toLowerCase() ?? null;
    // The round: the parent's lens children of this head, the reporter's; it began when the first of them started.
    const head = args.children
      .find((child) => child.childThreadId === args.reporter)
      ?.prs.find((pull) => pull.number === args.pr)?.head;
    const roundStarts = args.children
      .filter(
        (child) =>
          child.parentThreadId === args.parent &&
          child.prs.some((pull) => pull.number === args.pr && pull.head === head),
      )
      .map((child) => Date.parse(child.startedAt))
      .filter((at) => !Number.isNaN(at));
    const roundStart = roundStarts.length === 0 ? null : Math.min(...roundStarts);
    const linkedBeforeRound = (linkedAt: string) =>
      roundStart === null || Date.parse(linkedAt) < roundStart;
    return {
      step: readRoundStep(armWorldOf(world, args.reporter), args.pr),
      writers:
        repo === null
          ? Effect.succeed(null)
          : threads.getShellSnapshot({ projectId: args.projectId, unsettledOnly: true }).pipe(
              Effect.map((snapshot) =>
                snapshot.threads
                  .filter(
                    (shell) =>
                      shell.lineage.relationshipToParent === "subagent" &&
                      shell.lineage.parentThreadId === args.parent &&
                      !lenses.has(shell.id) &&
                      (shell.pullRequests ?? []).some(
                        (link) =>
                          link.number === args.pr &&
                          link.source !== "stack-dismissed" &&
                          link.repository.toLowerCase() === repo &&
                          linkedBeforeRound(link.linkedAt),
                      ),
                  )
                  .map((shell) => shell.id),
              ),
              Effect.orElseSucceed(() => null),
            ),
    };
  };

  /**
   * lens_arm's reads and writes on `world` (lensArmRun.ts), for `threadId`: the caller lens_arm refuses when another
   * agent drives it. The round step after a lens report (roundRun.ts) reads through it too.
   */
  const armWorldOf = (world: LensWorld, threadId: ThreadId): LensArmWorld => {
    const repo = world.repo;
    return {
      rules: world.rules,
      repo,
      ...(world.noRepo === undefined ? {} : { noRepo: world.noRepo }),
      readPull: world.readPull,
      readFile: world.readFile,
      readChanges: world.readChanges,
      // From the calling thread's own record, never a list of children: a lens delegate_task started, a lens's
      // own sub-agent and a child no list kept are refused alike. A thread not found is refused too.
      callerDelegated: threads.getThreadShell(threadId).pipe(
        Effect.map((shell) => shell === null || drivenByAnotherAgent(shell)),
        Effect.orElseSucceed(() => true),
      ),
      poster: Effect.gen(function* () {
        const out = yield* gh(world.cwd, ["api", "user", "--jq", ".login"]);
        if (out.code !== 0) {
          return yield* new LensReadError({
            message: `gh could not say which login T3 posts as: ${out.stderr.trim().slice(0, 300)}`,
          });
        }
        return out.stdout.trim() || null;
      }),
      requiredChecks: Effect.fn("LensStartServer.requiredChecks")(function* (branch: string) {
        const encoded = branch.split("/").map(encodeURIComponent).join("/");
        // The rules GitHub enforces on the branch (rulesets), and its classic branch protection.
        const rules = yield* ghJson(world.cwd, [
          "api",
          `repos/${repo}/rules/branches/${encoded}?per_page=100`,
        ]);
        if (Array.isArray(rules) && rules.length >= 100) {
          return yield* new LensReadError({
            message: `${branch} has 100 or more rules: not all read`,
          });
        }
        // Who may bypass each ruleset that requires checks: T3 posts and arms as its gh login, an admin. One GitHub
        // does not show (404, as an organization's may be) is read as one T3's login may bypass.
        const rulesets = new Map<number, unknown>();
        for (const id of requiredCheckRulesets(rules)) {
          const out = yield* gh(world.cwd, ["api", `repos/${repo}/rulesets/${id}`]);
          if (out.code === 0) {
            rulesets.set(id, yield* decodeJson(out.stdout).pipe(Effect.orElseSucceed(() => null)));
          } else if (!/\(HTTP 404\)|Not Found/u.test(out.stderr)) {
            return yield* new LensReadError({
              message: `GitHub could not say who may bypass ruleset ${id}: ${out.stderr.trim().slice(0, 300)}`,
            });
          }
        }
        const branchRead = yield* ghJson(world.cwd, ["api", `repos/${repo}/branches/${encoded}`]);
        return requiredCheckNames(rules, branchRead, rulesets);
      }),
      postComment: Effect.fn("LensStartServer.armPost")(function* (pr: number, body: string) {
        const posted = yield* ghJson(
          world.cwd,
          ["api", "--method", "POST", `repos/${repo}/issues/${pr}/comments`, "--input", "-"],
          yield* encodeCommentBody({ body }),
        );
        return {
          id: isRecord(posted) && typeof posted.id === "number" ? posted.id : null,
          nodeId: isRecord(posted) && typeof posted.node_id === "string" ? posted.node_id : null,
          url: isRecord(posted) && typeof posted.html_url === "string" ? posted.html_url : null,
        };
      }),
      readComment: Effect.fn("LensStartServer.readComment")(function* (id: number) {
        const out = yield* gh(world.cwd, [
          "api",
          `repos/${repo}/issues/comments/${id}`,
          "--jq",
          ".node_id",
        ]);
        if (out.code === 0) return { nodeId: out.stdout.trim() || null };
        if (/\(HTTP 404\)|Not Found/u.test(out.stderr)) return null;
        return yield* new LensReadError({
          message: `GitHub could not say whether T3's override is still there: ${out.stderr.trim().slice(0, 300)}`,
        });
      }),
      hideComment: Effect.fn("LensStartServer.hideComment")(function* (nodeId: string) {
        const answer = yield* ghJson(world.cwd, [
          "api",
          "graphql",
          "-f",
          "query=mutation($id:ID!){minimizeComment(input:{subjectId:$id,classifier:OUTDATED}){minimizedComment{isMinimized}}}",
          "-f",
          `id=${nodeId}`,
        ]);
        const data = isRecord(answer) && isRecord(answer.data) ? answer.data : {};
        const minimize = isRecord(data.minimizeComment) ? data.minimizeComment : {};
        const comment = isRecord(minimize.minimizedComment) ? minimize.minimizedComment : {};
        if (comment.isMinimized !== true) {
          return yield* new LensReadError({ message: "GitHub did not hide the comment" });
        }
      }),
      postedOverrides,
      autoMerge: Effect.fn("LensStartServer.autoMerge")(function* ({
        pr,
        head,
        method,
      }: Parameters<LensArmWorld["autoMerge"]>[0]) {
        // As pr_queue.arm: --match-head-commit, so GitHub refuses a head that moved meanwhile; never
        // --delete-branch (GitHub would close the pull requests stacked on this one).
        const out = yield* gh(world.cwd, [
          "pr",
          "merge",
          String(pr),
          "--repo",
          repo ?? "",
          "--auto",
          `--${method}`,
          "--match-head-commit",
          head,
        ]);
        return out.code === 0
          ? ({ type: "on" } as const)
          : ({
              type: "refused",
              reason: out.stderr.trim().slice(0, 300) || `gh exited ${out.code}`,
            } as const);
      }),
      headCheckRuns: Effect.fn("LensStartServer.headCheckRuns")(function* (
        sha: string,
        name: string,
      ) {
        const answer = yield* ghJson(
          world.cwd,
          [
            "api",
            `repos/${repo}/commits/${sha}/check-runs?check_name=${encodeURIComponent(name)}&filter=all&per_page=100`,
          ],
          undefined,
          RERUN_GH_TIMEOUT,
        );
        const runs = parseHeadCheckRuns(answer, name);
        if (runs === null) {
          return yield* new LensReadError({
            message: `GitHub's list of the ${name} runs on ${sha.slice(0, 7)} was not one whole page`,
          });
        }
        return runs;
      }),
      workflowRunsOn: Effect.fn("LensStartServer.workflowRunsOn")(function* (sha: string) {
        const answer = yield* ghJson(
          world.cwd,
          ["api", `repos/${repo}/actions/runs?head_sha=${sha}&per_page=100`],
          undefined,
          RERUN_GH_TIMEOUT,
        );
        const runs = parseWorkflowRuns(answer);
        if (runs === null) {
          return yield* new LensReadError({
            message: `GitHub's list of the workflow runs on ${sha.slice(0, 7)} was not one whole page`,
          });
        }
        return runs;
      }),
      latestJobs: Effect.fn("LensStartServer.latestJobs")(function* (id: number) {
        const answer = yield* ghJson(
          world.cwd,
          ["api", `repos/${repo}/actions/runs/${id}/jobs?filter=latest&per_page=100`],
          undefined,
          RERUN_GH_TIMEOUT,
        );
        const jobs = parseLatestJobs(answer);
        if (jobs === null) {
          return yield* new LensReadError({
            message: `GitHub's latest jobs of workflow run ${id} were not one whole page`,
          });
        }
        return jobs;
      }),
      // The head only, one REST call with the step's timeout (readPull pages every post at GH_TIMEOUT).
      pullHead: Effect.fn("LensStartServer.pullHead")(function* (number: number) {
        const answer = yield* ghJson(
          world.cwd,
          ["api", `repos/${repo}/pulls/${number}`],
          undefined,
          RERUN_GH_TIMEOUT,
        );
        const head = isRecord(answer) && isRecord(answer.head) ? answer.head.sha : null;
        return typeof head === "string" ? head : null;
      }),
      rerunJob: Effect.fn("LensStartServer.rerunJob")(function* (job: number) {
        const out = yield* gh(
          world.cwd,
          ["api", "--method", "POST", `repos/${repo}/actions/jobs/${job}/rerun`],
          undefined,
          RERUN_GH_TIMEOUT,
        );
        return out.code === 0
          ? ({ type: "rerun" } as const)
          : ({
              type: "refused",
              reason: out.stderr.trim().slice(0, 300) || `gh exited ${out.code}`,
            } as const);
      }),
      pause: Effect.sleep(READING_PAUSE),
      // The arm one at a time with lens_report's posts; the re-run step's waits after it hold no lock.
      exclusive: reportLock.withPermits(1),
    };
  };

  /**
   * lens_arm for an orchestrator (lensArmRun.ts): the same reads as lens_start; the override goes up as a new issue
   * comment, and auto-merge is turned on with gh, pinned to the head the second plan read.
   */
  const arm = Effect.fn("LensStartServer.arm")(function* (
    args: LensArmRequest & { readonly threadId: ThreadId; readonly projectId: ProjectId },
  ) {
    const world = yield* worldFor({
      threadId: args.threadId,
      projectId: args.projectId,
      start: noStart,
    });
    return yield* runLensArm(armWorldOf(world, args.threadId), {
      pr: args.pr,
      ...(args.head === undefined ? {} : { head: args.head }),
      ...(args.why === undefined ? {} : { why: args.why }),
    });
  });

  /**
   * An `arm` step's lens_arm, run by T3 for the parent as if it called it, under the same rules as the tool
   * (lensArmTool.ts): the parent's thread is in full access and default mode, and no link below full access started it.
   * Otherwise nothing runs, and the parent is told why (and to call lens_arm itself).
   */
  const armForParent = Effect.fn("LensStartServer.armForParent")(function* (
    request: RoundArmRequest,
  ) {
    const shell = yield* threads
      .getThreadShell(request.parent)
      .pipe(Effect.orElseSucceed((): OrchestrationV2ThreadShell | null => null));
    const problem = parentArmProblem(shell);
    if (problem !== null) {
      return {
        armed: false,
        why: `${problem}, so T3 did not run lens_arm; call it yourself to arm.`,
      } satisfies RoundArmAnswer;
    }
    const result = yield* arm({
      threadId: request.parent,
      projectId: ProjectId.make(request.projectId),
      pr: request.pr,
      head: request.head,
    });
    const said = `${result.state}${result.code === null ? "" : ` (${result.code})`}: ${result.next}`;
    return {
      armed: result.state === "armed",
      why: `lens_arm answered ${said}`,
    } satisfies RoundArmAnswer;
  });

  /** The round runner (roundRun.ts) with its sends kept in the state folder; none without `rounds`. */
  const roundRunner =
    rounds === undefined
      ? null
      : makeRoundRunner({
          store: yield* RoundSends.make(config.stateDir),
          deliver: rounds.deliver,
          arm: armForParent,
          pause: Effect.sleep(ROUND_SEND_PAUSE),
          headEvery: Math.round(
            Duration.toMillis(ROUND_HEAD_READ_GAP) / Duration.toMillis(ROUND_SEND_PAUSE),
          ),
          // Before a retry: the head as the reporter reads it (it may be settled; its project still reads).
          headOf: (record) =>
            worldFor({
              threadId: ThreadId.make(record.reporter),
              projectId: ProjectId.make(record.projectId),
              start: noStart,
            }).pipe(
              Effect.flatMap((world) =>
                armWorldOf(world, ThreadId.make(record.reporter)).pullHead(record.pr),
              ),
            ),
        });
  if (roundRunner !== null) {
    // Sends a restart left half-way go out now, without a further report. A stop leaves them pending for the next start.
    yield* Effect.forkIn(
      roundRunner.resume.pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning(`review rounds: resuming sends: ${String(cause).slice(0, 300)}`),
        ),
      ),
      scope,
    );
  }

  return {
    worldFor,
    ciRerun,
    startInRequest,
    startForWait,
    action,
    report,
    arm,
    waitForCiAction: "lens_start" as const,
  };
});

/** lens_report's answer: posted now, already posted (a repeat), refused, or failed (it may have been posted). */
export type LensReportAnswer =
  | {
      readonly type: "posted" | "already";
      readonly head: string;
      readonly lens: string;
      readonly url: string | null;
    }
  | {
      readonly type: "refused" | "failed";
      readonly head: string | null;
      readonly lens: null;
      readonly reason: string;
    };

export type LensStartServer = Effect.Success<ReturnType<typeof makeLensStartServer>>;
