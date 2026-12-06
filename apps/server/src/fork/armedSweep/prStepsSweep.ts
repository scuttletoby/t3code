/**
 * Fork (issue 862, fix 2): one steps sweep of a repository over an injected GraphQL call: the list
 * pages, then the details of the green heads only, then each open pull request's step (prSteps).
 * Nothing is stored: the slot filler keeps its own once-per state.
 */
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import { parseQueueConfig, type QueueConfig } from "../reviewRules/lensStartRun.ts";
import type { SearchCursor } from "./armedGitHub.ts";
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
const FULL_SHA = /\bread[\s-]*at\b\s*:?\s*([0-9a-f]{40})\b/iu;

export class StepsError extends Schema.TaggedError<StepsError>()("StepsError", {
  message: Schema.String,
}) {}

export interface StepsWorld {
  readonly graphql: (document: string) => Effect.Effect<unknown, StepsError>;
  /**
   * What the pull request itself changes at a commit (its diff from its merge base with `base`):
   * a key equal for two commits with the same own change; null: not known (a change of its own).
   * Absent: every commit is a change of its own.
   */
  readonly ownChange?: (
    repository: string,
    base: string,
    sha: string,
  ) => Effect.Effect<string | null>;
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
  const changes = new Map<string, ReadonlyMap<string, string>>();
  for (const item of green) {
    const detail = details.get(item.pull.id);
    if (world.ownChange === undefined || detail === undefined || item.base === null) continue;
    const shas = new Set([item.pull.head.toLowerCase()]);
    const posts = typeof detail.posts === "string" ? [] : detail.posts;
    for (const post of posts.toReversed()) {
      if (shas.size >= CHANGES_MAX) break;
      const first = post.body.split(/\r\n|\r|\n/u).find((line) => line.trim() !== "") ?? "";
      const sha = FULL_SHA.exec(first)?.[1];
      if (sha !== undefined) shas.add(sha.toLowerCase());
    }
    const keys = new Map<string, string>();
    for (const sha of shas) {
      const key = yield* world.ownChange(request.repository, item.base, sha);
      if (key !== null) keys.set(sha, key);
    }
    changes.set(item.pull.id, keys);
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
    const step: Step =
      detail !== undefined && detail.head !== item.pull.head
        ? { type: "wait", why: "its head moved while it was read" }
        : judgeStep(full, rules, nowMs);
    return {
      number: item.pull.number,
      url: item.pull.url,
      title: item.pull.title,
      head: item.pull.head,
      step,
    };
  });
  return {
    steps: steps.toSorted((a, b) => a.number - b.number),
    // A list with more pages, or a node GitHub gave that could not be read: not whole.
    cut: cursor !== null || dropped > 0,
  };
});
