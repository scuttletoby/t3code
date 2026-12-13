/**
 * Fork (issue 862, fix 2): the GitHub reads of the pull request steps. Two GraphQL documents per
 * sweep: the list (the armed sweep's search and fields, with drafts, labels, failed runs' pages and
 * the queue config at the default branch), then comments, reviews and files of the green heads
 * only (by id). Pure: build the requests, read the answers.
 */
import { NODES_MAX, PULL_FIELDS, pullOf, type SearchCursor } from "./armedGitHub.ts";
import type { RawPost } from "../reviewRules/lensStartRun.ts";
import type { FailedRun, StepPull } from "./prSteps.ts";

const SEARCH_PAGE = 50;
/** One page each: a pull request with more is not read whole, and is a skip (never judged on part). */
const LABELS_MAX = 100;
const CHECKS_MAX = 100;
/** Label events read per pull request (the newest): when the ready and blocked labels were added. */
const LABEL_EVENTS_MAX = 50;
/** Comments and reviews read per pull request (one page; more: not read whole, a skip). */
const POSTS_MAX = 100;
/** Inline review threads, and comments per thread (one page each; more: a skip). */
const THREADS_MAX = 50;
const THREAD_COMMENTS_MAX = 50;
/** One page of files: a pull request with more is a skip (a person picks the lenses). */
const FILES_MAX = 100;

const POST_FIELDS =
  "body url authorAssociation includesCreatedEdit isMinimized author { login __typename }";

const LIST_FIELDS = `${PULL_FIELDS}
  isDraft isCrossRepository baseRefName
  labels(first: ${LABELS_MAX}) { totalCount nodes { name } }
  timelineItems(last: ${LABEL_EVENTS_MAX}, itemTypes: [LABELED_EVENT]) { nodes {
    ... on LabeledEvent { createdAt label { name } }
  } }
  commits(last: 1) { nodes { commit { committedDate statusCheckRollup { contexts(first: ${CHECKS_MAX}) {
    pageInfo { hasNextPage }
    nodes {
      __typename
      ... on CheckRun { name status conclusion completedAt detailsUrl }
    }
  } } } } }`;

const DETAIL_FIELDS = `
  id headRefOid
  comments(last: ${POSTS_MAX}) { pageInfo { hasPreviousPage } nodes { createdAt ${POST_FIELDS} } }
  reviews(last: ${POSTS_MAX}) { pageInfo { hasPreviousPage } nodes { state submittedAt ${POST_FIELDS} } }
  reviewThreads(first: ${THREADS_MAX}) { pageInfo { hasNextPage } nodes {
    comments(first: ${THREAD_COMMENTS_MAX}) { pageInfo { hasNextPage } nodes { createdAt ${POST_FIELDS} } }
  } }
  files(first: ${FILES_MAX}) { totalCount nodes { path changeType } }`;

