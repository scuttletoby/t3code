/**
 * Fork (issue 862, fix 2): one steps sweep of a repository over an injected GraphQL call: the list
 * pages, then the details of the green heads only, then each open pull request's step (prSteps).
 * Nothing is stored: the slot filler keeps its own once-per state.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import { lensPosts, parseQueueConfig, type QueueConfig } from "../reviewRules/lensStartRun.ts";
import { olderThan } from "../reviewRules/lensComment.ts";
import type { SearchCursor } from "./armedGitHub.ts";
import { BLOCKED_LABEL } from "./armedJudge.ts";
import {
  judgeState,
  judgeStep,
  type Step,
  type StepLabels,
  type StepPull,
  type StepReviewers,
} from "./prSteps.ts";
import {
  buildDetailRequest,
  buildListRequest,
  listQuery,
  parseDetailAnswer,
  parseListAnswer,
  type Detail,
  type Listed,
} from "./prStepsGitHub.ts";

/** At most this many list pages (50 each): a repository with more open pull requests is cut. */
const LIST_PAGES_MAX = 4;
/** Details per request: comment bodies are long, so a few small answers over one large one. */
const DETAIL_CHUNK = 5;
/** Read commits per pull request whose own change is asked (the head and the newest reports'). */
const CHANGES_MAX = 8;
/** Compare calls at once: a cold sweep (after a restart, many green heads) ends inside the filler's wait. */
const COMPARE_CONCURRENCY = 6;
const FULL_SHA = /\bread[\s-]*at\b\s*:?\s*([0-9a-f]{40})\b/iu;

export class StepsError extends Schema.TaggedError<StepsError>()("StepsError", {
  message: Schema.String,
  /** GitHub refused a compare with this status (no such commit, or a diff it cannot give now). */
  refused: Schema.optionalKey(Schema.Literals([404, 422])),
}) {}

export interface StepsWorld {
  readonly graphql: (document: string) => Effect.Effect<unknown, StepsError>;
  /**
   * A key equal for two commits with the same own change (the diff from the merge base with `base`);
   * null: not known whole, a change of its own (as is every commit without this port). A failure
   * makes the pull request wait for the next sweep, unless `ownWhen` takes its `refused` status.
   */
  readonly ownChange?: (
    repository: string,
    base: string,
    sha: string,
  ) => Effect.Effect<string | null, StepsError>;
}

export interface StepsRequest {
  readonly repository: string;
  readonly configPath: string;
  readonly labels: StepLabels;
  readonly rerunGraceMinutes: number;
  readonly reviewers: StepReviewers;
}

export interface StepRow {
  readonly number: number;
  readonly url: string;
  readonly title: string;
  readonly head: string;
  readonly step: Step;
  /**
   * Blocked or conflicting, and not skipped: who answers it is asked per request (armedRows.ts).
   * `followed`: the armed sweep follows it (auto-merge on, or the blocked label).
   */
  readonly block?: { readonly followed: boolean };
}

export interface StepsAnswer {
  readonly steps: ReadonlyArray<StepRow>;
  /** The list was cut at LIST_PAGES_MAX pages. */
  readonly cut: boolean;
}

const fail = (message: string) => Effect.fail(new StepsError({ message }));

