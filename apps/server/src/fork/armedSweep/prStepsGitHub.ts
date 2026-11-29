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
const LABELS_MAX = 20;
const CHECKS_MAX = 100;
/** Comments and reviews read per pull request: lens reports are the newest, so the last ones. */
export const POSTS_MAX = 40;
/** One page of files: a pull request with more is a skip (a person picks the lenses). */
export const FILES_MAX = 100;

const POST_FIELDS =
  "body url authorAssociation includesCreatedEdit isMinimized author { login __typename }";

const LIST_FIELDS = `${PULL_FIELDS}
  isDraft
  labels(first: ${LABELS_MAX}) { nodes { name } }
  commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: ${CHECKS_MAX}) { nodes {
    __typename
    ... on CheckRun { name status conclusion completedAt detailsUrl }
  } } } } } }`;

const DETAIL_FIELDS = `
  id headRefOid
  comments(last: ${POSTS_MAX}) { nodes { createdAt ${POST_FIELDS} } }
  reviews(last: ${POSTS_MAX}) { nodes { state submittedAt ${POST_FIELDS} } }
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

/** The failed check runs of the head, one per name (the newest page GitHub lists last wins). */
function failedRunsOf(raw: Record<string, unknown>): ReadonlyArray<FailedRun> {
  const byName = new Map<string, FailedRun>();
  for (const commit of nodesOf(raw.commits)) {
    const rollup =
      isRecord(commit) && isRecord(commit.commit) ? commit.commit.statusCheckRollup : null;
    for (const run of nodesOf(isRecord(rollup) ? rollup.contexts : null)) {
      if (!isRecord(run) || run.__typename !== "CheckRun" || typeof run.name !== "string") continue;
      if (run.status === "COMPLETED" && FAILED.has(String(run.conclusion))) {
        byName.set(run.name, {
          name: run.name,
          url: typeof run.detailsUrl === "string" ? run.detailsUrl : null,
        });
      } else {
        byName.delete(run.name);
      }
    }
  }
  return [...byName.values()];
}

export type Listed = Omit<StepPull, "posts" | "changes">;

export interface ListAnswer {
  readonly pulls: ReadonlyArray<Listed>;
  readonly more: SearchCursor | null;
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
  for (const node of result.nodes) {
    const pull = pullOf(node);
    if (pull === null || !isRecord(node)) continue;
    pulls.push({
      pull,
      draft: node.isDraft === true,
      labels: nodesOf(node.labels).flatMap((label) =>
        isRecord(label) && typeof label.name === "string" ? [label.name] : [],
      ),
      failedRuns: failedRunsOf(node),
    });
  }
  const info = isRecord(result.pageInfo) ? result.pageInfo : {};
  const object = isRecord(answer.data.config) ? answer.data.config.object : null;
  return {
    pulls,
    more:
      info.hasNextPage === true && typeof info.endCursor === "string"
        ? { query: search.query, after: info.endCursor }
        : null,
    config: isRecord(object) && typeof object.text === "string" ? object.text : null,
  };
}

export interface Detail {
  readonly head: string;
  readonly posts: ReadonlyArray<RawPost>;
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
    details.set(node.id, {
      head: node.headRefOid,
      posts: [...comments, ...reviews],
      changes: changesOf(node.files),
    });
  }
  return details;
}