const REPOSITORY = /^([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)$/;
const CONFIG_PATH = /^[A-Za-z0-9_.\-/]+$/;

/** The search query of one repository's open pull requests, or null for a name never sent. */
export function listQuery(repository: string): string | null {
  return REPOSITORY.test(repository) ? `is:pr is:open archived:false repo:${repository}` : null;
}

/** The list document: one search page, and on the first page the queue config. */
export function buildListRequest(
  repository: string,
  search: SearchCursor,
  configPath: string | null,
): string {
  const parts = [
    `s0: search(type: ISSUE, first: ${SEARCH_PAGE}, query: ${JSON.stringify(search.query)}${
      search.after === null ? "" : `, after: ${JSON.stringify(search.after)}`
    }) { pageInfo { hasNextPage endCursor } nodes { ... on PullRequest { ${LIST_FIELDS} } } }`,
  ];
  const match = REPOSITORY.exec(repository);
  if (configPath !== null && match !== null && CONFIG_PATH.test(configPath)) {
    parts.push(
      `config: repository(owner: ${JSON.stringify(match[1])}, name: ${JSON.stringify(match[2])}) { object(expression: ${JSON.stringify(
        `HEAD:${configPath}`,
      )}) { ... on Blob { text } } }`,
    );
  }
  return `query { ${parts.join("\n")} }`;
}

/** The detail document of these pull request ids (at most NODES_MAX). */
export function buildDetailRequest(ids: ReadonlyArray<string>): string {
  return `query { pulls: nodes(ids: ${JSON.stringify(ids.slice(0, NODES_MAX))}) { ... on PullRequest { ${DETAIL_FIELDS} } } }`;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const nodesOf = (value: unknown): ReadonlyArray<unknown> =>
  isRecord(value) && Array.isArray(value.nodes) ? value.nodes : [];

const FAILED = new Set(["FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"]);

/**
 * The failed check runs of the head, one per name: as the judge picks a name's run (latestChecks),
 * a running one wins, else the one that ended last, whatever order GitHub lists them in.
 */
function failedRunsOf(raw: Record<string, unknown>): ReadonlyArray<FailedRun> {
  const byName = new Map<
    string,
    { readonly running: boolean; readonly at: number; readonly failed: FailedRun | null }
  >();
  for (const commit of nodesOf(raw.commits)) {
    const rollup =
      isRecord(commit) && isRecord(commit.commit) ? commit.commit.statusCheckRollup : null;
    for (const run of nodesOf(isRecord(rollup) ? rollup.contexts : null)) {
      if (!isRecord(run) || run.__typename !== "CheckRun" || typeof run.name !== "string") continue;
      const running = run.status !== "COMPLETED" || typeof run.conclusion !== "string";
      const at = running ? 0 : (timeOf(run.completedAt) ?? 0);
      const seen = byName.get(run.name);
      if (seen !== undefined && (seen.running || (!running && at < seen.at))) continue;
      const failed =
        !running && FAILED.has(String(run.conclusion))
          ? { name: run.name, url: typeof run.detailsUrl === "string" ? run.detailsUrl : null }
          : null;
      byName.set(run.name, { running, at, failed });
    }
  }
  return [...byName.values()].flatMap((entry) => (entry.failed === null ? [] : [entry.failed]));
}

export type Listed = Omit<StepPull, "posts" | "changes" | "changeOf"> & {
  /** The base branch (the own-change compare reads against it); null: not read. */
  readonly base: string | null;
};

const timeOf = (value: unknown): number | null => {
  if (typeof value !== "string") return null;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : null;
};

/** Why a list node is not read whole (a page of labels or checks with more after it), or null. */
function cutOf(node: Record<string, unknown>): string | null {
  const labels = node.labels;
  if (
    !isRecord(labels) ||
    typeof labels.totalCount !== "number" ||
    labels.totalCount > nodesOf(labels).length
  ) {
    return `its labels were not all read (more than ${LABELS_MAX}, or none said)`;
  }
  const commit = nodesOf(node.commits)[0];
  const rollup =
    isRecord(commit) && isRecord(commit.commit) ? commit.commit.statusCheckRollup : null;
  // No rollup: no check has reported yet (the required ones are then pending).
  if (rollup === null || rollup === undefined) return null;
  const contexts = isRecord(rollup) ? rollup.contexts : null;
  const info = isRecord(contexts) ? contexts.pageInfo : null;
  if (!isRecord(info) || info.hasNextPage !== false) {
    return `its checks were not all read (more than ${CHECKS_MAX}, or no page said)`;
  }
  return null;
}

/** When each label was last added, from the newest label events. */
function labelledAtOf(node: Record<string, unknown>): ReadonlyMap<string, number> {
  const out = new Map<string, number>();
  for (const event of nodesOf(node.timelineItems)) {
    if (!isRecord(event) || !isRecord(event.label) || typeof event.label.name !== "string") {
      continue;
    }
    const at = timeOf(event.createdAt);
    if (at !== null && at > (out.get(event.label.name) ?? -Infinity)) {
      out.set(event.label.name, at);
    }
  }
  return out;
}

const committedAtOf = (node: Record<string, unknown>): number | null => {
  const commit = nodesOf(node.commits)[0];
  return isRecord(commit) && isRecord(commit.commit) ? timeOf(commit.commit.committedDate) : null;
};

export interface ListAnswer {
  readonly pulls: ReadonlyArray<Listed>;
  readonly more: SearchCursor | null;
  /** Nodes GitHub gave that are no pull request read whole: the list is then not whole either. */
  readonly dropped: number;
  /** The queue config's text; null when not asked or not there. */
  readonly config: string | null;
}

const refusal = (answer: Record<string, unknown>): string | null => {
  const errors = Array.isArray(answer.errors) ? answer.errors : [];
  if (errors.length === 0) return null;
  const first = errors[0];
  const message = isRecord(first) && typeof first.message === "string" ? first.message : "";
  return `GitHub refused the read: ${message.slice(0, 200)}`;
};

/** One list page. Any GraphQL error refuses it whole: a partial list is never judged. */
export function parseListAnswer(
  search: SearchCursor,
  answer: unknown,
): ListAnswer | { readonly error: string } {
  if (!isRecord(answer) || !isRecord(answer.data)) return { error: "GitHub gave no data" };
  const refused = refusal(answer);
  if (refused !== null) return { error: refused };
  const result = answer.data.s0;
  if (!isRecord(result) || !Array.isArray(result.nodes)) return { error: "GitHub gave no list" };
  const pulls: Listed[] = [];
  let dropped = 0;
  for (const node of result.nodes) {
    const pull = pullOf(node);
    if (pull === null || !isRecord(node)) {
      dropped += 1;
      continue;
    }
    pulls.push({
      pull,
      draft: node.isDraft !== false,
      labels: nodesOf(node.labels).flatMap((label) =>
        isRecord(label) && typeof label.name === "string" ? [label.name] : [],
      ),
      crossRepository: typeof node.isCrossRepository === "boolean" ? node.isCrossRepository : null,
      cut: cutOf(node),
      headCommittedAt: committedAtOf(node),
      labelledAt: labelledAtOf(node),
      base: typeof node.baseRefName === "string" ? node.baseRefName : null,
      failedRuns: failedRunsOf(node),
    });
  }
  const info = isRecord(result.pageInfo) ? result.pageInfo : {};
  const object = isRecord(answer.data.config) ? answer.data.config.object : null;
  return {
    pulls,
    dropped,
    more:
      info.hasNextPage === true && typeof info.endCursor === "string"
        ? { ...search, after: info.endCursor }
        : null,
    config: isRecord(object) && typeof object.text === "string" ? object.text : null,
  };
}

export interface Detail {
  readonly head: string;
  /** Text: why they were not all read (a page with more). */
  readonly posts: ReadonlyArray<RawPost> | string;
  /** Why they cannot be planned, as text. */
  readonly changes: ReadonlyArray<ReadonlyArray<string>> | string;
}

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
  };
};