export const sweepSteps = Effect.fn("PrSteps.sweep")(function* (
  world: StepsWorld,
  request: StepsRequest,
  nowMs: number,
) {
  const query = listQuery(request.repository);
  if (query === null) return yield* fail(`not a repository name: ${request.repository}`);
  const listed: Listed[] = [];
  let configText: string | null = null;
  let cursor: SearchCursor | null = { repository: request.repository, query, after: null };
  let pages = 0;
  let dropped = 0;
  while (cursor !== null && pages < LIST_PAGES_MAX) {
    const first = pages === 0;
    const answer = parseListAnswer(
      cursor,
      yield* world.graphql(
        buildListRequest(request.repository, cursor, first ? request.configPath : null),
      ),
    );
    if ("error" in answer) return yield* fail(answer.error);
    if (first) configText = answer.config;
    listed.push(...answer.pulls);
    dropped += answer.dropped;
    cursor = answer.more;
    pages += 1;
  }
  const parsed: QueueConfig | string =
    configText === null
      ? `${request.configPath} is not on the default branch`
      : parseQueueConfig(configText);
  const rules = {
    config: typeof parsed === "string" ? null : parsed,
    configProblem: typeof parsed === "string" ? parsed : "",
    configPath: request.configPath,
    labels: request.labels,
    rerunGraceMinutes: request.rerunGraceMinutes,
    reviewers: request.reviewers,
  };
  // Only a green or labelled head's lenses decide its step: only those pull requests' comments are read.
  const green = listed.filter((item) => judgeState(item, rules, nowMs) === null);
  const details = new Map<string, Detail>();
  for (let start = 0; start < green.length; start += DETAIL_CHUNK) {
    const ids = green.slice(start, start + DETAIL_CHUNK).map((item) => item.pull.id);
    const answer = parseDetailAnswer(yield* world.graphql(buildDetailRequest(ids)));
    if ("error" in answer) return yield* fail(answer.error);
    for (const [id, detail] of answer) details.set(id, detail);
  }
  // The commits whose own change is asked: the head and the newest reports' read commits, from
  // the posts the gate counts only (a lens author, no bot): on a public repository anyone can
  // comment, and an outsider's made-up `read at` must never push the real report's commit out.
  const asks: Array<{
    readonly id: string;
    readonly base: string;
    readonly sha: string;
    /** A 404 or 422 for this commit is a change of its own, by its status (else: not known). */
    readonly ownWhen: (status: number) => boolean;
  }> = [];
  for (const item of green) {
    const detail = details.get(item.pull.id);
    if (world.ownChange === undefined || detail === undefined || item.base === null) continue;
    const head = item.pull.head.toLowerCase();
    const ready = item.labels.includes(request.labels.ready);
    const shas = new Set([head]);
    const posts =
      typeof detail.posts === "string" || detail.posts === null || rules.config === null
        ? []
        : lensPosts(detail.posts, rules.config).filter((post) => post.overrideOnly !== true);
    // By age (the gate's list is comments, then reviews, then inline comments), the newest first.
    const newest = posts
      .map((post, index) => ({ body: post.body, at: [post.when, index] as const }))
      .toSorted((a, b) => (olderThan(a.at, b.at) ? 1 : -1));
    for (const post of newest) {
      if (shas.size >= CHANGES_MAX) break;
      const first = post.body.split(/\r\n|\r|\n/u).find((line) => line.trim() !== "") ?? "";
      const sha = FULL_SHA.exec(first)?.[1];
      if (sha !== undefined) shas.add(sha.toLowerCase());
    }
    for (const sha of shas) {
      asks.push({
        id: item.pull.id,
        base: item.base,
        sha,
        // GitHub has just listed the head, so a 404 for it is lag or access, never "no such commit".
        ownWhen: (status) => !ready || (status === 404 && sha !== head),
      });
    }
  }
  const changes = new Map<string, Map<string, string>>();
  /** Pull requests whose own change GitHub did not answer: they wait (never judged on part of it). */
  const unanswered = new Map<string, string>();
  const ownChange = world.ownChange;
  if (ownChange !== undefined) {
    const answers = yield* Effect.forEach(
      asks,
      (ask) => Effect.result(ownChange(request.repository, ask.base, ask.sha)),
      { concurrency: COMPARE_CONCURRENCY },
    );
    asks.forEach((ask, index) => {
      const answer = answers[index]!;
      const keys = changes.get(ask.id) ?? new Map<string, string>();
      changes.set(ask.id, keys);
      if (answer._tag === "Failure") {
        const { refused, message } = answer.failure;
        if (refused === undefined || !ask.ownWhen(refused)) unanswered.set(ask.id, message);
      } else if (answer.success !== null) keys.set(ask.sha, answer.success);
    });
  }
  const steps = listed.map((item): StepRow => {
    const detail = details.get(item.pull.id);
    const changeOf = changes.get(item.pull.id);
    const full: StepPull = {
      ...item,
      posts: detail?.posts ?? null,
      changes: detail?.changes ?? null,
      ...(changeOf === undefined ? {} : { changeOf }),
    };
    const failed = unanswered.get(item.pull.id);
    const step: Step =
      detail !== undefined && detail.head !== item.pull.head
        ? { type: "wait", why: "its head moved while it was read" }
        : failed !== undefined
          ? {
              type: "wait",
              why: `GitHub did not answer its own change (${failed.slice(0, 200)}): asked again next sweep`,
            }
          : judgeStep(full, rules, nowMs);
    const needsAnswer =
      (item.labels.includes(request.labels.blocked) || item.pull.mergeable === "conflicting") &&
      step.type !== "skip";
    return {
      number: item.pull.number,
      url: item.pull.url,
      title: item.pull.title,
      head: item.pull.head,
      step,
      ...(needsAnswer
        ? { block: { followed: item.pull.armed || item.labels.includes(BLOCKED_LABEL) } }
        : {}),
    };
  });
  return {
    steps: steps.toSorted((a, b) => a.number - b.number),
    // A list with more pages, or a node GitHub gave that could not be read: not whole.
    cut: cursor !== null || dropped > 0,
  };
});
