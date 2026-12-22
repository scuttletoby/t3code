/**
 * Fork (issue 880): the armed PR sweep's GitHub request: our open pull requests of each swept
 * repository (aliased searches, `author:@me`) and, by id, the ones the last sweep followed, so a
 * closed or merged one is seen without a read of its own. Pure: build the request, read the answer.
 */
import type { ArmedCheck, ArmedPull, CheckState } from "./armedJudge.ts";

export const SEARCH_PAGE = 50;
/** GitHub's own cap on `nodes(ids:)`. */
export const NODES_MAX = 100;
const CHECKS_MAX = 100;
/** One page; the steps skip a pull request with more (prStepsGitHub `cutOf`). */
export const LABELS_MAX = 100;

export const PULL_FIELDS = `
  id number url title state merged headRefOid mergeable
  repository { nameWithOwner }
  autoMergeRequest { enabledAt }
  labels(first: ${LABELS_MAX}) { totalCount nodes { name } }
  commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: ${CHECKS_MAX}) { nodes {
    __typename
    ... on CheckRun { name status conclusion completedAt }
    ... on StatusContext { context state createdAt }
  } } } } } }`;

/** Repository names GitHub accepts in a `repo:` qualifier; anything else is never sent. */
const REPOSITORY = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

/**
 * One search per repository, for its open pull requests by the signed-in gh account only: never
 * every open pull request, so a repository with thousands of them (an upstream one) costs what
 * ours cost. A followed pull request is asked by id, whoever wrote it.
 */
export function searchQueries(repositories: ReadonlyArray<string>): ReadonlyArray<SearchCursor> {
  return [...new Set(repositories)]
    .filter((name) => REPOSITORY.test(name))
    .toSorted()
    .map((repository) => ({
      repository,
      query: `is:pr is:open archived:false author:@me repo:${repository}`,
      after: null,
    }));
}

export interface SearchCursor {
  readonly repository: string;
  readonly query: string;
  readonly after: string | null;
}

/** One GraphQL document: each search at its cursor, and the followed pull requests by id. */
export function buildRequest(
  searches: ReadonlyArray<SearchCursor>,
  ids: ReadonlyArray<string>,
): string {
  const parts = searches.map(
    ({ query, after }, index) =>
      `s${index}: search(type: ISSUE, first: ${SEARCH_PAGE}, query: ${JSON.stringify(query)}${
        after === null ? "" : `, after: ${JSON.stringify(after)}`
      }) { pageInfo { hasNextPage endCursor } nodes { ... on PullRequest { ${PULL_FIELDS} } } }`,
  );
  if (ids.length > 0) {
    parts.push(
      `followed: nodes(ids: ${JSON.stringify(ids.slice(0, NODES_MAX))}) { ... on PullRequest { ${PULL_FIELDS} } }`,
    );
  }
  return `query { ${parts.join("\n")} }`;
}