/**
 * GitHub's change types as planReview's statuses. A rename or copy names only its new path here,
 * and its old path can decide the weight: such a pull request is not planned (a person picks).
 */
const STATUS: Readonly<Record<string, string>> = {
  ADDED: "A",
  DELETED: "D",
  MODIFIED: "M",
  CHANGED: "M",
};

/** A pull request's changes, or why they cannot be planned from this read. */
function changesOf(files: unknown): ReadonlyArray<ReadonlyArray<string>> | string {
  if (!isRecord(files) || typeof files.totalCount !== "number") return "GitHub gave no files";
  const nodes = nodesOf(files);
  if (files.totalCount > nodes.length) return `more than ${FILES_MAX} files`;
  const changes: Array<ReadonlyArray<string>> = [];
  for (const file of nodes) {
    if (!isRecord(file) || typeof file.path !== "string")
      return "GitHub gave a file without a path";
    const status = STATUS[String(file.changeType)];
    if (status === undefined)
      return `a ${String(file.changeType).toLowerCase()} file (${file.path})`;
    changes.push([status, file.path]);
  }
  return changes;
}

const morePages = (connection: unknown, key: "hasNextPage" | "hasPreviousPage") => {
  const info = isRecord(connection) ? connection.pageInfo : null;
  return !isRecord(info) || info[key] !== false;
};

/** Why a pull request's posts were not all read (a page with more, or no page said), or null. */
function postsCut(node: Record<string, unknown>, threads: ReadonlyArray<unknown>): string | null {
  if (morePages(node.comments, "hasPreviousPage")) {
    return `more than ${POSTS_MAX} comments, or no page said`;
  }
  if (morePages(node.reviews, "hasPreviousPage")) {
    return `more than ${POSTS_MAX} reviews, or no page said`;
  }
  if (morePages(node.reviewThreads, "hasNextPage")) {
    return `more than ${THREADS_MAX} inline review threads, or no page said`;
  }
  if (threads.some((thread) => !isRecord(thread) || morePages(thread.comments, "hasNextPage"))) {
    return `an inline review thread with more than ${THREAD_COMMENTS_MAX} comments, or no page said`;
  }
  return null;
}

/** The details by pull request id. Any GraphQL error refuses them whole. */
export function parseDetailAnswer(
  answer: unknown,
): ReadonlyMap<string, Detail> | { readonly error: string } {
  if (!isRecord(answer) || !isRecord(answer.data)) return { error: "GitHub gave no data" };
  const refused = refusal(answer);
  if (refused !== null) return { error: refused };
  const details = new Map<string, Detail>();
  for (const node of Array.isArray(answer.data.pulls) ? answer.data.pulls : []) {
    if (!isRecord(node) || typeof node.id !== "string" || typeof node.headRefOid !== "string") {
      continue;
    }
    const comments = nodesOf(node.comments).flatMap((comment) =>
      isRecord(comment) ? [postOf(comment, comment.createdAt)] : [],
    );
    // A review not submitted yet (PENDING) is seen only by its author: no post (as the gate reads them).
    const reviews = nodesOf(node.reviews).flatMap((review) =>
      isRecord(review) && review.state !== "PENDING" ? [postOf(review, review.submittedAt)] : [],
    );
    const threads = nodesOf(node.reviewThreads);
    const inline = threads.flatMap((thread) =>
      isRecord(thread)
        ? nodesOf(thread.comments).flatMap((comment) =>
            isRecord(comment) ? [postOf(comment, comment.createdAt)] : [],
          )
        : [],
    );
    details.set(node.id, {
      head: node.headRefOid,
      posts: postsCut(node, threads) ?? [...comments, ...reviews, ...inline],
      changes: changesOf(node.files),
    });
  }
  return details;
}