export interface ParsedAnswer {
  readonly pulls: ReadonlyArray<ArmedPull>;
  /** Searches with another page: their next cursors. */
  readonly more: ReadonlyArray<SearchCursor>;
  /** Searches GitHub answered with an error: that repository only is left out of this sweep. */
  readonly failed: ReadonlyArray<{ readonly repository: string; readonly message: string }>;
  /** Followed ids GitHub resolved to a pull request. */
  readonly resolved: ReadonlyArray<string>;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const timeOf = (value: unknown): number | null => {
  if (typeof value !== "string") return null;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : null;
};

/** The check run conclusions that pass (the gate's: lens.py). */
const CHECK_RUN_PASSED = new Set(["SUCCESS", "SKIPPED", "NEUTRAL"]);

function checkOf(raw: unknown): ArmedCheck | null {
  if (!isRecord(raw)) return null;
  if (raw.__typename === "CheckRun" && typeof raw.name === "string") {
    if (raw.status !== "COMPLETED") return { name: raw.name, state: "pending", completedAt: null };
    // As the gate reads it (lens.py): no conclusion yet is running; only a passing one is green,
    // and any other (one GitHub adds later, too) is red.
    const conclusion = typeof raw.conclusion === "string" ? raw.conclusion : "";
    if (conclusion === "") return { name: raw.name, state: "pending", completedAt: null };
    const state: CheckState = CHECK_RUN_PASSED.has(conclusion) ? "success" : "failure";
    return { name: raw.name, state, completedAt: timeOf(raw.completedAt) };
  }
  if (raw.__typename === "StatusContext" && typeof raw.context === "string") {
    const state: CheckState =
      raw.state === "SUCCESS"
        ? "success"
        : raw.state === "FAILURE" || raw.state === "ERROR"
          ? "failure"
          : "pending";
    return {
      name: raw.context,
      state,
      completedAt: state === "pending" ? null : timeOf(raw.createdAt),
    };
  }
  return null;
}

/** One pull request node, or null for anything not shaped as asked (never guessed). */
export function pullOf(raw: unknown): ArmedPull | null {
  if (!isRecord(raw)) return null;
  const repository = isRecord(raw.repository) ? raw.repository.nameWithOwner : undefined;
  if (
    typeof raw.id !== "string" ||
    typeof raw.number !== "number" ||
    typeof raw.url !== "string" ||
    typeof raw.headRefOid !== "string" ||
    typeof repository !== "string"
  ) {
    return null;
  }
  const commit =
    isRecord(raw.commits) && Array.isArray(raw.commits.nodes) ? raw.commits.nodes[0] : null;
  const rollup =
    isRecord(commit) && isRecord(commit.commit) ? commit.commit.statusCheckRollup : null;
  const contexts = isRecord(rollup) && isRecord(rollup.contexts) ? rollup.contexts.nodes : null;
  const checks = Array.isArray(contexts)
    ? contexts.map(checkOf).filter((check): check is ArmedCheck => check !== null)
    : [];
  return {
    id: raw.id,
    repository,
    number: raw.number,
    url: raw.url,
    title: typeof raw.title === "string" ? raw.title : "",
    state: raw.merged === true ? "merged" : raw.state === "OPEN" ? "open" : "closed",
    armed: isRecord(raw.autoMergeRequest),
    head: raw.headRefOid,
    mergeable:
      raw.mergeable === "CONFLICTING"
        ? "conflicting"
        : raw.mergeable === "MERGEABLE"
          ? "mergeable"
          : "unknown",
    checks,
    labels: labelsOf(raw.labels),
  };
}

function labelsOf(raw: unknown): ReadonlyArray<string> {
  const nodes = isRecord(raw) && Array.isArray(raw.nodes) ? raw.nodes : [];
  return nodes.flatMap((node) =>
    isRecord(node) && typeof node.name === "string" ? [node.name] : [],
  );
}

const messageOf = (error: unknown) =>
  isRecord(error) && typeof error.message === "string" ? error.message.slice(0, 200) : "";

/**
 * The answer's pull requests, each once (a search and the followed list can both have one), and
 * the searches with another page. An answer without its `data` (an HTTP refusal: a rate limit, a
 * login), or with an error outside one search or the followed list, is refused whole. An error in
 * one search leaves that repository out; nothing is ever read as gone from a missing answer.
 */
export function parseAnswer(
  searches: ReadonlyArray<SearchCursor>,
  answer: unknown,
): ParsedAnswer | { readonly error: string } {
  if (!isRecord(answer) || !isRecord(answer.data)) {
    const first = isRecord(answer) && Array.isArray(answer.errors) ? answer.errors[0] : undefined;
    const why = (isRecord(answer) ? messageOf(answer) : "") || messageOf(first);
    return { error: `GitHub gave no data${why === "" ? "" : `: ${why}`}` };
  }
  const errors = Array.isArray(answer.errors) ? answer.errors : [];
  const pathOf = (error: unknown) =>
    isRecord(error) && Array.isArray(error.path) ? String(error.path[0]) : "";
  // A followed id GitHub no longer resolves (a deleted repository) is an error on `followed`
  // only: that pull request reads as unknown. An error in search `sN`: that repository only.
  const refused = errors.find(
    (error) => pathOf(error) !== "followed" && !/^s\d+$/.test(pathOf(error)),
  );
  if (refused !== undefined) return { error: `GitHub refused the list: ${messageOf(refused)}` };
  const data = answer.data;
  const byId = new Map<string, ArmedPull>();
  const more: SearchCursor[] = [];
  const failed: Array<{ repository: string; message: string }> = [];
  for (const [index, search] of searches.entries()) {
    const result = data[`s${index}`];
    const error = errors.find((entry) => pathOf(entry) === `s${index}`);
    if (error !== undefined || !isRecord(result) || !Array.isArray(result.nodes)) {
      failed.push({
        repository: search.repository,
        message: error === undefined ? "GitHub gave no list" : messageOf(error),
      });
      continue;
    }
    for (const node of result.nodes) {
      const pull = pullOf(node);
      if (pull !== null) byId.set(pull.id, pull);
    }
    const info = isRecord(result.pageInfo) ? result.pageInfo : {};
    if (info.hasNextPage === true && typeof info.endCursor === "string") {
      more.push({ ...search, after: info.endCursor });
    }
  }
  const resolved: string[] = [];
  if (Array.isArray(data.followed)) {
    for (const node of data.followed) {
      const pull = pullOf(node);
      if (pull === null) continue;
      resolved.push(pull.id);
      if (!byId.has(pull.id)) byId.set(pull.id, pull);
    }
  }
  return { pulls: [...byId.values()], more, failed, resolved };
}
